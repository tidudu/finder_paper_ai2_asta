from typing import Any
from urllib.parse import quote

from app.core.config import scholar_settings
from app.scholar._http import get_json, require_text, validate_page


def _params() -> dict[str, Any]:
    if scholar_settings.SCHOLAR_CONTACT_EMAIL:
        return {"mailto": str(scholar_settings.SCHOLAR_CONTACT_EMAIL)}
    return {}


async def search_crossref_works(
    query: str, offset: int = 0, limit: int = 10, *, timeout: float | None = None
) -> dict[str, Any]:
    """Search Crossref for registered scholarly works using bibliographic text.

    Args:
        query: Bibliographic search terms, such as a title, author or citation.
        offset: Zero-based result offset.
        limit: Number of works to return, from 1 to 1000.

    Returns:
        The Crossref JSON response; message.items contains work records and
        message.total-results gives the total number of matches.
    """
    query = require_text(query, "query")
    validate_page(offset, limit, 1000)
    params = _params()
    params.update({"query.bibliographic": query, "offset": offset, "rows": limit})
    return await get_json(
        f"{scholar_settings.CROSSREF_BASE_URL.rstrip('/')}/works",
        params=params,
        timeout=timeout,
    )


async def get_crossref_work(doi: str) -> dict[str, Any]:
    """Get Crossref metadata for one DOI.

    Args:
        doi: A bare DOI, for example 10.1038/nphys1170, without a URL prefix.

    Returns:
        The Crossref JSON response, with the work metadata in message.
    """
    doi = require_text(doi, "doi")
    return await get_json(
        f"{scholar_settings.CROSSREF_BASE_URL.rstrip('/')}/works/{quote(doi, safe='')}",
        params=_params(),
    )
