import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, TypeVar

import httpx

from app.scholar.normalize import normalize_papers
from app.scholar.paper_finder_schemas import FinderPlatformResult
from app.scholar.schemas import PaperMetadata, Platform, YearRequirement
from app.scholar.semantic_scholar import (
    get_semantic_scholar_papers_by_corpus_ids,
    search_semantic_scholar_snippets,
)

T = TypeVar("T")
_CONTEXT_CHARS = 300


@dataclass
class SnippetMention:
    corpus_id: int
    context: str
    truncated: bool


@dataclass
class SnippetHit:
    corpus_id: int
    rank: int
    query: str
    text: str
    kind: str | None
    section: str | None
    offset_start: int | None
    offset_end: int | None
    mentions: list[SnippetMention] = field(default_factory=list)


def _corpus_id(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _span(value: Any) -> tuple[int, int] | None:
    if not isinstance(value, dict):
        return None
    start, end = value.get("start"), value.get("end")
    if (
        isinstance(start, int)
        and isinstance(end, int)
        and not isinstance(start, bool)
        and not isinstance(end, bool)
        and 0 <= start < end
    ):
        return start, end
    return None


def _optional_text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _mention_context(
    text: str, start: int, end: int, sentences: list[tuple[int, int]]
) -> tuple[str, bool]:
    if end > len(text):
        # Offsets outside the snippet cannot be located; keep the real snippet.
        return text[: 2 * _CONTEXT_CHARS], len(text) > 2 * _CONTEXT_CHARS
    for sentence_start, sentence_end in sentences:
        if sentence_start <= start and end <= sentence_end <= len(text):
            return text[sentence_start:sentence_end].strip(), False
    left = max(0, start - _CONTEXT_CHARS)
    right = min(len(text), end + _CONTEXT_CHARS)
    return text[left:right].strip(), left > 0 or right < len(text)


def parse_snippets(payload: dict[str, Any], query: str) -> list[SnippetHit]:
    data = payload.get("data")
    if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
        raise ValueError("Invalid snippet search response")
    hits = []
    for rank, item in enumerate(data, 1):
        snippet, paper = item.get("snippet"), item.get("paper")
        if not isinstance(snippet, dict) or not isinstance(paper, dict):
            continue
        corpus_id = _corpus_id(paper.get("corpusId"))
        text = snippet.get("text")
        if corpus_id is None or not isinstance(text, str) or not text.strip():
            continue
        annotations = snippet.get("annotations")
        annotations = annotations if isinstance(annotations, dict) else {}
        raw_sentences = annotations.get("sentences")
        sentences = [
            span
            for raw in (raw_sentences if isinstance(raw_sentences, list) else [])
            if (span := _span(raw)) is not None
        ]
        mentions = []
        raw_mentions = annotations.get("refMentions")
        for raw in raw_mentions if isinstance(raw_mentions, list) else []:
            span = _span(raw)
            cited = _corpus_id(raw.get("matchedPaperCorpusId")) if span else None
            if span is None or cited is None or cited == corpus_id:
                continue
            context, truncated = _mention_context(text, *span, sentences)
            if context:
                mentions.append(SnippetMention(cited, context, truncated))
        offset = _span(snippet.get("snippetOffset"))
        hits.append(
            SnippetHit(
                corpus_id=corpus_id,
                rank=rank,
                query=query,
                text=text,
                kind=_optional_text(snippet.get("snippetKind")),
                section=_optional_text(snippet.get("section")),
                offset_start=offset[0] if offset else None,
                offset_end=offset[1] if offset else None,
                mentions=mentions,
            )
        )
    return hits


class SnippetExecutor:
    """Run snippet operations once each, recording reports in the shared budget."""

    def __init__(self, reports: list[FinderPlatformResult], provider_cap: int) -> None:
        self.reports = reports
        self.provider_cap = provider_cap
        self.budget_exhausted = False

    def _report(
        self,
        operation: str,
        query: str,
        iteration: int,
        started: float,
        paper_count: int = 0,
        error: str | None = None,
    ) -> None:
        self.reports.append(
            FinderPlatformResult(
                platform=Platform.SEMANTIC_SCHOLAR,
                query=query,
                status="failed" if error else "success",
                attempts=1,
                paper_count=paper_count,
                error=error,
                operation=operation,
                iteration=iteration,
                duration_seconds=round(monotonic() - started, 3),
            )
        )

    async def _call(
        self,
        operation: str,
        query: str,
        iteration: int,
        call: Callable[[], Awaitable[T]],
        count: Callable[[T], int],
    ) -> T | None:
        if sum(report.attempts for report in self.reports) >= self.provider_cap:
            self.budget_exhausted = True
            return None
        started = monotonic()
        try:
            value = await call()
            paper_count = count(value)
        except asyncio.CancelledError:
            self._report(
                operation, query, iteration, started, error="Provider request cancelled"
            )
            raise
        except httpx.HTTPStatusError as exc:
            error = f"Platform returned HTTP {exc.response.status_code}"
        except httpx.RequestError as exc:
            error = f"Platform request failed ({type(exc).__name__})"
        except ValueError:
            error = "Platform returned invalid snippet data"
        else:
            self._report(operation, query, iteration, started, paper_count)
            return value
        self._report(operation, query, iteration, started, error=error)
        return None

    async def search(
        self,
        query: str,
        years: YearRequirement | None,
        limit: int,
        iteration: int,
    ) -> list[SnippetHit] | None:
        async def fetch() -> list[SnippetHit]:
            payload = await search_semantic_scholar_snippets(
                query,
                limit=limit,
                start_year=years.start_year if years else None,
                end_year=years.end_year if years else None,
            )
            return parse_snippets(payload, query)

        return await self._call("snippet_search", query, iteration, fetch, len)

    async def hydrate(
        self, corpus_ids: list[int], iteration: int
    ) -> dict[int, PaperMetadata] | None:
        async def fetch() -> dict[int, PaperMetadata]:
            records = await get_semantic_scholar_papers_by_corpus_ids(corpus_ids)
            hydrated = {}
            for record in records:
                if record is None:
                    continue
                try:
                    papers = normalize_papers(
                        Platform.SEMANTIC_SCHOLAR, {"data": [record]}
                    )
                except ValueError:
                    continue
                for paper in papers:
                    corpus_id = _corpus_id(
                        paper.sources[0].external_ids.get("CorpusId")
                    )
                    if corpus_id is not None and corpus_id in corpus_ids:
                        hydrated[corpus_id] = paper
            return hydrated

        return await self._call(
            "snippet_hydration",
            ", ".join(f"CorpusId:{item}" for item in corpus_ids),
            iteration,
            fetch,
            len,
        )
