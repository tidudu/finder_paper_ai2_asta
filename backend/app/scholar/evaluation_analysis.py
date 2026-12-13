import csv
import html
import io
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from statistics import mean
from tempfile import NamedTemporaryFile

from pydantic import BaseModel

from app.scholar.evaluation import DATA_DIRECTORY, _read_csv, _title

HISTOGRAM_FILE = "match_percentage_histogram.svg"
SCATTER_FILE = "match_percentage_scatter.svg"
MATCHES_FILE = "paper_title_matches.csv"
REPORT_FILE = "brief_analyze.md"


class AnalysisSummary(BaseModel):
    histogram_file: str
    scatter_file: str
    matches_file: str
    report_file: str
    total_runs: int
    plotted_runs: int
    skipped_runs: int
    warnings: list[str]


@dataclass(frozen=True)
class _Paper:
    rank: int
    title: str


@dataclass(frozen=True)
class _Match:
    paper: _Paper
    reference_title: str
    reference_rank: int
    similarity: float


@dataclass(frozen=True)
class _Run:
    run_id: str
    qid: str
    system: str
    mode: str
    status: str
    papers: list[_Paper]
    references: list[str]
    matches: list[_Match]

    @property
    def reference_match(self) -> float | None:
        return len(self.matches) / len(self.references) if self.references else None

    @property
    def returned_match(self) -> float | None:
        return len(self.matches) / len(self.papers) if self.papers else None


def _read_references(path: Path) -> dict[str, list[str]]:
    rows = _read_csv(path)
    if not rows or not {"qid", "answer"} <= rows[0].keys():
        raise ValueError("Reference CSV must contain qid and answer columns and at least one row")
    references: dict[str, list[str]] = {}
    for row in rows:
        qid = row["qid"].strip()
        if not qid or qid in references:
            raise ValueError(f"Reference CSV has an empty or duplicate qid: {qid!r}")
        try:
            titles = json.loads(row["answer"])
        except json.JSONDecodeError as exc:
            raise ValueError(f"{qid}: invalid reference title list") from exc
        if (
            not isinstance(titles, list)
            or any(not isinstance(title, str) or not _title(title) for title in titles)
        ):
            raise ValueError(f"{qid}: reference titles must be a list of nonempty titles")
        references[qid] = titles
    return references


def _match_titles(papers: list[_Paper], references: list[str]) -> list[_Match]:
    normalized_references = [_title(title) for title in references]
    candidates: list[list[tuple[int, float]]] = []
    for paper in papers:
        normalized = _title(paper.title)
        scores = [
            (index, SequenceMatcher(None, normalized, reference, autojunk=False).ratio())
            for index, reference in enumerate(normalized_references)
        ]
        candidates.append(sorted(
            ((index, score) for index, score in scores if score > 0.8),
            key=lambda candidate: (-candidate[1], candidate[0]),
        ))

    owners: dict[int, int] = {}

    def assign(paper_index: int, seen: set[int]) -> bool:
        for reference_index, _ in candidates[paper_index]:
            if reference_index in seen:
                continue
            seen.add(reference_index)
            if reference_index not in owners or assign(owners[reference_index], seen):
                owners[reference_index] = paper_index
                return True
        return False

    for paper_index in range(len(papers)):
        assign(paper_index, set())
    matches = [
        _Match(
            papers[paper_index],
            references[reference_index],
            reference_index + 1,
            next(score for index, score in candidates[paper_index] if index == reference_index),
        )
        for reference_index, paper_index in owners.items()
    ]
    return sorted(matches, key=lambda match: match.paper.rank)


def _read_runs(
    path: Path, references: dict[str, list[str]]
) -> tuple[list[_Run], Counter[str], int]:
    rows = _read_csv(path)
    required = {
        "row_type", "run_id", "qid", "system", "mode", "run_status",
        "rank", "paper_title", "returned_count",
    }
    if not rows or not required <= rows[0].keys():
        raise ValueError("Evaluation CSV is empty or missing required columns")
    run_rows: dict[str, dict[str, str]] = {}
    papers: dict[str, list[_Paper]] = defaultdict(list)
    paper_metadata: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for row in rows:
        run_id = row["run_id"].strip()
        if not run_id:
            raise ValueError("Evaluation row is missing run_id")
        if row["row_type"] == "run":
            if run_id in run_rows:
                raise ValueError(f"Duplicate evaluation run_id: {run_id}")
            run_rows[run_id] = row
        elif row["row_type"] == "paper":
            try:
                rank = int(row["rank"])
            except ValueError as exc:
                raise ValueError(f"{run_id}: invalid paper rank") from exc
            if rank < 1 or not _title(row["paper_title"]):
                raise ValueError(f"{run_id}: paper rank must be positive and title must not be empty")
            papers[run_id].append(_Paper(rank, row["paper_title"]))
            paper_metadata[run_id].append((row["qid"], row["system"], row["run_status"]))
        else:
            raise ValueError(f"Invalid evaluation row type: {row['row_type']!r}")
    if not run_rows:
        raise ValueError("Evaluation CSV contains no runs")
    if unknown := papers.keys() - run_rows.keys():
        raise ValueError(f"Paper rows have no matching run: {', '.join(sorted(unknown))}")

    runs: list[_Run] = []
    skipped: Counter[str] = Counter()
    for run_id, row in run_rows.items():
        status = row["run_status"]
        if status not in {"completed", "partial", "sample", "failed", "refused", "no_actionable_data"}:
            raise ValueError(f"{run_id}: invalid run status: {status!r}")
        run_papers = sorted(papers[run_id], key=lambda paper: paper.rank)
        if len({paper.rank for paper in run_papers}) != len(run_papers):
            raise ValueError(f"{run_id}: duplicate paper rank")
        if any(metadata != (row["qid"], row["system"], status) for metadata in paper_metadata[run_id]):
            raise ValueError(f"{run_id}: paper and run metadata do not match")
        try:
            returned_count = int(row["returned_count"])
        except ValueError as exc:
            raise ValueError(f"{run_id}: invalid returned_count") from exc
        if returned_count != len(run_papers):
            raise ValueError(f"{run_id}: returned_count does not match paper rows")
        if status not in {"completed", "partial"}:
            skipped[status] += 1
            continue
        qid = row["qid"].strip()
        if not qid or not row["system"].strip():
            raise ValueError(f"{run_id}: missing qid or system")
        if qid not in references:
            raise ValueError(f"{qid}: no matching reference question")
        targets = references[qid]
        runs.append(_Run(
            run_id, qid, row["system"], row["mode"], status,
            run_papers, targets, _match_titles(run_papers, targets),
        ))
    if not runs:
        raise ValueError("Evaluation CSV has no completed or partial runs to analyze")
    return runs, skipped, len(run_rows)


def _svg_start(title: str) -> list[str]:
    return [
        '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="500" viewBox="0 0 800 500" role="img">',
        f"<title>{title}</title>",
        '<rect width="800" height="500" fill="white"/>',
        '<g font-family="sans-serif" font-size="12" fill="#222">',
        f'<text x="400" y="26" text-anchor="middle" font-size="18">{title}</text>',
        '<path d="M 75 55 V 410 H 750" fill="none" stroke="#333"/>',
    ]


def _histogram(runs: list[_Run]) -> str:
    series = (
        ("Reference matched", "#486a85"),
        ("Reference unmatched", "#a9c2d1"),
        ("Returned matched", "#ba6b29"),
        ("Returned unmatched", "#edc299"),
    )
    bins: dict[str, list[int]] = {label: [0] * 10 for label, _ in series}
    for run in runs:
        for label, total in (
            ("Reference matched", len(run.references)),
            ("Returned matched", len(run.papers)),
        ):
            if total:
                matched = len(run.matches)
                bins[label][min(matched * 10 // total, 9)] += 1
                bins[label.replace("matched", "unmatched")][min((total - matched) * 10 // total, 9)] += 1
    maximum = max((max(values) for values in bins.values()), default=0) or 1
    svg = _svg_start("Match and non-match percentage distribution")
    for index, (label, color) in enumerate(series):
        x = 95 + index * 175
        svg.append(f'<rect x="{x}" y="38" width="10" height="10" fill="{color}"/>')
        svg.append(f'<text x="{x + 14}" y="47">{label}</text>')
    svg.append('<text x="20" y="230" transform="rotate(-90 20 230)" text-anchor="middle">Runs</text>')
    for tick in range(5):
        y = 410 - tick * 355 / 4
        svg.append(f'<text x="68" y="{y + 4:.1f}" text-anchor="end">{maximum * tick / 4:g}</text>')
    for index in range(10):
        x = 75 + index * 67.5
        for series_index, (label, color) in enumerate(series):
            count = bins[label][index]
            height = count / maximum * 355
            svg.append(f'<rect x="{x + 3 + series_index * 15:.1f}" y="{410 - height:.1f}" width="14" height="{height:.1f}" fill="{color}"><title>{label}: {count} runs</title></rect>')
        svg.append(f'<text x="{x:.1f}" y="428" text-anchor="middle">{index * 10}%</text>')
    svg.append('<text x="750" y="428" text-anchor="middle">100%</text>')
    svg.append('<text x="412" y="463" text-anchor="middle">Percentage per run (last bin includes 100%)</text>')
    return "\n".join([*svg, "</g>", "</svg>"])


def _scatter(runs: list[_Run]) -> str:
    svg = _svg_start("Matched percentages: reference vs. returned")
    svg.extend([
        '<circle cx="595" cy="46" r="5" fill="#486a85"/>',
        '<text x="607" y="50">Completed</text>',
        '<rect x="680" y="41" width="10" height="10" fill="#d08a42"/>',
        '<text x="697" y="50">Partial</text>',
    ])
    svg.append('<path d="M 75 410 L 750 55" fill="none" stroke="#888" stroke-dasharray="5 5"/>')
    svg.append('<text x="20" y="230" transform="rotate(-90 20 230)" text-anchor="middle">Returned matched (%)</text>')
    svg.append('<text x="412" y="463" text-anchor="middle">Reference matched (%)</text>')
    for tick in range(5):
        x = 75 + tick * 675 / 4
        y = 410 - tick * 355 / 4
        svg.append(f'<text x="{x:.1f}" y="428" text-anchor="middle">{tick * 25}</text>')
        svg.append(f'<text x="68" y="{y + 4:.1f}" text-anchor="end">{tick * 25}</text>')
    plotted = 0
    for run in runs:
        reference_fraction = run.reference_match
        returned_fraction = run.returned_match
        if reference_fraction is None or returned_fraction is None:
            continue
        plotted += 1
        x = 75 + reference_fraction * 675
        y = 410 - returned_fraction * 355
        label = html.escape(
            f"{run.qid} | {run.system} | {run.status} | "
            f"reference matched {reference_fraction:.1%} | returned matched {returned_fraction:.1%}"
        )
        if run.status == "completed":
            svg.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="5" fill="#486a85"><title>{label}</title></circle>')
        else:
            svg.append(f'<rect x="{x - 5:.2f}" y="{y - 5:.2f}" width="10" height="10" fill="#d08a42"><title>{label}</title></rect>')
    if not plotted:
        svg.append('<text x="412" y="235" text-anchor="middle">No runs have both percentages</text>')
    return "\n".join([*svg, "</g>", "</svg>"])


def _match_csv(runs: list[_Run]) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([
        "run_id", "qid", "system", "mode", "run_status", "record_type", "rank", "paper_title",
        "matched_reference_title", "reference_rank", "rank_difference",
        "title_similarity", "matched",
    ])
    for run in runs:
        by_rank = {match.paper.rank: match for match in run.matches}
        for paper in run.papers:
            match = by_rank.get(paper.rank)
            writer.writerow([
                run.run_id, run.qid, run.system, run.mode, run.status,
                "matched" if match else "returned_unmatched",
                paper.rank, paper.title, match.reference_title if match else "",
                match.reference_rank if match else "",
                paper.rank - match.reference_rank if match else "",
                f"{match.similarity:.6f}" if match else "", "true" if match else "false",
            ])
        matched_reference_ranks = {match.reference_rank for match in run.matches}
        for rank, title in enumerate(run.references, start=1):
            if rank not in matched_reference_ranks:
                writer.writerow([
                    run.run_id, run.qid, run.system, run.mode, run.status,
                    "reference_unmatched", "", "", title, rank, "", "", "false",
                ])
    return output.getvalue()


def _report(runs: list[_Run], skipped: Counter[str], total: int) -> str:
    groups: dict[tuple[str, str, str], list[_Run]] = defaultdict(list)
    for run in runs:
        groups[(run.system, run.mode, run.status)].append(run)
    match_count = sum(len(run.matches) for run in runs)
    lines = [
        "# Brief evaluation analysis",
        "",
        "Source: evaluation.csv compared with test.csv by qid.",
        f"Runs: {total}; analyzed: {len(runs)}; excluded: {sum(skipped.values())}. "
        f"Returned paper rows: {sum(len(run.papers) for run in runs)}; matched: {match_count}.",
    ]
    if skipped:
        lines.append("Excluded runs: " + ", ".join(
            f"{reason}: {count}" for reason, count in sorted(skipped.items())
        ) + ".")
    lines += [
        "",
        "Titles are normalized for case, Unicode, punctuation and whitespace. "
        "A match requires character similarity above 80%; matching is one-to-one within each run. "
        "Similarity uses the SequenceMatcher ratio. These are approximate matches, not verified identities.",
        "",
        "## Results",
        "",
    ]
    for (system, mode, status), group in sorted(groups.items()):
        reference_values = [value for run in group if (value := run.reference_match) is not None]
        returned_values = [value for run in group if (value := run.returned_match) is not None]
        reference_summary = (
            f"{mean(reference_values):.1%} matched, {1 - mean(reference_values):.1%} unmatched "
            f"({len(reference_values)} runs)"
            if reference_values else "not available (empty reference sets)"
        )
        returned_summary = (
            f"{mean(returned_values):.1%} matched, {1 - mean(returned_values):.1%} unmatched "
            f"({len(returned_values)} runs)"
            if returned_values else "not available (empty returned sets)"
        )
        lines.append(
            f"- System: {system}; mode: {mode or 'not recorded'}; status: {status}; "
            f"runs: {len(group)}; mean reference percentages: {reference_summary}; "
            f"mean returned percentages: {returned_summary}."
        )
    lines += ["", "## Per-run results", ""]
    for run in runs:
        reference_fraction = run.reference_match
        returned_fraction = run.returned_match
        reference_summary = (
            f"{reference_fraction:.1%} matched, {1 - reference_fraction:.1%} unmatched"
            if reference_fraction is not None else "not available (empty set)"
        )
        returned_summary = (
            f"{returned_fraction:.1%} matched, {1 - returned_fraction:.1%} unmatched"
            if returned_fraction is not None else "not available (empty set)"
        )
        lines.append(
            f"- {run.qid} ({run.system}, {run.mode or 'mode not recorded'}, {run.status}, "
            f"run {run.run_id}): {len(run.matches)} matches; "
            f"reference titles: {len(run.references)} ({reference_summary}); "
            f"returned papers: {len(run.papers)} ({returned_summary})."
        )
    lines += [
        "",
        "For each set, matched percentage is matched titles divided by the set size; "
        "unmatched percentage uses the remaining titles over the same set size. "
        "Percentages are unavailable for empty sets. Group means average available per-run percentages. "
        "The histogram shows all four percentage distributions; the scatter compares matched percentages "
        "and excludes runs with either set empty.",
        "",
        "Partial runs may be missing sources. The plots combine systems and modes; compare systems only "
        "on matching questions and conditions. A missing match does not prove a paper is irrelevant. "
        "Reference answers may be incomplete, and approximate title matches can be wrong.",
        "",
        f"Charts: [{HISTOGRAM_FILE}]({HISTOGRAM_FILE}) and [{SCATTER_FILE}]({SCATTER_FILE}). "
        f"Paper-level details: [{MATCHES_FILE}]({MATCHES_FILE}).",
        "",
    ]
    return "\n".join(lines)


def _write_file(path: Path, content: str) -> None:
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent,
            prefix=".analysis-", delete=False,
        ) as output:
            temporary = Path(output.name)
            output.write(content)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def analyze_evaluation() -> AnalysisSummary:
    references = _read_references(DATA_DIRECTORY / "test.csv")
    runs, skipped, total = _read_runs(DATA_DIRECTORY / "evaluation.csv", references)
    warnings = [f"Excluded {count} run(s): {reason}" for reason, count in sorted(skipped.items())]
    without_scatter = sum(
        run.reference_match is None or run.returned_match is None for run in runs
    )
    if without_scatter:
        warnings.append(
            f"{without_scatter} analyzed run(s) omitted from scatter: reference or returned set is empty"
        )
    outputs = {
        HISTOGRAM_FILE: _histogram(runs),
        SCATTER_FILE: _scatter(runs),
        MATCHES_FILE: _match_csv(runs),
        REPORT_FILE: _report(runs, skipped, total),
    }
    for filename, content in outputs.items():
        _write_file(DATA_DIRECTORY / filename, content)
    return AnalysisSummary(
        histogram_file=HISTOGRAM_FILE,
        scatter_file=SCATTER_FILE,
        matches_file=MATCHES_FILE,
        report_file=REPORT_FILE,
        total_runs=total,
        plotted_runs=sum(bool(run.references or run.papers) for run in runs),
        skipped_runs=sum(skipped.values()),
        warnings=warnings,
    )
