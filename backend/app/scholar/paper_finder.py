import asyncio
import json
import logging
import re
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from uuid import uuid4

from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.usage import RunUsage, UsageLimits

from app.ai.agents.paper_finder import (
    create_finder_analysis_agent,
    create_formulation_agent,
    create_judgment_agent,
    create_specification_agent,
)
from app.ai.llm.model import LLM_CALL_ERRORS
from app.core.config import scholar_settings
from app.scholar.paper_finder_schemas import (
    CandidateAssessment,
    Criterion,
    Evidence,
    FinderAnalysis,
    FinderPaper,
    FinderPlan,
    FinderPlatformResult,
    FinderQuery,
    PaperAssessment,
    PaperFinderRequest,
    PaperFinderResponse,
    PaperSpecifications,
    Relevance,
    ResponseStatus,
    RetrievalEvent,
)
from app.scholar.schemas import PaperMetadata, Platform, PlatformQuery, YearRequirement
from app.scholar.search import (
    _MAX_ATTEMPTS,
    _collect,
    _deduplicate,
    _matches_year,
    _SearchOutcome,
)

logger = logging.getLogger(__name__)
_REQUEST_SLOTS = asyncio.Semaphore(scholar_settings.SCHOLAR_PAPER_FINDER_CONCURRENCY)


class PaperFinderDeadlineExceeded(RuntimeError):
    pass


class PaperFinderBusy(RuntimeError):
    pass


class PaperFinderSourcesUnavailable(RuntimeError):
    def __init__(
        self,
        reports: list[FinderPlatformResult],
        message: str = "All selected research platforms failed",
    ) -> None:
        super().__init__(message)
        self.reports = reports


@dataclass
class _State:
    request: PaperFinderRequest
    request_id: str = field(default_factory=lambda: str(uuid4()))
    analysis: FinderAnalysis | None = None
    specifications: PaperSpecifications | None = None
    plan: FinderPlan | None = None
    reports: list[FinderPlatformResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    papers: list[FinderPaper] = field(default_factory=list)
    assessments: dict[str, PaperAssessment] = field(default_factory=dict)
    stop_reason: str = "completed"
    status: ResponseStatus = "completed"
    response_text: str = ""
    usage: RunUsage = field(default_factory=RunUsage)


def _title_key(title: str) -> str:
    return re.sub(r"\W+", " ", title.casefold()).strip()


def _same_title(left: str, right: str) -> bool:
    key = _title_key(left)
    return bool(key) and key == _title_key(right)


def _usage_limits(state: _State) -> UsageLimits:
    diligent = state.request.operation_mode == "diligent"
    return UsageLimits(
        request_limit=min(state.usage.requests + 2, 24 if diligent else 12),
        input_tokens_limit=240_000 if diligent else 120_000,
        output_tokens_limit=40_000 if diligent else 20_000,
    )


def _paper_id(paper: PaperMetadata) -> str:
    if paper.doi:
        return f"doi:{paper.doi.casefold()}"
    source = min(paper.sources, key=lambda item: (item.platform.value, item.record_id))
    return f"{source.platform.value}:{source.record_id}"


def _evidence(
    paper: PaperMetadata,
    abstract_sources: dict[tuple[Platform, str], tuple[str, str | None]],
) -> list[Evidence]:
    url = paper.sources[0].landing_page_url
    result = [Evidence(id="title", kind="title", text=paper.title, source_url=url)]
    result.append(
        Evidence(
            id="metadata",
            kind="metadata",
            text=json.dumps(
                {
                    "authors": paper.authors,
                    "year": paper.year,
                    "venue": paper.venue,
                    "doi": paper.doi,
                    "sources": [
                        source.model_dump(mode="json") for source in paper.sources
                    ],
                }
            ),
            source_url=url,
        )
    )
    if paper.abstract:
        result.append(
            Evidence(
                id="abstract",
                kind="abstract",
                text=paper.abstract[:3000],
                source_url=next(
                    (
                        abstract_sources[(source.platform, source.record_id)][1]
                        for source in paper.sources
                        if (source.platform, source.record_id) in abstract_sources
                        and abstract_sources[(source.platform, source.record_id)][0]
                        == paper.abstract
                    ),
                    None,
                ),
                truncated=len(paper.abstract) > 3000,
            )
        )
    return result


def _response(state: _State) -> PaperFinderResponse:
    assert state.analysis is not None
    assert state.specifications is not None
    assert state.plan is not None
    status = state.status
    if status not in {"completed", "partial", "refused", "no_actionable_data"}:
        raise ValueError(f"Invalid Paper Finder status: {status}")
    papers = state.papers[: state.request.limit]
    return PaperFinderResponse(
        request_id=state.request_id,
        operation_mode=state.request.operation_mode,
        workflow=state.plan.workflow,
        status=status,
        analysis=state.analysis,
        specifications=state.specifications,
        plan=state.plan,
        platform_results=state.reports,
        papers=papers,
        partial=status != "completed",
        response_text=state.response_text or f"Returned {len(papers)} verified papers.",
        warnings=state.warnings,
        paper_assessments={
            paper.canonical_id: state.assessments[paper.canonical_id]
            for paper in papers
        },
        stop_reason=state.stop_reason,
    )


def _unsupported(state: _State, message: str) -> None:
    state.status = "partial"
    state.stop_reason = "unsupported"
    state.response_text = message
    state.warnings.append(message)


def _rank(state: _State) -> None:
    assert state.specifications is not None
    spec = state.specifications

    def key(paper: FinderPaper) -> tuple[float | int | str, ...]:
        assessment = state.assessments[paper.canonical_id]
        optional_matches = sum(
            decision.decision == "match" for decision in assessment.criteria
        )
        return (
            -optional_matches,
            -(paper.year if paper.year is not None else -1)
            if spec.prefer_recent
            else 0,
            -(paper.citation_count if paper.citation_count is not None else -1)
            if spec.prefer_cited
            else 0,
            -assessment.source_rank_score,
            paper.canonical_id,
        )

    state.papers.sort(key=key)


async def _retrieve(
    state: _State,
    search: FinderQuery,
    operation: str,
    iteration: int,
    limit: int,
    semaphore: asyncio.Semaphore,
    max_attempts: int = _MAX_ATTEMPTS,
) -> _SearchOutcome:
    async with semaphore:
        started = monotonic()
        try:
            outcome = await _collect(
                PlatformQuery(platform=search.platform, query=search.query),
                limit,
                max_attempts=max_attempts,
            )
        except asyncio.CancelledError:
            state.reports.append(
                FinderPlatformResult(
                    platform=search.platform,
                    query=search.query,
                    status="failed",
                    attempts=1,
                    paper_count=0,
                    error="Provider request cancelled",
                    operation=operation,
                    iteration=iteration,
                    duration_seconds=round(monotonic() - started, 3),
                )
            )
            raise
        state.reports.append(
            FinderPlatformResult(
                **outcome.report.model_dump(),
                operation=operation,
                iteration=iteration,
                duration_seconds=round(monotonic() - started, 3),
            )
        )
        return outcome


async def _assess_batch(
    state: _State,
    batch: list[PaperMetadata],
    scores: dict[tuple[Platform, str], float],
    abstract_sources: dict[tuple[Platform, str], tuple[str, str | None]],
    provenance: dict[tuple[Platform, str], list[RetrievalEvent]],
    metadata_mode: bool,
    years: YearRequirement | None,
) -> None:
    assert state.analysis is not None
    assert state.specifications is not None
    analysis = state.analysis
    spec = state.specifications
    needs_judge = bool(analysis.criteria)
    assessments: dict[str, CandidateAssessment] = {}
    if needs_judge:
        evidence_by_id = {
            _paper_id(paper): _evidence(paper, abstract_sources)
            for paper in batch
        }
        deps = {
            paper_id: {item.id: item.text for item in evidence}
            for paper_id, evidence in evidence_by_id.items()
        }
        deps["__criteria__"] = {
            criterion.id: criterion.description for criterion in analysis.criteria
        }
        result = await create_judgment_agent().run(
            json.dumps(
                {
                    "criteria": [
                        item.model_dump(mode="json") for item in analysis.criteria
                    ],
                    "papers": [
                        {
                            "paper_id": paper_id,
                            "evidence": [
                                item.model_dump(mode="json") for item in evidence
                            ],
                        }
                        for paper_id, evidence in evidence_by_id.items()
                    ],
                }
            ),
            deps=deps,
            usage=state.usage,
            usage_limits=_usage_limits(state),
        )
        assessments = {item.paper_id: item for item in result.output.assessments}

    required = {criterion.id for criterion in analysis.criteria if criterion.required}
    for paper in batch:
        paper_id = _paper_id(paper)
        if not _matches_year(paper, years):
            continue
        exact = bool(spec.title and _same_title(paper.title, spec.title))
        if spec.title and not exact:
            continue
        if not needs_judge and not exact and not (metadata_mode and not spec.title):
            continue
        assessment = assessments.get(paper_id)
        decisions = assessment.criteria if assessment else []
        if any(
            item.criterion_id in required and item.decision == "unknown"
            for item in decisions
        ):
            warning = "Some candidates lack sufficient evidence for required criteria."
            if warning not in state.warnings:
                state.status = "partial"
                state.warnings.append(warning)
        if any(
            item.criterion_id in required and item.decision != "match"
            for item in decisions
        ):
            continue
        if (
            decisions
            and not required
            and not any(item.decision == "match" for item in decisions)
        ):
            continue
        relevance: Relevance = (
            "matched"
            if needs_judge
            else "exact_title"
            if exact
            else "exact_id"
            if spec.paper_openalex_id or spec.paper_doi
            else "metadata"
        )
        source_score = sum(
            scores.get((source.platform, source.record_id), 0.0)
            for source in paper.sources
        )
        state.papers.append(FinderPaper(**paper.model_dump(), canonical_id=paper_id))
        state.assessments[paper_id] = PaperAssessment(
            criteria=decisions,
            evidence=_evidence(paper, abstract_sources),
            relevance=relevance,
            source_rank_score=source_score,
            explanation=(
                "Required criteria match the supplied metadata."
                if needs_judge
                else "Provider metadata satisfies the requested lookup."
            ),
            provenance=[
                event
                for source in paper.sources
                for event in provenance.get((source.platform, source.record_id), [])
            ],
        )
    _rank(state)


async def _run(
    state: _State, shared_outcomes: list[_SearchOutcome] | None = None
) -> None:
    request = state.request
    ask_time = datetime.now(UTC)
    # Analysis decides whether the request is actionable; specifications then
    # determine which hard constraints and metadata operations must be preserved.
    prompt = json.dumps(
        {"question": request.question, "ask_time": ask_time.isoformat()}
    )
    analysis_result = await create_finder_analysis_agent().run(
        prompt, usage=state.usage, usage_limits=_usage_limits(state)
    )
    state.analysis = FinderAnalysis.model_validate(
        analysis_result.output.model_dump()
        | {"raw_question": request.question, "ask_time": ask_time}
    )
    analysis = state.analysis
    workflow = {
        "SPECIFIC_BY_TITLE": "specific_title",
        "SPECIFIC_BY_NAME": "specific_name",
        "BY_AUTHOR": "author",
        "BROAD_BY_DESCRIPTION": "diligent"
        if request.operation_mode == "diligent"
        else "fast",
        "METADATA_ONLY_NO_AUTHOR": "metadata",
        "UNKNOWN": "unknown",
    }[analysis.query_type]
    state.plan = FinderPlan(workflow=workflow, operation_mode=request.operation_mode)
    if analysis.status in {"refused", "no_actionable_data"}:
        state.specifications = PaperSpecifications()
        state.status = analysis.status
        state.stop_reason = analysis.status
        state.response_text = analysis.explanation or "The request cannot be searched."
        return

    spec_result = await create_specification_agent().run(
        prompt, usage=state.usage, usage_limits=_usage_limits(state)
    )
    state.specifications = spec = spec_result.output
    if analysis.status == "partial":
        state.status = "partial"
        state.warnings.append(
            analysis.explanation or "The question was only partially understood."
        )
    year_conflict = bool(
        analysis.year_require
        and spec.year_require
        and analysis.year_require != spec.year_require
    )
    if year_conflict:
        state.status = "partial"
        state.warnings.append("Publication-year extractions conflict.")
    years = None if year_conflict else spec.year_require or analysis.year_require
    expression = spec.metadata_expression
    if expression is not None and (
        spec.authors
        or spec.venue
        or spec.relationship_constraints
        or spec.paper_openalex_id
        or spec.paper_doi
    ):
        state.status = "partial"
        state.warnings.append(
            "Metadata constraints were extracted in conflicting forms."
        )
    metadata_mode = bool(
        spec.authors
        or spec.venue
        or spec.relationship_constraints
        or spec.relationships
        or spec.other_hard_constraints
        or expression
        or spec.paper_openalex_id
        or spec.paper_doi
        or analysis.query_type == "METADATA_ONLY_NO_AUTHOR"
    )
    if expression is not None:
        state.plan.workflow = "metadata_expression"
    elif spec.relationship_constraints:
        state.plan.workflow = "metadata_relationships"
    elif spec.authors:
        state.plan.workflow = "author"
    elif metadata_mode:
        state.plan.workflow = "metadata"
    if analysis.query_type == "UNKNOWN":
        state.status = "partial"
        state.warnings.append("The search intent was uncertain.")
    if analysis.location:
        criterion_id = "study_location"
        while any(item.id == criterion_id for item in analysis.criteria):
            criterion_id += "_location"
        analysis.criteria.append(
            Criterion(
                id=criterion_id,
                description=f"The study concerns the requested location: {analysis.location}.",
                required=True,
            )
        )
    if (
        metadata_mode
        or spec.title
        or year_conflict
        or analysis.query_type in {"BY_AUTHOR", "SPECIFIC_BY_TITLE"}
    ):
        criterion_id = "requested_metadata"
        while any(item.id == criterion_id for item in analysis.criteria):
            criterion_id += "_constraint"
        analysis.criteria.append(
            Criterion(
                id=criterion_id,
                description=(
                    "The paper satisfies all bibliographic metadata and relationship "
                    f"constraints explicitly requested in: {request.question}"
                ),
            )
        )
    if not analysis.criteria:
        state.status = "partial"
        state.warnings.append("No specific relevance criteria were extracted.")
        analysis.criteria.append(
            Criterion(
                id="requested_relevance",
                description=f"The paper is relevant to this request: {request.question}",
            )
        )

    candidates: list[PaperMetadata] = []
    scores: dict[tuple[Platform, str], float] = {}
    abstract_sources: dict[tuple[Platform, str], tuple[str, str | None]] = {}
    provenance: dict[tuple[Platform, str], list[RetrievalEvent]] = {}
    iterations = 1
    provider_semaphores = {platform: asyncio.Semaphore(2) for platform in Platform}

    for iteration in range(1, iterations + 1):
        formulation = await create_formulation_agent().run(
            json.dumps(
                {
                    "analysis": analysis.model_dump(mode="json"),
                    "specifications": spec.model_dump(mode="json"),
                    "iteration": iteration,
                    "fallback": False,
                    "previous_queries": [],
                    "previous_matches": [],
                }
            ),
            usage=state.usage,
            usage_limits=_usage_limits(state),
        )
        state.plan.reason = formulation.output.reason
        searches = formulation.output.searches
        state.plan.searches.extend(searches)
        state.plan.operations.extend("search" for _ in searches)
        async with asyncio.TaskGroup() as task_group:
            tasks = [
                task_group.create_task(
                    _retrieve(
                        state,
                        search,
                        "search",
                        iteration,
                        request.limit,
                        provider_semaphores[search.platform],
                        1 if shared_outcomes is not None else _MAX_ATTEMPTS,
                    )
                )
                for search in searches
            ]
        if all(task.result().report.status == "failed" for task in tasks):
            raise PaperFinderSourcesUnavailable(state.reports)
        if shared_outcomes is not None:
            shared_outcomes.extend(deepcopy(task.result()) for task in tasks)
        for search, task in zip(searches, tasks, strict=True):
            outcome = task.result()
            report = outcome.report
            if report.status == "failed":
                state.status = "partial"
                continue
            for rank, paper in enumerate(outcome.papers, 1):
                for source in paper.sources:
                    key = (source.platform, source.record_id)
                    scores[key] = scores.get(key, 0.0) + 1 / (60 + rank)
                    provenance.setdefault(key, []).append(
                        RetrievalEvent(
                            platform=source.platform,
                            record_id=source.record_id,
                            operation="search",
                            query=search.query,
                            rank=rank,
                            iteration=iteration,
                        )
                    )
                    if paper.abstract:
                        abstract_sources[key] = (
                            paper.abstract,
                            source.landing_page_url,
                        )
                candidates.append(paper)

        # Fuse real provider records before applying hard filters and spending
        # judgment quota on the highest-ranked candidates.
        candidates = _deduplicate(candidates)
        for paper in candidates:
            unique_sources = {}
            for source in paper.sources:
                unique_sources[(source.platform, source.record_id)] = source
            paper.sources = list(unique_sources.values())
        candidates.sort(
            key=lambda paper: (
                -sum(
                    scores.get((source.platform, source.record_id), 0.0)
                    for source in paper.sources
                ),
                _paper_id(paper),
            )
        )
        if years and any(paper.year is None for paper in candidates):
            warning = (
                "Some candidates lack a publication year and could not be verified."
            )
            if warning not in state.warnings:
                state.status = "partial"
                state.warnings.append(warning)

        # Commit each bounded batch before starting another so a later timeout
        # or model failure can still return already verified results.
        for start in range(0, len(candidates), 20):
            batch = candidates[start : start + 20]
            await _assess_batch(
                state,
                batch,
                scores,
                abstract_sources,
                provenance,
                metadata_mode,
                years,
            )
        if len(state.papers) >= request.limit:
            if state.stop_reason == "completed":
                state.stop_reason = "enough_relevant"
            break
        if iteration == iterations and state.stop_reason == "completed":
            state.stop_reason = "sources_exhausted"

    if state.reports and all(report.status == "failed" for report in state.reports):
        raise PaperFinderSourcesUnavailable(state.reports)
    if not state.reports:
        _unsupported(state, "No actionable provider query was produced.")
    if state.status == "partial" and any(
        report.status == "failed" for report in state.reports
    ):
        state.warnings.append("One or more providers failed.")
    if not metadata_mode and len(state.papers) < request.limit:
        page_limit = request.limit
        if any(
            report.status == "success"
            and report.operation == "search"
            and report.paper_count >= page_limit
            for report in state.reports
        ):
            state.status = "partial"
            if state.stop_reason == "sources_exhausted":
                state.stop_reason = "retrieval_limit"
            state.warnings.append(
                "Some search pages reached their retrieval limit; more results may exist."
            )


async def find_paper_finder_papers(
    request: PaperFinderRequest,
    *,
    shared_outcomes: list[_SearchOutcome] | None = None,
) -> PaperFinderResponse:
    if _REQUEST_SLOTS.locked():
        raise PaperFinderBusy("Paper Finder is busy; retry later.")
    async with _REQUEST_SLOTS:
        return await _find_papers_with_slot(request, shared_outcomes)


async def _find_papers_with_slot(
    request: PaperFinderRequest, shared_outcomes: list[_SearchOutcome] | None = None
) -> PaperFinderResponse:
    state = _State(request=request)
    try:
        await _run(state, shared_outcomes)
    except TimeoutError as exc:
        if not state.papers:
            raise PaperFinderDeadlineExceeded(
                "Search deadline exceeded before verified results were available."
            ) from exc
        state.status = "partial"
        state.stop_reason = "time_budget"
        state.warnings.append(
            "The search deadline expired; only verified papers are returned."
        )
    except UsageLimitExceeded:
        if not state.papers:
            raise
        state.status = "partial"
        state.stop_reason = "llm_budget"
        state.warnings.append(
            "The model usage budget was exhausted; only verified papers are returned."
        )
    except LLM_CALL_ERRORS as exc:
        if not state.papers:
            raise
        logger.warning(
            "Paper Finder request_id=%s model failure after verified results: %s",
            state.request_id,
            type(exc).__name__,
        )
        state.status = "partial"
        state.stop_reason = "llm_failure"
        state.warnings.append(
            "The model failed during follow-up; only verified papers are returned."
        )
    logger.info(
        "Paper Finder request_id=%s workflow=%s sources=%s results=%s stop_reason=%s "
        "model_requests=%s input_tokens=%s output_tokens=%s",
        state.request_id,
        state.plan.workflow if state.plan else "analysis",
        len(state.reports),
        len(state.papers),
        state.stop_reason,
        state.usage.requests,
        state.usage.input_tokens,
        state.usage.output_tokens,
    )
    return _response(state)
