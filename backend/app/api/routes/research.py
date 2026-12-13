import csv
import logging
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import perf_counter

from fastapi import APIRouter, HTTPException, status

from app.ai.llm.model import LLM_CALL_ERRORS, is_llm_configured
from app.core.config import settings
from app.scholar.evaluation import EvaluationSummary, evaluate_benchmark
from app.scholar.evaluation_analysis import AnalysisSummary, analyze_evaluation
from app.scholar.paper_finder import (
    PaperFinderBusy,
    PaperFinderDeadlineExceeded,
    PaperFinderSourcesUnavailable,
    find_paper_finder_papers,
)
from app.scholar.paper_finder_schemas import PaperFinderRequest, PaperFinderResponse
from app.scholar.schemas import (
    BenchmarkRequest,
    BenchmarkResponse,
    PaperSearchRequest,
    PaperSearchResponse,
)
from app.scholar.search import (
    _PAPERS_MAX_ATTEMPTS,
    ResearchSearchUnavailable,
    _SearchOutcome,
    find_papers,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/research", tags=["research"])
BENCHMARK_DATASET = (
    Path(__file__).resolve().parents[3]
    / "datasets"
    / "pasa"
    / "RealScholarQuery"
    / "questions.csv"
)
BENCHMARK_OUTPUT = BENCHMARK_DATASET.with_name("benchmark_result.csv")
_EVALUATION_LOCK = Lock()
_BENCHMARK_LOCK = Lock()
_BENCHMARK_FIELDS = [
    "qid",
    "question",
    "system",
    "limit",
    "elapsed_seconds",
    "response",
]


@router.post("/benchmark/evaluate", response_model=EvaluationSummary)
def evaluate_benchmark_results() -> EvaluationSummary:
    """Score saved results without search calls or LLM access."""
    if not _EVALUATION_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Evaluation is already running")
    try:
        return evaluate_benchmark()
    except (ValueError, KeyError, TypeError, csv.Error) as exc:
        logger.warning("Benchmark evaluation rejected: %s", exc)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (OSError, UnicodeError) as exc:
        logger.exception("Cannot read or write evaluation files")
        raise HTTPException(status_code=500, detail="Cannot read or write evaluation files") from exc
    finally:
        _EVALUATION_LOCK.release()


@router.post("/benchmark/analyze", response_model=AnalysisSummary)
def analyze_benchmark_results() -> AnalysisSummary:
    """Compare saved results with reference titles and generate analysis files."""
    if not _EVALUATION_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Evaluation or analysis is already running")
    try:
        return analyze_evaluation()
    except (ValueError, KeyError, TypeError, csv.Error) as exc:
        logger.warning("Benchmark analysis rejected: %s", exc)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (OSError, UnicodeError) as exc:
        logger.exception("Cannot read evaluation or write analysis files")
        raise HTTPException(status_code=500, detail="Cannot read or write analysis files") from exc
    finally:
        _EVALUATION_LOCK.release()


@router.post(
    "/papers/search",
    response_model=PaperSearchResponse,
    responses={
        500: {"description": "Cannot read the dataset or write the search results"},
        502: {"description": "LLM failure or all selected research platforms failed"},
        503: {"description": "LLM is disabled or not configured"},
    },
)
async def search_papers(request: PaperSearchRequest) -> PaperSearchResponse:
    """Public research-paper metadata search; no authentication or database required."""
    qid = _find_benchmark_qid(request.question, request.qid)
    started = perf_counter()
    result = await _search_papers(request)
    _append_benchmark_rows(
        [
            {
                "qid": qid,
                "question": request.question,
                "system": "papers",
                "limit": request.limit,
                "elapsed_seconds": perf_counter() - started,
                "response": result.model_dump_json(),
            }
        ]
    )
    return result


def _find_benchmark_qid(question: str, preferred_qid: str) -> str:
    try:
        with BENCHMARK_DATASET.open(encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source, strict=True)
            if reader.fieldnames is None or set(reader.fieldnames) != {"qid", "question"}:
                raise ValueError("Search input must contain only qid and question columns")
            matching_qid = ""
            for row in reader:
                if None in row or row.get("question") is None or row.get("qid") is None:
                    raise ValueError("Search input contains a malformed row")
                if row["question"].strip() == question:
                    if not row["qid"].strip():
                        raise ValueError("Search input contains an empty qid")
                    if row["qid"] == preferred_qid:
                        return row["qid"]
                    if not matching_qid:
                        matching_qid = row["qid"]
            return matching_qid
    except (OSError, UnicodeError, csv.Error, ValueError) as exc:
        logger.exception("Cannot read benchmark questions")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Cannot read or validate the benchmark dataset",
        ) from exc


async def _search_papers(
    request: PaperSearchRequest,
    *,
    shared_outcomes: list[_SearchOutcome] | None = None,
    max_attempts: int = _PAPERS_MAX_ATTEMPTS,
) -> PaperSearchResponse:
    if not settings.LLM_ENABLED or not is_llm_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Research search requires LLM_ENABLED=true and a configured LLM provider",
        )
    try:
        return await find_papers(
            request, shared_outcomes=shared_outcomes, max_attempts=max_attempts
        )
    except ResearchSearchUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={
                "message": str(exc),
                "platform_results": [
                    report.model_dump(mode="json") for report in exc.reports
                ],
            },
        ) from exc
    except LLM_CALL_ERRORS as exc:
        logger.warning("Research LLM workflow failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The research LLM workflow failed; please try again later",
        ) from exc


@router.post(
    "/papersfinder/search",
    response_model=PaperFinderResponse,
    responses={
        502: {"description": "LLM failure or all research platforms failed"},
        503: {"description": "LLM is unavailable or Paper Finder is busy"},
        504: {
            "description": "Deadline exceeded before verified results were available"
        },
    },
)
async def search_paper_finder(request: PaperFinderRequest) -> PaperFinderResponse:
    """Run the bounded Paper Finder workflow and map its failures to HTTP."""
    return await _search_paper_finder(request)


async def _search_paper_finder(
    request: PaperFinderRequest, *, shared_outcomes: list[_SearchOutcome] | None = None
) -> PaperFinderResponse:
    if not settings.LLM_ENABLED or not is_llm_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Research search requires LLM_ENABLED=true and a configured LLM provider",
        )
    try:
        return await find_paper_finder_papers(request, shared_outcomes=shared_outcomes)
    except PaperFinderBusy as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
            headers={"Retry-After": "5"},
        ) from exc
    except PaperFinderDeadlineExceeded as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail=str(exc),
        ) from exc
    except PaperFinderSourcesUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={
                "message": str(exc),
                "platform_results": [
                    report.model_dump(mode="json") for report in exc.reports
                ],
            },
        ) from exc
    except LLM_CALL_ERRORS as exc:
        logger.warning("Paper Finder LLM workflow failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The Paper Finder LLM workflow failed; please try again later",
        ) from exc


def _load_benchmark_questions(
    request: BenchmarkRequest,
) -> list[tuple[str, PaperFinderRequest]]:
    try:
        with BENCHMARK_DATASET.open(encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source, strict=True)
            if reader.fieldnames is None or set(reader.fieldnames) != {"qid", "question"}:
                raise ValueError("Search input must contain only qid and question columns")
            questions = list(islice(reader, request.start_row - 1, request.end_row))
        # Validate all selected questions before making any paid search calls.
        return [
            (
                row.get("qid", ""),
                PaperFinderRequest(
                    question=row["question"],
                    limit=request.limit,
                    operation_mode=request.operation_mode,
                ),
            )
            for row in questions
            if row.get("question") and row["question"].strip()
        ]
    except (OSError, UnicodeError, csv.Error, ValueError) as exc:
        logger.exception("Cannot read benchmark questions")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Cannot read or validate the benchmark dataset",
        ) from exc


@router.post(
    "/benchmark",
    response_model=BenchmarkResponse,
    responses={
        422: {"description": "Invalid row range, limit or operation mode"},
        500: {"description": "Cannot read the dataset or write the results"},
        502: {"description": "A research workflow failed"},
        503: {"description": "LLM is unavailable or Paper Finder is busy"},
        504: {"description": "Paper Finder deadline exceeded"},
    },
)
async def add_benchmark_data(request: BenchmarkRequest) -> BenchmarkResponse:
    """Run both workflows using shared provider results and append on success."""
    return await _add_benchmark_data(request, papers_only=False)


@router.post(
    "/benchmark/papers",
    response_model=BenchmarkResponse,
    responses={
        422: {"description": "Invalid row range, limit or operation mode"},
        500: {"description": "Cannot read the dataset or write the results"},
        502: {"description": "The research workflow failed"},
        503: {"description": "LLM is unavailable"},
    },
)
async def add_papers_benchmark_data(request: BenchmarkRequest) -> BenchmarkResponse:
    """Run only the standard paper search and append results on success."""
    return await _add_benchmark_data(request, papers_only=True)


async def _add_benchmark_data(
    request: BenchmarkRequest, *, papers_only: bool
) -> BenchmarkResponse:
    searches = _load_benchmark_questions(request)
    response = BenchmarkResponse(
        start_row=request.start_row,
        end_row=request.end_row,
        number_of_questions=len(searches),
        limit=request.limit,
        total_runs=len(searches) * (1 if papers_only else 2),
        output_file=BENCHMARK_OUTPUT.name,
    )
    if not searches:
        return response
    if papers_only:
        for qid, search in searches:
            await search_papers(
                PaperSearchRequest(
                    question=search.question, limit=search.limit, qid=qid
                )
            )
        return response

    rows: list[dict[str, str | int | float]] = []
    for qid, search in searches:
        outcomes: list[_SearchOutcome] = []
        started = perf_counter()
        finder_result = await _search_paper_finder(search, shared_outcomes=outcomes)
        finder_elapsed = perf_counter() - started
        if not outcomes:
            logger.warning("Paper Finder produced no provider results for benchmark")
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Paper Finder did not produce provider results for benchmark",
            )
        started = perf_counter()
        papers_result = await _search_papers(
            PaperSearchRequest(question=search.question, limit=search.limit),
            shared_outcomes=outcomes,
        )
        results: list[tuple[str, PaperSearchResponse | PaperFinderResponse, float]] = [
            ("papers", papers_result, perf_counter() - started),
            ("papersfinder", finder_result, finder_elapsed),
        ]
        for system, result, elapsed in results:
            rows.append(
                {
                    "qid": qid,
                    "question": search.question,
                    "system": system,
                    "limit": search.limit,
                    "elapsed_seconds": elapsed,
                    "response": result.model_dump_json(),
                }
            )
    _append_benchmark_rows(rows)
    return response


def _append_benchmark_rows(rows: list[dict[str, str | int | float]]) -> None:
    temporary_path: Path | None = None
    try:
        with _BENCHMARK_LOCK:
            with NamedTemporaryFile(
                mode="w",
                encoding="utf-8-sig",
                newline="",
                dir=BENCHMARK_OUTPUT.parent,
                prefix=".benchmark-",
                suffix=".csv",
                delete=False,
            ) as output:
                temporary_path = Path(output.name)
                writer = csv.DictWriter(output, fieldnames=_BENCHMARK_FIELDS)
                writer.writeheader()
                if BENCHMARK_OUTPUT.exists() and BENCHMARK_OUTPUT.stat().st_size:
                    with BENCHMARK_OUTPUT.open(
                        encoding="utf-8-sig", newline=""
                    ) as existing:
                        reader = csv.DictReader(existing, strict=True)
                        if reader.fieldnames != writer.fieldnames:
                            logger.error("Benchmark results CSV has incompatible columns")
                            raise HTTPException(
                                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                                detail="Benchmark results CSV has incompatible columns",
                            )
                        writer.writerows(reader)
                writer.writerows(rows)
            temporary_path.replace(BENCHMARK_OUTPUT)
    except (OSError, UnicodeError, csv.Error) as exc:
        logger.exception("Cannot save benchmark results")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Cannot save the benchmark results",
        ) from exc
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
