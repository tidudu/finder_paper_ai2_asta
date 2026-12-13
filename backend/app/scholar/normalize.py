from typing import Any

from app.scholar.schemas import PaperMetadata, PaperSource, Platform


def _object(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("Expected a metadata object")
    return value


def _records(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError("Expected a list of metadata objects")
    return value


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _required_text(value: Any) -> str:
    text = _text(value)
    if text is None:
        raise ValueError("Paper metadata is missing a title or identifier")
    return text


def _integer(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _doi(value: Any) -> str | None:
    text = _text(value)
    if text is None:
        return None
    for prefix in ("https://doi.org/", "http://doi.org/", "http://dx.doi.org/", "doi:"):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :]
            break
    return text.strip().lower() or None


def _year_from_date(value: str | None) -> int | None:
    if value and len(value) >= 4 and value[:4].isdigit():
        return int(value[:4])
    return None


def _openalex_abstract(value: Any) -> str | None:
    if value is None:
        return None
    positions: list[tuple[int, str]] = []
    for word, indexes in _object(value).items():
        if not isinstance(indexes, list) or any(
            _integer(index) is None for index in indexes
        ):
            raise ValueError("Invalid OpenAlex abstract index")
        positions.extend((index, word) for index in indexes)
    return " ".join(word for _, word in sorted(positions)) or None


def _openalex(item: dict[str, Any]) -> PaperMetadata:
    location = _object(item.get("primary_location"))
    open_access = _object(item.get("best_oa_location"))
    source = _object(location.get("source"))
    doi = _doi(item.get("doi"))
    return PaperMetadata(
        title=_required_text(item.get("title")),
        authors=[
            name
            for entry in _records(item.get("authorships", []))
            if (name := _text(_object(entry.get("author")).get("display_name")))
        ],
        year=_integer(item.get("publication_year")),
        publication_date=_text(item.get("publication_date")),
        abstract=_openalex_abstract(item.get("abstract_inverted_index")),
        venue=_text(source.get("display_name")),
        doi=doi,
        citation_count=_integer(item.get("cited_by_count")),
        sources=[
            PaperSource(
                platform=Platform.OPENALEX,
                record_id=_required_text(item.get("id")),
                landing_page_url=_text(location.get("landing_page_url"))
                or _text(item.get("id")),
                pdf_url=_text(open_access.get("pdf_url"))
                or _text(location.get("pdf_url")),
                external_ids={
                    key: value
                    for key, raw in _object(item.get("ids")).items()
                    if (value := _text(raw))
                },
                author_ids=[
                    author_id
                    for entry in _records(item.get("authorships", []))
                    if (author_id := _text(_object(entry.get("author")).get("id")))
                ],
                venue_id=_text(source.get("id")),
            )
        ],
    )


def _semantic_scholar(item: dict[str, Any]) -> PaperMetadata:
    raw_external_ids = _object(item.get("externalIds"))
    external_ids = {
        key: value for key, raw in raw_external_ids.items() if (value := _text(raw))
    }
    corpus_id = _integer(raw_external_ids.get("CorpusId"))
    if corpus_id is not None:
        external_ids["CorpusId"] = str(corpus_id)
    return PaperMetadata(
        title=_required_text(item.get("title")),
        authors=[
            name
            for author in _records(item.get("authors", []))
            if (name := _text(author.get("name")))
        ],
        year=_integer(item.get("year")),
        publication_date=_text(item.get("publicationDate")),
        abstract=_text(item.get("abstract")),
        venue=_text(item.get("venue")),
        doi=_doi(external_ids.get("DOI")),
        citation_count=_integer(item.get("citationCount")),
        sources=[
            PaperSource(
                platform=Platform.SEMANTIC_SCHOLAR,
                record_id=_required_text(item.get("paperId")),
                landing_page_url=_text(item.get("url")),
                pdf_url=_text(_object(item.get("openAccessPdf")).get("url")),
                external_ids=external_ids,
                author_ids=[
                    author_id
                    for author in _records(item.get("authors", []))
                    if (author_id := _text(author.get("authorId")))
                ],
            )
        ],
    )


def _arxiv(item: dict[str, Any]) -> PaperMetadata:
    record_id = _required_text(item.get("id"))
    published = _text(item.get("published"))
    doi = _doi(item.get("doi"))
    authors = item.get("authors", [])
    if not isinstance(authors, list):
        raise ValueError("Invalid arXiv authors")
    external_ids = {"arxiv": record_id.split("/abs/")[-1]}
    if doi:
        external_ids["doi"] = doi
    return PaperMetadata(
        title=_required_text(item.get("title")),
        authors=[name for author in authors if (name := _text(author))],
        year=_year_from_date(published),
        publication_date=published,
        abstract=_text(item.get("abstract")),
        venue=_text(item.get("journal_ref")),
        doi=doi,
        sources=[
            PaperSource(
                platform=Platform.ARXIV,
                record_id=record_id,
                landing_page_url=record_id,
                pdf_url=next(
                    (
                        url
                        for link in _records(item.get("links", []))
                        if link.get("title") == "pdf"
                        or link.get("type") == "application/pdf"
                        if (url := _text(link.get("href")))
                    ),
                    None,
                ),
                external_ids=external_ids,
            )
        ],
    )


def _first_text(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError("Expected a list of text values")
    return next((text for entry in value if (text := _text(entry))), None)


def _crossref(item: dict[str, Any]) -> PaperMetadata:
    doi = _doi(item.get("DOI"))
    if doi is None:
        raise ValueError("Crossref metadata is missing its DOI")
    year = None
    for key in ("published", "published-print", "published-online", "issued"):
        parts = _object(item.get(key)).get("date-parts")
        if (
            isinstance(parts, list)
            and parts
            and isinstance(parts[0], list)
            and parts[0]
        ):
            year = _integer(parts[0][0])
            if year is not None:
                break
    authors = []
    for author in _records(item.get("author", [])):
        name = _text(author.get("name")) or " ".join(
            part for key in ("given", "family") if (part := _text(author.get(key)))
        )
        if name:
            authors.append(name)
    return PaperMetadata(
        title=_required_text(_first_text(item.get("title"))),
        authors=authors,
        year=year,
        abstract=_text(item.get("abstract")),
        venue=_first_text(item.get("container-title")),
        doi=doi,
        citation_count=_integer(item.get("is-referenced-by-count")),
        sources=[
            PaperSource(
                platform=Platform.CROSSREF,
                record_id=doi,
                landing_page_url=_text(item.get("URL")) or f"https://doi.org/{doi}",
                pdf_url=next(
                    (
                        url
                        for link in _records(item.get("link", []))
                        if link.get("content-type") == "application/pdf"
                        if (url := _text(link.get("URL")))
                    ),
                    None,
                ),
                external_ids={"doi": doi},
            )
        ],
    )


def normalize_papers(
    platform: Platform, payload: dict[str, Any]
) -> list[PaperMetadata]:
    if platform == Platform.CROSSREF:
        records = _records(_object(payload.get("message")).get("items"))
    elif platform == Platform.SEMANTIC_SCHOLAR:
        records = _records(payload.get("data"))
    else:
        records = _records(payload.get("results"))
    normalizer = {
        Platform.OPENALEX: _openalex,
        Platform.SEMANTIC_SCHOLAR: _semantic_scholar,
        Platform.ARXIV: _arxiv,
        Platform.CROSSREF: _crossref,
    }[platform]
    return [normalizer(item) for item in records]
