"""Offline scoring. Reference answers are loaded only by evaluate_benchmark."""

import csv
import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import BaseModel

from app.scholar.schemas import PaperMetadata

DATA_DIRECTORY = Path(__file__).resolve().parents[2] / "datasets" / "pasa" / "RealScholarQuery"
MANUAL_FIELDS = (
    "relevance", "evidence_url", "evidence_note", "assessor",
    "manual_effort_seconds", "api_llm_cost", "notes",
)
FIELDS = [
    "row_type", "run_id", "benchmark_sha256", "reference_sha256",
    "qid", "question", "system", "submitted_query", "mode", "search_date",
    "filters", "run_status", "elapsed_seconds", "manual_effort_seconds",
    "api_llm_cost", "rank", "paper_key", "paper_title", "doi", "arxiv_id",
    "paper_url", "publication_date", "reference_match", "match_method",
    "matched_reference_id", "relevance", "evidence_url", "evidence_note",
    "assessor", "notes", "returned_count", "duplicates_removed",
    "reference_count", "reference_hits", "reference_recall",
    "hit", "reciprocal_rank", "labelled_count", "relevant_count",
    "irrelevant_count", "uncertain_count", "precision_lower",
    "precision_upper",
]


class EvaluationSummary(BaseModel):
    output_file: str
    runs: int
    paper_rows: int
    sample_runs: int
    warnings: list[str]


class _Response(BaseModel):
    papers: list[PaperMetadata]
    partial: bool = False
    status: str = "completed"
    operation_mode: str = ""
    workflow: str = ""
    stop_reason: str = ""


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, strict=True)
        if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)):
            raise ValueError(f"{path.name}: missing or duplicate columns")
        rows = list(reader)
    if any(None in row or any(value is None for value in row.values()) for row in rows):
        raise ValueError(f"{path.name}: malformed CSV row")
    return rows


def _title(value: str) -> str:
    return " ".join(
        re.sub(r"[^\w\s]", " ", unicodedata.normalize("NFKC", value).casefold()).split()
    )


def _arxiv(value: str) -> str:
    match = re.fullmatch(
        r"(?:https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/|arxiv:)?"
        r"(\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?(?:\.pdf)?",
        value.strip(), re.IGNORECASE,
    )
    return match.group(1).lower() if match else ""


def _paper_arxiv(paper: PaperMetadata) -> str:
    ids: set[str] = set()
    for source in paper.sources:
        values = [source.landing_page_url or "", source.pdf_url or ""]
        values.extend(
            value for key, value in source.external_ids.items()
            if key.lower() == "arxiv"
        )
        if source.platform.value == "arxiv":
            values.append(source.record_id)
        ids.update(identifier for value in values if (identifier := _arxiv(value)))
    if len(ids) > 1:
        raise ValueError(f"Conflicting arXiv identifiers for {paper.title}")
    return next(iter(ids), "")


def _doi(value: str | None) -> str:
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)", "", value or "", flags=re.I).strip().lower()


def _references(path: Path) -> dict[str, tuple[str, dict[str, str]]]:
    result: dict[str, tuple[str, dict[str, str]]] = {}
    for row in _read_csv(path):
        qid = row["qid"]
        titles = json.loads(row["answer"])
        ids = json.loads(row["answer_arxiv_id"])
        if (
            not qid or qid in result or not isinstance(titles, list)
            or not isinstance(ids, list) or not ids or len(ids) != len(titles)
            or not all(isinstance(item, str) for item in titles + ids)
        ):
            raise ValueError(f"Invalid reference record: {qid}")
        references: dict[str, str] = {}
        for identifier, title in zip(ids, titles, strict=True):
            canonical = _arxiv(identifier)
            if not canonical or canonical in references:
                raise ValueError(f"Invalid or duplicate reference ID: {qid}")
            references[canonical] = _title(title)
        result[qid] = (row["question"], references)
    return result


def evaluate_benchmark() -> EvaluationSummary:
    benchmark = DATA_DIRECTORY / "benchmark_result.csv"
    reference = DATA_DIRECTORY / "test.csv"
    output = DATA_DIRECTORY / "evaluation.csv"
    benchmark_hash = hashlib.sha256(benchmark.read_bytes()).hexdigest()
    reference_hash = hashlib.sha256(reference.read_bytes()).hexdigest()
    all_runs = _read_csv(benchmark)
    runs = [row for row in all_runs if row.get("qid", "").strip()]
    if not runs:
        raise ValueError("Benchmark has no runs")
    references = _references(reference)
    old_rows = _read_csv(output) if output.exists() else []
    manual = {
        (row.get("run_id", ""), row.get("paper_key", "")): row
        for row in old_rows if any(row.get(field, "") for field in MANUAL_FIELDS)
    }
    if any(not key[0] for key in manual):
        raise ValueError("Existing manual rows lack run_id; archive them before evaluation")
    rows: list[dict[str, str]] = []
    seen_runs: set[str] = set()
    restored: set[tuple[str, str]] = set()
    warnings: list[str] = []
    if len(all_runs) != len(runs):
        warnings.append(f"Skipped {len(all_runs) - len(runs)} searches without qid")
    sample_runs = 0
    paper_count = 0
    for raw in runs:
        qid, system = raw["qid"], raw["system"]
        if qid not in references or not system.strip():
            raise ValueError(f"Unknown qid or empty system: {qid}")
        question, targets = references[qid]
        if " ".join(question.split()) != " ".join(raw["question"].split()):
            raise ValueError(f"Question does not match reference qid: {qid}")
        if int(raw["limit"]) < 1:
            raise ValueError(f"{qid}/{system}: benchmark limit must be positive")
        elapsed = float(raw["elapsed_seconds"])
        if not math.isfinite(elapsed) or elapsed < 0:
            raise ValueError(f"{qid}/{system}: invalid elapsed_seconds")
        payload = _Response.model_validate_json(raw["response"])
        run_id = hashlib.sha256(
            json.dumps(raw, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        if run_id in seen_runs:
            raise ValueError("Duplicate benchmark run")
        seen_runs.add(run_id)
        sample = (
            "SAMPLE ONLY" in raw["response"].upper()
            or payload.workflow == "sample" or payload.stop_reason == "sample_only"
        )
        run_status = "sample" if sample else "partial" if payload.partial else payload.status
        if run_status not in {"sample", "completed", "partial", "failed", "refused", "no_actionable_data"}:
            raise ValueError(f"Unsupported run status: {run_status}")
        base = {
            "run_id": run_id, "benchmark_sha256": benchmark_hash,
            "reference_sha256": reference_hash, "qid": qid,
            "question": raw["question"], "system": system,
            "submitted_query": raw.get("submitted_query") or raw["question"],
            "mode": payload.operation_mode,
            "search_date": raw.get("search_date", ""),
            "filters": raw.get("filters", ""), "run_status": run_status,
            "elapsed_seconds": "" if sample else str(elapsed),
        }
        run_row = {**base, "row_type": "run", "paper_key": ""}
        paper_rows: list[dict[str, str]] = []
        seen_ids: set[str] = set()
        duplicates = 0
        hits: set[str] = set()
        first_hit = 0
        for paper in ([] if sample else payload.papers):
            arxiv, doi = _paper_arxiv(paper), _doi(paper.doi)
            title = _title(paper.title)
            keys = {key for key in (
                f"arxiv:{arxiv}" if arxiv else "",
                f"doi:{doi}" if doi else "",
                f"title:{title}" if title and not (arxiv or doi) else "",
            ) if key}
            if not keys:
                raise ValueError("Paper has no usable identifier or title")
            if keys & seen_ids:
                duplicates += 1
                seen_ids.update(keys)
                continue
            seen_ids.update(keys)
            title_matches = [identifier for identifier, value in targets.items() if title and value == title]
            matched = arxiv if arxiv in targets else (
                title_matches[0] if not arxiv and len(title_matches) == 1 else ""
            )
            method = "arxiv_id" if arxiv in targets else "exact_normalized_title" if matched else ""
            rank = len(paper_rows) + 1
            if matched:
                hits.add(matched)
                first_hit = first_hit or rank
            key = f"arxiv:{arxiv}" if arxiv else f"doi:{doi}" if doi else f"title:{title}"
            row = {
                **base, "row_type": "paper", "rank": str(rank), "paper_key": key,
                "paper_title": paper.title, "doi": doi, "arxiv_id": arxiv,
                "paper_url": next((source.landing_page_url for source in paper.sources if source.landing_page_url), ""),
                "publication_date": paper.publication_date or "",
                "reference_match": "true" if matched else "false" if arxiv else "uncertain",
                "match_method": method, "matched_reference_id": matched,
            }
            paper_rows.append(row)
        for row in [run_row, *paper_rows]:
            key_pair = (run_id, row["paper_key"])
            if previous := manual.get(key_pair):
                if previous.get("reference_sha256") != reference_hash:
                    raise ValueError("References changed; archive prior manual evaluation first")
                row.update({field: previous.get(field, "") for field in MANUAL_FIELDS})
                restored.add(key_pair)
            if row.get("relevance", "") not in {"", "relevant", "irrelevant", "uncertain"}:
                raise ValueError("Invalid manual relevance label")
        labelled = sum(bool(row.get("relevance")) for row in paper_rows)
        counts = {
            label: sum(row.get("relevance") == label for row in paper_rows)
            for label in ("relevant", "irrelevant", "uncertain")
        }
        run_row.update({
            "returned_count": str(len(paper_rows)),
            "duplicates_removed": str(duplicates),
            "reference_count": str(len(targets)),
        })
        if run_status in {"completed", "partial"}:
            run_row.update({
                "reference_hits": str(len(hits)),
                "reference_recall": str(len(hits) / len(targets)),
                "hit": str(int(bool(hits))),
                "reciprocal_rank": str(1 / first_hit if first_hit else 0),
                "labelled_count": str(labelled),
                **{f"{label}_count": str(count) for label, count in counts.items()},
            })
            if labelled == len(paper_rows):
                returned = len(paper_rows)
                run_row.update({
                    "precision_lower": str(counts["relevant"] / returned if returned else 0),
                    "precision_upper": str(
                        (counts["relevant"] + counts["uncertain"]) / returned if returned else 0
                    ),
                })
        else:
            warnings.append(f"{qid}/{system}: {run_status} excluded from metrics")
        sample_runs += int(sample)
        paper_count += len(paper_rows)
        rows.extend([run_row, *paper_rows])
    if set(manual) - restored:
        raise ValueError("Evaluation would discard manual annotations; archive the existing CSV first")
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8-sig", newline="", dir=output.parent,
            prefix=".evaluation-", suffix=".csv", delete=False,
        ) as file:
            temporary = Path(file.name)
            writer = csv.DictWriter(file, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        if hashlib.sha256(benchmark.read_bytes()).hexdigest() != benchmark_hash or hashlib.sha256(reference.read_bytes()).hexdigest() != reference_hash:
            raise ValueError("Input changed during evaluation; retry after benchmark completes")
        temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return EvaluationSummary(
        output_file=output.name, runs=len(runs), paper_rows=paper_count,
        sample_runs=sample_runs, warnings=warnings,
    )
