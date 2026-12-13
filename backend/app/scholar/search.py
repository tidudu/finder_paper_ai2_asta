import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from xml.etree.ElementTree import ParseError

import httpx
from pydantic_ai.usage import UsageLimits

from app.ai.agents.research import (
    create_finding_agent,
    create_question_agent,
    create_selection_agent,
)
from app.scholar.arxiv import search_arxiv_papers
from app.scholar.crossref import search_crossref_works
from app.scholar.normalize import normalize_papers
from app.scholar.openalex import search_openalex_works
from app.scholar.schemas import (
    PaperMetadata,
    PaperSearchRequest,
    PaperSearchResponse,
    Platform,
    PlatformQuery,
    PlatformResult,
    QuestionAnalysis,
    SearchPlan,
    YearRequirement,
)
from app.scholar.semantic_scholar import search_semantic_scholar_papers

logger = logging.getLogger(__name__)
_MAX_ATTEMPTS = 3
_PAPERS_MAX_ATTEMPTS = 2
_SEARCH_TIMEOUT = 40.0
_RETRY_DELAY = 5.0
_PAPERS_RETRY_DELAY = 60.0
_ARXIV_LOCK = asyncio.Lock()
_arxiv_last_finished = 0.0


@dataclass
class _SearchOutcome:
    report: PlatformResult
    papers: list[PaperMetadata]


class ResearchSearchUnavailable(RuntimeError):
    def __init__(self, reports: list[PlatformResult]) -> None:
        super().__init__("All selected research platforms failed")
        self.reports = reports


async def _search_arxiv(query: str, limit: int) -> list[PaperMetadata]:
    global _arxiv_last_finished
    # Coordinate this workflow's arXiv calls within a single worker process.
    async with _ARXIV_LOCK:
        await asyncio.sleep(max(0, 3 - (monotonic() - _arxiv_last_finished)))
        try:
            async with asyncio.timeout(_SEARCH_TIMEOUT):
                payload = await search_arxiv_papers(
                    query, limit=limit, timeout=_SEARCH_TIMEOUT
                )
            return normalize_papers(Platform.ARXIV, payload)
        finally:
            _arxiv_last_finished = monotonic()


async def _collect(
    search: PlatformQuery,
    limit: int,
    max_attempts: int = _MAX_ATTEMPTS,
    retry_delay: float = _RETRY_DELAY,
) -> _SearchOutcome:
    for attempt in range(1, max_attempts + 1):
        try:
            if search.platform == Platform.ARXIV:
                papers = await _search_arxiv(search.query, limit)
            else:
                search_function = {
                    Platform.OPENALEX: search_openalex_works,
                    Platform.SEMANTIC_SCHOLAR: search_semantic_scholar_papers,
                    Platform.CROSSREF: search_crossref_works,
                }[search.platform]
                async with asyncio.timeout(_SEARCH_TIMEOUT):
                    payload = await search_function(
                        search.query, limit=limit, timeout=_SEARCH_TIMEOUT
                    )
                papers = normalize_papers(search.platform, payload)
            return _SearchOutcome(
                report=PlatformResult(
                    platform=search.platform,
                    query=search.query,
                    status="success",
                    attempts=attempt,
                    paper_count=len(papers),
                ),
                papers=papers,
            )
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            error = f"Platform returned HTTP {code}"
        except httpx.RequestError as exc:
            error = f"Platform request failed ({type(exc).__name__})"
        except TimeoutError:
            error = "Platform request exceeded 40 seconds"
        except (ValueError, ParseError):
            error = "Platform returned invalid metadata"
        logger.warning(
            "Research platform %s attempt %s failed: %s",
            search.platform,
            attempt,
            error,
        )
        if attempt == max_attempts:
            return _SearchOutcome(
                report=PlatformResult(
                    platform=search.platform,
                    query=search.query,
                    status="failed",
                    attempts=attempt,
                    error=error,
                ),
                papers=[],
            )
        await asyncio.sleep(retry_delay)
    raise AssertionError("Provider retry loop must return an outcome")


def _matches_year(paper: PaperMetadata, years: YearRequirement | None) -> bool:
    if years is None:
        return True
    if paper.year is None:
        return False
    return (years.start_year is None or paper.year >= years.start_year) and (
        years.end_year is None or paper.year <= years.end_year
    )


def _deduplicate(papers: list[PaperMetadata]) -> list[PaperMetadata]:
    unique: list[PaperMetadata] = []
    for paper in papers:
        title = re.sub(r"\W+", " ", paper.title.casefold()).strip()
        match = next(
            (
                other
                for other in unique
                if (paper.doi and paper.doi == other.doi)
                or (
                    not (paper.doi and other.doi)
                    and paper.year is not None
                    and paper.year == other.year
                    and title == re.sub(r"\W+", " ", other.title.casefold()).strip()
                    and bool(paper.authors)
                    and bool(other.authors)
                    and paper.authors[0].casefold() == other.authors[0].casefold()
                )
            ),
            None,
        )
        if match is None:
            unique.append(paper)
            continue
        match.sources.extend(paper.sources)
        match.abstract = match.abstract or paper.abstract
        match.venue = match.venue or paper.venue
        match.doi = match.doi or paper.doi
        match.publication_date = match.publication_date or paper.publication_date
        if match.year is None:
            match.year = paper.year
        if match.citation_count is None:
            match.citation_count = paper.citation_count
        if not match.authors:
            match.authors = paper.authors
    return unique


async def find_papers(
    request: PaperSearchRequest,
    *,
    shared_outcomes: list[_SearchOutcome] | None = None,
    max_attempts: int = _PAPERS_MAX_ATTEMPTS,
) -> PaperSearchResponse:
    ask_time = datetime.now(UTC)
    extraction = await create_question_agent().run(
        json.dumps(
            {"raw_question": request.question, "ask_time": ask_time.isoformat()}
        ),
        usage_limits=UsageLimits(request_limit=4),
    )
    analysis = QuestionAnalysis(
        **extraction.output.model_dump(),
        raw_question=request.question,
        ask_time=ask_time,
    )
    if shared_outcomes is None:
        finder = create_finding_agent()
        planning = await finder.run(
            analysis.model_dump_json(),
            usage_limits=UsageLimits(request_limit=4),
        )
        plan = planning.output
        outcomes = await asyncio.gather(
            *(
                _collect(
                    search,
                    request.limit,
                    max_attempts=max_attempts,
                    retry_delay=_PAPERS_RETRY_DELAY,
                )
                for search in plan.searches
            )
        )
    else:
        outcomes = shared_outcomes
        plan = SearchPlan(
            searches=[
                PlatformQuery(
                    platform=outcome.report.platform, query=outcome.report.query
                )
                for outcome in outcomes
            ],
            reason="Queries and results shared from Paper Finder for benchmark.",
        )
    reports = [outcome.report for outcome in outcomes]
    if all(report.status == "failed" for report in reports):
        raise ResearchSearchUnavailable(reports)
    candidates = _deduplicate(
        [
            paper
            for outcome in outcomes
            for paper in outcome.papers
        ]
    )
    papers: list[PaperMetadata] = []
    if candidates:
        selection = await create_selection_agent().run(
            json.dumps(
                {
                    "analysis": analysis.model_dump(mode="json"),
                    "plan": plan.model_dump(mode="json"),
                    "platform_results": [report.model_dump(mode="json") for report in reports],
                    "limit": request.limit,
                    "candidates": [
                        {
                            "id": index,
                            "title": paper.title,
                            "authors": paper.authors[:10],
                            "year": paper.year,
                            "abstract": paper.abstract[:3000] if paper.abstract else None,
                            "venue": paper.venue,
                            "doi": paper.doi,
                        }
                        for index, paper in enumerate(candidates)
                    ],
                }
            ),
            deps=(len(candidates), request.limit),
            usage_limits=UsageLimits(request_limit=4),
        )
        papers = [
            candidates[index]
            for index in selection.output.paper_ids
            if _matches_year(candidates[index], analysis.year_require)
        ]
    return PaperSearchResponse(
        analysis=analysis,
        plan=plan,
        platform_results=reports,
        papers=papers,
        partial=any(report.status == "failed" for report in reports),
    )
