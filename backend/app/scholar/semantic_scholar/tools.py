from typing import Any
from urllib.parse import quote

from app.core.config import scholar_settings
from app.scholar._http import get_json, post_json, require_text, validate_page

_FIELDS = (
    "paperId,externalIds,url,title,abstract,year,publicationDate,authors,"
    "venue,citationCount,referenceCount,isOpenAccess,openAccessPdf"
)


def _headers() -> dict[str, str]:
    if scholar_settings.SEMANTIC_SCHOLAR_API_KEY:
        return {
            "x-api-key": scholar_settings.SEMANTIC_SCHOLAR_API_KEY.get_secret_value()
        }
    return {}


async def search_semantic_scholar_papers(
    query: str, offset: int = 0, limit: int = 10, *, timeout: float | None = None
) -> dict[str, Any]:
    """Search Semantic Scholar for papers using relevance-ranked keywords.

    Args:
        query: Keywords to search for in paper titles and abstracts.
        offset: Zero-based result offset; relevance search supports up to 1,000 results.
        limit: Number of papers to return, from 1 to 100.

    Returns:
        The Semantic Scholar JSON response with total, pagination and paper data.
        Paper records include identifiers, title, abstract, authors and citation counts
        when available.
    """
    query = require_text(query, "query")
    validate_page(offset, limit, 100)
    if offset + limit > 1000:
        raise ValueError(
            "Semantic Scholar relevance search is limited to 1,000 results"
        )
    return await get_json(
        f"{scholar_settings.SEMANTIC_SCHOLAR_BASE_URL.rstrip('/')}/paper/search",
        params={"query": query, "offset": offset, "limit": limit, "fields": _FIELDS},
        headers=_headers(),
        timeout=timeout,
    )


async def search_semantic_scholar_snippets(
    query: str,
    limit: int = 20,
    start_year: int | None = None,
    end_year: int | None = None,
) -> dict[str, Any]:
    """Search Semantic Scholar text snippets from titles, abstracts and bodies.

    Args:
        query: Plain-text query; the endpoint supports no special syntax.
        limit: Number of snippets to return, from 1 to 100.
        start_year: Optional inclusive first publication year.
        end_year: Optional inclusive last publication year.

    Returns:
        The Semantic Scholar JSON response with snippet text, offsets, sentence
        and reference-mention annotations, score and basic paper data.
    """
    query = require_text(query, "query")
    validate_page(0, limit, 100)
    params: dict[str, Any] = {"query": query, "limit": limit}
    if start_year is not None or end_year is not None:
        params["year"] = (
            f"{start_year if start_year is not None else ''}-"
            f"{end_year if end_year is not None else ''}"
        )
    return await get_json(
        f"{scholar_settings.SEMANTIC_SCHOLAR_BASE_URL.rstrip('/')}/snippet/search",
        params=params,
        headers=_headers(),
    )


async def get_semantic_scholar_papers_by_corpus_ids(
    corpus_ids: list[int],
) -> list[dict[str, Any] | None]:
    """Get Semantic Scholar paper metadata for up to 100 corpus IDs.

    Returns:
        One entry per requested ID in request order; unknown IDs are None.
    """
    if not 1 <= len(corpus_ids) <= 100 or any(item < 0 for item in corpus_ids):
        raise ValueError("Provide between 1 and 100 non-negative corpus IDs")
    data = await post_json(
        f"{scholar_settings.SEMANTIC_SCHOLAR_BASE_URL.rstrip('/')}/paper/batch",
        params={"fields": _FIELDS},
        payload={"ids": [f"CorpusId:{item}" for item in corpus_ids]},
        headers=_headers(),
    )
    if (
        not isinstance(data, list)
        or len(data) != len(corpus_ids)
        or any(item is not None and not isinstance(item, dict) for item in data)
    ):
        raise ValueError("Semantic Scholar returned an invalid paper batch")
    return data


async def get_semantic_scholar_paper(paper_id: str) -> dict[str, Any]:
    """Get one Semantic Scholar paper and its metadata.

    Args:
        paper_id: A Semantic Scholar paper ID or a prefixed external identifier,
            for example DOI:10.18653/v1/N18-3011 or ARXIV:2106.01345.

    Returns:
        A JSON object containing the requested paper's available metadata.
    """
    paper_id = require_text(paper_id, "paper_id")
    return await get_json(
        f"{scholar_settings.SEMANTIC_SCHOLAR_BASE_URL.rstrip('/')}/paper/{quote(paper_id, safe=':')}",
        params={"fields": _FIELDS},
        headers=_headers(),
    )
