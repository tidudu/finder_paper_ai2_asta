import re
from typing import Any, Literal
from urllib.parse import quote

from app.core.config import scholar_settings
from app.scholar._http import get_json, require_text, validate_page


def _params() -> dict[str, Any]:
    params: dict[str, Any] = {}
    if scholar_settings.OPENALEX_API_KEY:
        params["api_key"] = scholar_settings.OPENALEX_API_KEY.get_secret_value()
    if scholar_settings.SCHOLAR_CONTACT_EMAIL:
        params["mailto"] = str(scholar_settings.SCHOLAR_CONTACT_EMAIL)
    return params


async def search_openalex_works(
    query: str, page: int = 1, limit: int = 10, *, timeout: float | None = None
) -> dict[str, Any]:
    """Search OpenAlex for scholarly works by text.

    Args:
        query: Search terms matched against titles, abstracts, full text and keywords.
        page: One-based result page; basic paging is limited to 10,000 results.
        limit: Number of works per page, from 1 to 100.

    Returns:
        The OpenAlex JSON response, including metadata and a results list. Abstracts
        may be represented as an abstract_inverted_index rather than plain text.
    """
    query = require_text(query, "query")
    validate_page(page - 1, limit, 100)
    if page * limit > 10000:
        raise ValueError("OpenAlex basic paging is limited to 10,000 results")
    params = _params()
    params.update(search=query, page=page, per_page=limit)
    return await get_json(
        f"{scholar_settings.OPENALEX_BASE_URL.rstrip('/')}/works",
        params=params,
        timeout=timeout,
    )


async def get_openalex_work(work_id: str) -> dict[str, Any]:
    """Get one OpenAlex work by its identifier.

    Args:
        work_id: An OpenAlex work ID such as W2741809807, or a supported
            external ID such as doi:10.7717/peerj.4375 or arxiv:2305.18290.

    Returns:
        The full OpenAlex work as a JSON object.
    """
    work_id = require_text(work_id, "work_id")
    if any(segment in {".", ".."} for segment in work_id.split("/")):
        raise ValueError("work_id must not contain path traversal segments")
    return await get_json(
        f"{scholar_settings.OPENALEX_BASE_URL.rstrip('/')}/works/{quote(work_id, safe=':/')}",
        params=_params(),
    )


async def search_openalex_entities(
    entity: Literal["authors", "sources"], query: str, limit: int = 100
) -> dict[str, Any]:
    query = require_text(query, "query")
    validate_page(0, limit, 100)
    params = _params()
    params.update(search=query, per_page=limit)
    return await get_json(
        f"{scholar_settings.OPENALEX_BASE_URL.rstrip('/')}/{entity}", params=params
    )


async def filter_openalex_works(filters: list[str], limit: int = 100) -> dict[str, Any]:
    validate_page(0, limit, 100)
    patterns = (
        r"authorships\.author\.id:A\d+(?:\|A\d+)*",
        r"primary_location\.source\.id:S\d+",
        r"(?:cites|openalex):W\d+(?:\|W\d+)*",
        r"(?:from|to)_publication_date:\d{4}-\d{2}-\d{2}",
    )
    if not filters or any(
        not any(re.fullmatch(pattern, item) for pattern in patterns) for item in filters
    ):
        raise ValueError("Invalid OpenAlex metadata filter")
    params = _params()
    params.update(filter=",".join(filters), per_page=limit)
    return await get_json(
        f"{scholar_settings.OPENALEX_BASE_URL.rstrip('/')}/works", params=params
    )
