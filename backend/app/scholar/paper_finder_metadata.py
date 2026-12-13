import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic
from typing import Any, Literal, TypeVar

import httpx

from app.scholar.normalize import normalize_papers
from app.scholar.openalex import (
    filter_openalex_works,
    get_openalex_work,
    search_openalex_entities,
    search_openalex_works,
)
from app.scholar.paper_finder_schemas import (
    FinderPlatformResult,
    MetadataCondition,
    MetadataExpression,
    PaperRelationship,
    PaperSpecifications,
    RetrievalEvent,
)
from app.scholar.schemas import PaperMetadata, Platform, YearRequirement

T = TypeVar("T")


class MetadataResolutionError(RuntimeError):
    pass


class MetadataBudgetExceeded(MetadataResolutionError):
    pass


class MetadataProviderError(RuntimeError):
    pass


@dataclass
class MetadataResult:
    papers: list[PaperMetadata]
    warnings: list[str]
    author_ids: list[str]
    venue_id: str | None


def _id(value: str, prefix: str) -> str:
    short = value.removeprefix("https://openalex.org/").upper()
    if not re.fullmatch(rf"{prefix}\d+", short):
        raise ValueError(f"Invalid OpenAlex {prefix} identifier")
    return short


def _doi(value: str) -> str:
    value = value.strip()
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)", "", value, flags=re.I)
    if not re.fullmatch(r"10\.\d{4,9}/[^\s]+", value, flags=re.I):
        raise ValueError("Invalid DOI")
    if any(segment in {".", ".."} for segment in value.split("/")):
        raise ValueError("Invalid DOI path")
    return value


def _page(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    records = payload.get("results")
    meta = payload.get("meta")
    if (
        not isinstance(records, list)
        or any(not isinstance(item, dict) for item in records)
        or not isinstance(meta, dict)
        or not isinstance(meta.get("count"), int)
        or isinstance(meta["count"], bool)
        or meta["count"] < 0
    ):
        raise ValueError("Invalid OpenAlex page")
    return records, meta["count"]


def _year_filters(years: YearRequirement | None) -> list[str]:
    filters = []
    if years and years.start_year is not None:
        filters.append(f"from_publication_date:{years.start_year:04d}-01-01")
    if years and years.end_year is not None:
        filters.append(f"to_publication_date:{years.end_year:04d}-12-31")
    return filters


class MetadataExecutor:
    def __init__(self, reports: list[FinderPlatformResult], provider_cap: int) -> None:
        self.reports = reports
        self.provider_cap = provider_cap
        self.warnings: list[str] = []
        self.events: list[RetrievalEvent] = []
        self._entities: dict[tuple[str, str], str] = {}
        self._targets: dict[str, str] = {}
        self._references: dict[str, list[str]] = {}

    async def _call(
        self,
        operation: str,
        query: str,
        iteration: int,
        call: Callable[[], Awaitable[T]],
        count: Callable[[T], int],
        not_found_is_resolution: bool = False,
    ) -> T:
        if sum(report.attempts for report in self.reports) >= self.provider_cap:
            raise MetadataBudgetExceeded("Provider request budget exhausted.")
        started = monotonic()
        try:
            value = await call()
            paper_count = count(value)
        except asyncio.CancelledError:
            self.reports.append(
                FinderPlatformResult(
                    platform=Platform.OPENALEX,
                    query=query,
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
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404 and not_found_is_resolution:
                self.reports.append(
                    FinderPlatformResult(
                        platform=Platform.OPENALEX,
                        query=query,
                        status="success",
                        attempts=1,
                        paper_count=0,
                        error="No matching record",
                        operation=operation,
                        iteration=iteration,
                        duration_seconds=round(monotonic() - started, 3),
                    )
                )
                raise MetadataResolutionError(
                    "The requested paper was not found by the provider."
                ) from exc
            error = f"Platform returned HTTP {exc.response.status_code}"
        except httpx.RequestError as exc:
            error = f"Platform request failed ({type(exc).__name__})"
        except ValueError:
            error = "Platform returned invalid metadata"
        else:
            self.reports.append(
                FinderPlatformResult(
                    platform=Platform.OPENALEX,
                    query=query,
                    status="success",
                    attempts=1,
                    paper_count=paper_count,
                    operation=operation,
                    iteration=iteration,
                    duration_seconds=round(monotonic() - started, 3),
                )
            )
            return value
        self.reports.append(
            FinderPlatformResult(
                platform=Platform.OPENALEX,
                query=query,
                status="failed",
                attempts=1,
                paper_count=0,
                error=error,
                operation=operation,
                iteration=iteration,
                duration_seconds=round(monotonic() - started, 3),
            )
        )
        raise MetadataProviderError(error)

    async def _entity_id(self, entity: Literal["authors", "sources"], name: str) -> str:
        cache_key = (entity, name.strip().casefold())
        if cache_key in self._entities:
            return self._entities[cache_key]

        async def fetch() -> tuple[list[dict[str, Any]], int]:
            return _page(await search_openalex_entities(entity, name))

        records, total = await self._call(
            f"resolve_{entity}", name, 1, fetch, lambda value: len(value[0])
        )
        if total > len(records):
            raise MetadataResolutionError(
                f"Too many {entity} matches to resolve the requested name safely."
            )
        matches = [
            item
            for item in records
            if isinstance(item.get("display_name"), str)
            and item["display_name"].strip().casefold() == name.strip().casefold()
        ]
        if len(matches) != 1 or not isinstance(matches[0].get("id"), str):
            raise MetadataResolutionError(
                f"The requested {entity} name could not be resolved unambiguously."
            )
        try:
            entity_id = _id(matches[0]["id"], "A" if entity == "authors" else "S")
        except ValueError as exc:
            raise MetadataProviderError(
                "Provider returned an invalid entity ID."
            ) from exc
        self._entities[cache_key] = entity_id
        return entity_id

    async def _work(self, identifier: str, iteration: int) -> dict[str, Any]:
        async def fetch() -> dict[str, Any]:
            item = await get_openalex_work(identifier)
            if not isinstance(item.get("id"), str):
                raise ValueError("Work has no ID")
            _id(item["id"], "W")
            return item

        return await self._call(
            "lookup",
            identifier,
            iteration,
            fetch,
            lambda _: 1,
            not_found_is_resolution=True,
        )

    async def _target_id(self, relationship: PaperRelationship) -> str:
        key = repr(
            (
                relationship.target_title,
                relationship.target_openalex_id,
                relationship.target_doi,
            )
        )
        if key not in self._targets:
            self._targets[key] = await self._resolve_target_id(relationship)
        return self._targets[key]

    async def _resolve_target_id(self, relationship: PaperRelationship) -> str:
        if relationship.target_doi:
            try:
                doi = _doi(relationship.target_doi)
            except ValueError as exc:
                raise MetadataResolutionError("Invalid relationship DOI.") from exc
            work = await self._work(f"doi:{doi}", 1)
            return _id(work["id"], "W")
        if relationship.target_openalex_id:
            try:
                work_id = _id(relationship.target_openalex_id, "W")
            except ValueError as exc:
                raise MetadataResolutionError("Invalid OpenAlex paper ID.") from exc
            work = await self._work(work_id, 1)
            return _id(work["id"], "W")
        assert relationship.target_title is not None
        title = relationship.target_title

        async def fetch() -> tuple[list[dict[str, Any]], int]:
            return _page(await search_openalex_works(title, limit=100))

        records, total = await self._call(
            "resolve_paper", title, 1, fetch, lambda value: len(value[0])
        )
        matches = [
            item
            for item in records
            if isinstance(item.get("title"), str)
            and bool(_title_key(title))
            and _title_key(item["title"]) == _title_key(title)
        ]
        if total > len(records) or len(matches) != 1:
            raise MetadataResolutionError(
                "The cited paper title could not be resolved unambiguously."
            )
        try:
            return _id(matches[0]["id"], "W")
        except (ValueError, KeyError, TypeError) as exc:
            raise MetadataProviderError(
                "Provider returned an invalid paper ID."
            ) from exc

    async def _works(
        self, filters: list[str], operation: str, iteration: int
    ) -> list[PaperMetadata]:
        async def fetch() -> tuple[list[PaperMetadata], int, int]:
            payload = await filter_openalex_works(filters)
            records, total = _page(payload)
            papers = normalize_papers(Platform.OPENALEX, payload)
            return papers, total, len(records)

        papers, total, count = await self._call(
            operation, ", ".join(filters), iteration, fetch, lambda value: len(value[0])
        )
        for rank, paper in enumerate(papers, 1):
            source = paper.sources[0]
            self.events.append(
                RetrievalEvent(
                    platform=source.platform,
                    record_id=source.record_id,
                    operation=operation,
                    query=", ".join(filters),
                    rank=rank,
                    iteration=iteration,
                )
            )
        if total > count:
            self.warnings.append(
                f"{operation} has additional pages; the returned set is incomplete."
            )
        return papers

    async def _reference_ids(self, target: str, iteration: int) -> list[str]:
        if target in self._references:
            return self._references[target]
        work = await self._work(target, iteration)
        refs = work.get("referenced_works")
        if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
            raise MetadataProviderError("Provider returned invalid reference IDs.")
        try:
            ids = [_id(ref, "W") for ref in refs]
        except ValueError as exc:
            raise MetadataProviderError(
                "Provider returned invalid reference IDs."
            ) from exc
        if len(ids) > 100:
            self.warnings.append("References exceeded the 100-paper retrieval budget.")
        self._references[target] = ids[:100]
        return self._references[target]

    async def _relation(
        self,
        direction: Literal["references", "citations"],
        target: str,
        filters: list[str],
        iteration: int,
    ) -> list[PaperMetadata]:
        if direction == "citations":
            return await self._works(
                [*filters, f"cites:{target}"], direction, iteration
            )
        ids = await self._reference_ids(target, iteration)
        if not ids:
            return []
        papers = await self._works(
            [*filters, f"openalex:{'|'.join(ids)}"], direction, iteration
        )
        if not filters and len(papers) < len(ids):
            self.warnings.append("Some referenced works could not be resolved.")
        return papers

    async def _condition_filter(self, condition: MetadataCondition) -> str | None:
        """Return an OpenAlex filter, or None when the condition matches nothing."""
        if condition.author is not None:
            author_id = await self._entity_id("authors", condition.author)
            return f"authorships.author.id:{author_id}"
        if condition.venue is not None:
            venue_id = await self._entity_id("sources", condition.venue)
            return f"primary_location.source.id:{venue_id}"
        assert condition.relationship is not None
        target = await self._target_id(condition.relationship)
        if condition.relationship.direction == "citations":
            return f"cites:{target}"
        ids = await self._reference_ids(target, 1)
        return f"openalex:{'|'.join(ids)}" if ids else None

    async def _evaluate(
        self, expression: MetadataExpression, node_id: str, context: list[str]
    ) -> dict[str, PaperMetadata]:
        conditions = {item.id: item for item in expression.conditions}
        groups = {item.id: item for item in expression.groups}
        if node_id in conditions:
            condition_filter = await self._condition_filter(conditions[node_id])
            if condition_filter is None:
                return {}
            papers = await self._works(
                [*context, condition_filter], "metadata_expression", 1
            )
            return {paper.sources[0].record_id: paper for paper in papers}
        group = groups[node_id]
        if group.operator == "union":
            union: dict[str, PaperMetadata] = {}
            for child in group.children:
                union.update(await self._evaluate(expression, child, context))
            return union
        # Leaf conditions of an AND are pushed into the provider filter so the
        # intersection is computed by OpenAlex instead of from truncated pages.
        local = list(context)
        nested: list[str] = []
        for child in group.children:
            if child not in conditions:
                nested.append(child)
                continue
            condition_filter = await self._condition_filter(conditions[child])
            if condition_filter is None:
                return {}
            local.append(condition_filter)
        if not nested:
            papers = await self._works(local, "metadata_expression", 1)
            return {paper.sources[0].record_id: paper for paper in papers}
        first_warning = len(self.warnings)
        sets = [await self._evaluate(expression, child, local) for child in nested]
        selected = set(sets[0])
        for item in sets[1:]:
            selected.intersection_update(item)
        if len(sets) > 1 and len(self.warnings) > first_warning:
            self.warnings.append(
                "An intersection used incomplete result pages; matches may be missing."
            )
        return {key: paper for key, paper in sets[0].items() if key in selected}

    async def execute(
        self, spec: PaperSpecifications, years: YearRequirement | None
    ) -> MetadataResult:
        if spec.metadata_expression is not None:
            expression = spec.metadata_expression
            expression_papers = await self._evaluate(
                expression, expression.root, _year_filters(years)
            )
            return MetadataResult(
                list(expression_papers.values()), self.warnings, [], None
            )
        author_ids = [await self._entity_id("authors", name) for name in spec.authors]
        venue_id = await self._entity_id("sources", spec.venue) if spec.venue else None
        filters = (
            [f"authorships.author.id:{'|'.join(author_ids)}"]
            if author_ids and spec.author_operator == "union"
            else [f"authorships.author.id:{author_id}" for author_id in author_ids]
        )
        if venue_id:
            filters.append(f"primary_location.source.id:{venue_id}")
        filters.extend(_year_filters(years))
        if spec.paper_openalex_id or spec.paper_doi:
            try:
                work_id = (
                    _id(spec.paper_openalex_id, "W")
                    if spec.paper_openalex_id
                    else f"doi:{_doi(spec.paper_doi or '')}"
                )
            except ValueError as exc:
                raise MetadataResolutionError("Invalid paper identifier.") from exc
            work = await self._work(work_id, 1)
            resolved_id = _id(work["id"], "W")
            if spec.paper_openalex_id and spec.paper_doi:
                try:
                    doi = _doi(spec.paper_doi)
                except ValueError as exc:
                    raise MetadataResolutionError("Invalid DOI.") from exc
                doi_work = await self._work(f"doi:{doi}", 1)
                if _id(doi_work["id"], "W") != resolved_id:
                    raise MetadataResolutionError(
                        "The supplied paper identifiers resolve to different works."
                    )
            if not filters and not spec.relationship_constraints:
                try:
                    papers = normalize_papers(Platform.OPENALEX, {"results": [work]})
                except ValueError as exc:
                    raise MetadataProviderError(
                        "Provider returned invalid paper metadata."
                    ) from exc
                source = papers[0].sources[0]
                self.events.append(
                    RetrievalEvent(
                        platform=source.platform,
                        record_id=source.record_id,
                        operation="lookup",
                        query=work_id,
                        rank=1,
                        iteration=1,
                    )
                )
                return MetadataResult(papers, self.warnings, author_ids, venue_id)
            filters.append(f"openalex:{resolved_id}")
        if spec.relationship_constraints:
            sets = []
            for relationship in spec.relationship_constraints:
                target = await self._target_id(relationship)
                papers = await self._relation(
                    relationship.direction, target, filters, 1
                )
                sets.append({paper.sources[0].record_id: paper for paper in papers})
            selected = set(sets[0])
            for group in sets[1:]:
                if spec.relationship_operator == "union":
                    selected.update(group)
                else:
                    selected.intersection_update(group)
            by_id = {key: paper for group in sets for key, paper in group.items()}
            papers = [by_id[key] for key in sorted(selected)]
        else:
            if not filters:
                raise MetadataResolutionError(
                    "No verifiable metadata filters were extracted."
                )
            papers = await self._works(filters, "metadata_filter", 1)
        return MetadataResult(papers, self.warnings, author_ids, venue_id)

    async def expand(self, paper: PaperMetadata, iteration: int) -> list[PaperMetadata]:
        source = next(
            (item for item in paper.sources if item.platform == Platform.OPENALEX),
            None,
        )
        if source is None:
            return []
        try:
            work_id = _id(source.record_id, "W")
        except ValueError as exc:
            raise MetadataResolutionError("Invalid provider paper ID.") from exc
        references = await self._relation("references", work_id, [], iteration)
        citations = await self._relation("citations", work_id, [], iteration)
        return references + citations


def _title_key(title: str) -> str:
    return re.sub(r"\W+", " ", title.casefold()).strip()
