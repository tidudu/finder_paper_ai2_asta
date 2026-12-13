from typing import Any
from xml.etree import ElementTree

import httpx

from app.core.config import scholar_settings
from app.scholar._http import require_text, validate_page

_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
    "opensearch": "http://a9.com/-/spec/opensearch/1.1/",
}


def _text(element: ElementTree.Element, path: str) -> str | None:
    value = element.findtext(path, namespaces=_NS)
    return value.strip() if value is not None else None


def _parse_feed(content: bytes) -> dict[str, Any]:
    root = ElementTree.fromstring(content)
    if root.tag != f"{{{_NS['atom']}}}feed":
        raise ValueError("arXiv returned an invalid Atom feed")
    entries = []
    for entry in root.findall("atom:entry", _NS):
        title = _text(entry, "atom:title")
        if title == "Error":
            raise ValueError(f"arXiv API error: {_text(entry, 'atom:summary')}")
        entries.append(
            {
                "id": _text(entry, "atom:id"),
                "title": title,
                "abstract": _text(entry, "atom:summary"),
                "published": _text(entry, "atom:published"),
                "updated": _text(entry, "atom:updated"),
                "authors": [
                    _text(author, "atom:name")
                    for author in entry.findall("atom:author", _NS)
                ],
                "categories": [
                    category.get("term")
                    for category in entry.findall("atom:category", _NS)
                ],
                "primary_category": (
                    primary.get("term")
                    if (primary := entry.find("arxiv:primary_category", _NS))
                    is not None
                    else None
                ),
                "doi": _text(entry, "arxiv:doi"),
                "journal_ref": _text(entry, "arxiv:journal_ref"),
                "comment": _text(entry, "arxiv:comment"),
                "links": [
                    dict(link.attrib) for link in entry.findall("atom:link", _NS)
                ],
            }
        )
    counts = {}
    for key, path in (
        ("total_results", "opensearch:totalResults"),
        ("start_index", "opensearch:startIndex"),
        ("items_per_page", "opensearch:itemsPerPage"),
    ):
        value = _text(root, path)
        if value is None:
            raise ValueError(f"arXiv feed is missing {path}")
        counts[key] = int(value)
    return {**counts, "results": entries}


async def _query(
    params: dict[str, str | int], timeout: float | None = None
) -> dict[str, Any]:
    async with httpx.AsyncClient(
        timeout=timeout if timeout is not None else scholar_settings.SCHOLAR_HTTP_TIMEOUT
    ) as client:
        response = await client.get(
            f"{scholar_settings.ARXIV_BASE_URL.rstrip('/')}/query", params=params
        )
        response.raise_for_status()
    return _parse_feed(response.content)


async def search_arxiv_papers(
    query: str, start: int = 0, limit: int = 10, *, timeout: float | None = None
) -> dict[str, Any]:
    """Search arXiv preprints using its native query syntax.

    Args:
        query: An arXiv search expression, for example
            'ti:transformer AND au:vaswani' or 'all:quantum'.
        start: Zero-based result offset.
        limit: Maximum number of entries to return, from 1 to 100.

    Returns:
        JSON-serializable feed metadata and a results list with titles, abstracts,
        authors, dates, categories, identifiers and links. arXiv Atom XML is parsed
        into this object.
    """
    query = require_text(query, "query")
    validate_page(start, limit, 100)
    return await _query(
        {"search_query": query, "start": start, "max_results": limit}, timeout=timeout
    )


async def get_arxiv_paper(arxiv_id: str) -> dict[str, Any]:
    """Look up one arXiv preprint by its arXiv identifier.

    Args:
        arxiv_id: An arXiv ID such as 2106.01345, 2106.01345v2, or hep-th/9711200.

    Returns:
        JSON-serializable feed metadata and a results list containing the matching
        paper, or an empty list when no paper matches.
    """
    arxiv_id = require_text(arxiv_id, "arxiv_id")
    if "," in arxiv_id:
        raise ValueError("arxiv_id must contain a single identifier")
    return await _query({"id_list": arxiv_id, "max_results": 1})
