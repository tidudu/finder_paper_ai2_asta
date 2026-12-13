import csv
import json
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.routes import research
from app.scholar.paper_finder_schemas import PaperFinderRequest, PaperFinderResponse
from app.scholar.schemas import PaperSearchRequest, PaperSearchResponse


@pytest.fixture
def benchmark_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    dataset = tmp_path / "questions.csv"
    with dataset.open("w", encoding="utf-8-sig", newline="") as source:
        writer = csv.DictWriter(source, fieldnames=["qid", "question"])
        writer.writeheader()
        for index in range(4):
            writer.writerow(
                {"qid": f"q{index}", "question": f"Question {index}?\nMore detail"}
            )
    monkeypatch.setattr(research, "BENCHMARK_DATASET", dataset)
    monkeypatch.setattr(research, "BENCHMARK_OUTPUT", tmp_path / "benchmark_results.csv")
    app = FastAPI()
    app.include_router(research.router)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def search_mocks(monkeypatch: pytest.MonkeyPatch) -> tuple[AsyncMock, AsyncMock]:
    search_response = PaperSearchResponse.model_validate(
        {
            "analysis": {
                "raw_question": "question",
                "ask_time": "2026-12-11T00:00:00Z",
                "rewrite_questions": {"academic": "academic", "non_academic": "plain"},
                "keywords": ["keyword"],
                "field": None,
                "major": None,
                "year_require": None,
                "location": None,
            },
            "plan": {
                "searches": [{"platform": "arxiv", "query": "query"}],
                "reason": "reason",
            },
            "platform_results": [],
            "papers": [],
            "partial": False,
        }
    )
    finder_response = PaperFinderResponse.model_validate(
        {
            "request_id": "test-run",
            "operation_mode": "infer",
            "workflow": "broad",
            "status": "partial",
            "analysis": {"status": "partial", "query_type": "BROAD_BY_DESCRIPTION"},
            "specifications": {},
            "plan": {"workflow": "broad", "operation_mode": "infer"},
            "platform_results": [],
            "papers": [],
            "partial": True,
            "response_text": "No papers found",
            "warnings": ["Partial results"],
            "paper_assessments": {},
            "stop_reason": "budget",
        }
    )
    papers = AsyncMock(return_value=search_response)
    finder = AsyncMock(return_value=finder_response)
    monkeypatch.setattr(research, "search_papers", papers)
    monkeypatch.setattr(research, "search_paper_finder", finder)
    return papers, finder


@pytest.mark.parametrize(
    ("start_row", "end_row", "indices"),
    [(1, 1, [0]), (2, 4, [1, 2, 3]), (4, 20, [3])],
)
@pytest.mark.parametrize("existing", ["missing", "empty", "populated"])
def test_benchmark_runs_range_in_order_and_appends_csv(
    benchmark_client: TestClient,
    search_mocks: tuple[AsyncMock, AsyncMock],
    start_row: int,
    end_row: int,
    indices: list[int],
    existing: str,
) -> None:
    output = research.BENCHMARK_OUTPUT
    old_rows = []
    if existing == "empty":
        output.touch()
    elif existing == "populated":
        old_row = {
            "qid": "old-qid",
            "question": "Previously saved question",
            "system": "papers",
            "limit": "10",
            "elapsed_seconds": "1.5",
            "response": '{"papers":[]}',
        }
        with output.open("w", encoding="utf-8-sig", newline="") as destination:
            writer = csv.DictWriter(destination, fieldnames=list(old_row))
            writer.writeheader()
            writer.writerow(old_row)
        old_rows.append(old_row)
    number = len(indices)
    papers, finder = search_mocks
    calls = Mock()
    calls.attach_mock(papers, "papers")
    calls.attach_mock(finder, "papersfinder")

    response = benchmark_client.post(
        "/research/benchmark",
        json={"start_row": start_row, "end_row": end_row, "limit": 10},
    )

    assert response.status_code == 200
    assert response.json() == {
        "start_row": start_row,
        "end_row": end_row,
        "number_of_questions": number,
        "limit": 10,
        "total_runs": number * 2,
        "output_file": "benchmark_results.csv",
    }
    assert [call[0] for call in calls.mock_calls] == [
        system for _ in range(number) for system in ("papers", "papersfinder")
    ]
    for call_index, question_index in enumerate(indices):
        question = f"Question {question_index}?\nMore detail"
        assert papers.await_args_list[call_index].args == (
            PaperSearchRequest(question=question, limit=10),
        )
        assert finder.await_args_list[call_index].args == (
            PaperFinderRequest(question=question, limit=10),
        )
    with output.open(encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    assert rows[: len(old_rows)] == old_rows
    rows = rows[len(old_rows) :]
    assert len(rows) == number * 2
    for index, row in enumerate(rows):
        mock = papers if index % 2 == 0 else finder
        question_index = indices[index // 2]
        assert row["qid"] == f"q{question_index}"
        assert row["question"] == f"Question {question_index}?\nMore detail"
        assert row["system"] == ("papers" if index % 2 == 0 else "papersfinder")
        assert row["limit"] == "10"
        assert float(row["elapsed_seconds"]) >= 0
        assert json.loads(row["response"]) == mock.return_value.model_dump(mode="json")
    assert not list(output.parent.glob(".benchmark-*.csv"))


@pytest.mark.parametrize("status_code", [502, 503, 504])
def test_benchmark_stops_on_failure_and_preserves_old_csv(
    benchmark_client: TestClient,
    search_mocks: tuple[AsyncMock, AsyncMock],
    status_code: int,
) -> None:
    papers, finder = search_mocks
    finder.side_effect = HTTPException(
        status_code=status_code, detail="upstream error", headers={"Retry-After": "5"}
    )
    old_data = (
        b"qid,question,system,limit,elapsed_seconds,response\r\n"
        b'old,Old question,papers,10,1,"{""papers"":[]}"\r\n'
    )
    research.BENCHMARK_OUTPUT.write_bytes(old_data)

    response = benchmark_client.post(
        "/research/benchmark", json={"start_row": 1, "end_row": 3, "limit": 10}
    )

    assert response.status_code == status_code
    assert response.json()["detail"] == "upstream error"
    assert response.headers["Retry-After"] == "5"
    assert papers.await_count == finder.await_count == 1
    assert research.BENCHMARK_OUTPUT.read_bytes() == old_data
    assert not list(research.BENCHMARK_OUTPUT.parent.glob(".benchmark-*.csv"))


@pytest.mark.parametrize(
    "payload",
    [
        {"start_row": 0, "end_row": 1, "limit": 10},
        {"start_row": 1, "end_row": 0, "limit": 10},
        {"start_row": 3, "end_row": 2, "limit": 10},
        {"start_row": 1, "end_row": 1, "limit": 0},
        {"start_row": 1, "end_row": 1, "limit": 21},
    ],
)
def test_benchmark_rejects_invalid_input_before_search(
    benchmark_client: TestClient,
    search_mocks: tuple[AsyncMock, AsyncMock],
    payload: dict[str, int],
) -> None:
    assert benchmark_client.post("/research/benchmark", json=payload).status_code == 422
    for mock in search_mocks:
        mock.assert_not_awaited()
    assert not research.BENCHMARK_OUTPUT.exists()


@pytest.mark.parametrize("dataset", [None, "wrong_column\nvalue\n", "question\n\n\"\"\n"])
def test_benchmark_rejects_missing_or_invalid_dataset(
    benchmark_client: TestClient,
    search_mocks: tuple[AsyncMock, AsyncMock],
    dataset: str | None,
) -> None:
    if dataset is None:
        research.BENCHMARK_DATASET.unlink()
    else:
        research.BENCHMARK_DATASET.write_text(dataset, encoding="utf-8")
    response = benchmark_client.post(
        "/research/benchmark", json={"start_row": 1, "end_row": 1}
    )
    assert response.status_code == 500
    for mock in search_mocks:
        mock.assert_not_awaited()


def test_benchmark_reports_write_failure(
    benchmark_client: TestClient,
    search_mocks: tuple[AsyncMock, AsyncMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        research,
        "BENCHMARK_OUTPUT",
        research.BENCHMARK_OUTPUT.parent / "missing" / "results.csv",
    )
    response = benchmark_client.post(
        "/research/benchmark", json={"start_row": 1, "end_row": 1}
    )
    assert response.status_code == 500
    for mock in search_mocks:
        mock.assert_not_awaited()


@pytest.mark.parametrize("existing", [False, True])
def test_benchmark_empty_range_does_not_change_results(
    benchmark_client: TestClient,
    search_mocks: tuple[AsyncMock, AsyncMock],
    existing: bool,
) -> None:
    if existing:
        research.BENCHMARK_OUTPUT.write_bytes(b"unchanged data\n")
    response = benchmark_client.post(
        "/research/benchmark", json={"start_row": 5, "end_row": 50}
    )
    assert response.status_code == 200
    assert response.json()["number_of_questions"] == 0
    assert response.json()["total_runs"] == 0
    for mock in search_mocks:
        mock.assert_not_awaited()
    if existing:
        assert research.BENCHMARK_OUTPUT.read_bytes() == b"unchanged data\n"
    else:
        assert not research.BENCHMARK_OUTPUT.exists()


def test_benchmark_skips_blank_questions_without_shifting_range(
    benchmark_client: TestClient,
    search_mocks: tuple[AsyncMock, AsyncMock],
) -> None:
    research.BENCHMARK_DATASET.write_text(
        'qid,question\nq0,First\nq1,"   "\nq2,Third\nq3,Fourth\n',
        encoding="utf-8-sig",
    )
    response = benchmark_client.post(
        "/research/benchmark", json={"start_row": 2, "end_row": 3}
    )
    assert response.status_code == 200
    assert response.json()["number_of_questions"] == 1
    papers, finder = search_mocks
    papers.assert_awaited_once_with(PaperSearchRequest(question="Third", limit=10))
    finder.assert_awaited_once_with(PaperFinderRequest(question="Third", limit=10))


def test_benchmark_repeated_ranges_append_again(
    benchmark_client: TestClient,
    search_mocks: tuple[AsyncMock, AsyncMock],
) -> None:
    for _ in range(2):
        response = benchmark_client.post(
            "/research/benchmark", json={"start_row": 2, "end_row": 2}
        )
        assert response.status_code == 200
    with research.BENCHMARK_OUTPUT.open(encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    assert len(rows) == 4
    assert [row["qid"] for row in rows] == ["q1"] * 4
    assert [row["system"] for row in rows] == ["papers", "papersfinder"] * 2
    for mock in search_mocks:
        assert mock.await_count == 2
