# FastAPI Project - Backend

## Requirements

* [Docker](https://www.docker.com/).
* [uv](https://docs.astral.sh/uv/) for Python package and environment management.

## Local Development

Run the backend locally and connect it to PostgreSQL in Docker Compose.

From the project root, start PostgreSQL and Mailpit:

```console
$ docker compose up -d db mailpit
```

Then, from `./backend/`, install the dependencies, prepare the database, and start the development server:

```console
$ uv sync
$ uv run bash scripts/prestart.sh
$ uv run fastapi dev
```

The API is available at `http://localhost:8000`, with automatic interactive docs at `http://localhost:8000/docs`.

## General Workflow

Run backend commands from `./backend/` with `uv run`. Make sure your editor uses the Python interpreter at `.venv/bin/python` in the project root.

Modify or add SQLModel models for data and SQL tables in `./backend/app/models.py`, API endpoints in `./backend/app/api/`, CRUD (Create, Read, Update, Delete) utils in `./backend/app/crud.py`.

## PydanticAI

The AI integration is organized under `./backend/app/ai/`: provider/model setup is in `llm/`, agent factories are in `agents/`, and system prompts are in `prompts/`. Configure Claude with `CLAUDE_API_KEY` and `CLAUDE_MODEL`, OpenAI or an OpenAI-compatible provider with `OPENAI_API_KEY` and `OPENAI_MODEL`, or Gemini with `GEMINI_API_KEY` and `GEMINI_MODEL`. When multiple keys are configured, Claude takes precedence, followed by OpenAI-compatible providers and Gemini; a failed request does not switch providers. The optional `LLM_BASE_URL` applies to the selected provider. See the [environment setup](../development.md#the-env-file).

For the simulation, configure OpenRouter with `LLM_ENABLED=true`,
`OPENAI_API_KEY` set to the OpenRouter key,
`OPENAI_MODEL=nvidia/nemotron-3.5-lightning:free`, and
`LLM_BASE_URL=https://openrouter.ai/api/v1`. Users can choose another available
compatible model by changing `OPENAI_MODEL`. Leave
`CLAUDE_API_KEY` unset. Supply the key without `Bearer`: the OpenAI SDK adds
the `Authorization: Bearer <key>` header automatically. When switching
providers, clear or update `LLM_BASE_URL`, which is shared by all three.
Models used by research agents need tool-calling and structured-output
support. See the [Paper Finder Quickstart](docs/Paper_Finder_Quickstart.md#openrouter-and-other-openai-compatible-providers)
for details. Benchmark rows do not record the model ID, so record the model
and configuration separately for each run.

Create the assistant agent with `from app.ai.agents.assistant import create_assistant_agent`; call `await agent.run("your prompt")` to run it. The agent is created on demand and requires `LLM_ENABLED=true` and a configured provider API key.

## Scholarly metadata tools

The async functions in `app.scholar.openalex`, `app.scholar.semantic_scholar`,
`app.scholar.arxiv`, and `app.scholar.crossref` search for papers and retrieve
individual records. They return JSON-serializable dictionaries and can be
registered as PydanticAI tools, for example:

```python
from pydantic_ai import Agent

from app.ai.llm.model import create_llm_model
from app.scholar.openalex import get_openalex_work, search_openalex_works

agent = Agent(create_llm_model(), tools=[search_openalex_works, get_openalex_work])
```

Each provider keeps its own response shape; arXiv Atom feeds are converted into
objects with `total_results`, `start_index`, `items_per_page`, and `results`.
HTTP, parsing, and invalid-input errors are raised to the caller.

`app.core.config` loads the main `settings` and a separate `scholar_settings`
from the same environment and `.env` file. The scholar settings accept
`SCHOLAR_HTTP_TIMEOUT` (seconds, default
30), `SCHOLAR_CONTACT_EMAIL`, `OPENALEX_API_KEY`, and
`SEMANTIC_SCHOLAR_API_KEY`. The contact email and API keys are optional.
The provider URLs can be overridden using `OPENALEX_BASE_URL`,
`SEMANTIC_SCHOLAR_BASE_URL`, `ARXIV_BASE_URL`, and `CROSSREF_BASE_URL`;
their defaults are defined in `app/core/scholar_config.py`.

OpenAlex usage may incur charges depending on the account and query. Respect
each provider's rate limits; arXiv requires at most one request every three
seconds and one connection at a time across all machines under your control.
These functions do not coordinate rate limits across calls, processes, or machines.

## Public research-paper search API

`POST /api/v1/research/papers/search` accepts a research question without
authentication, authorization, or a database connection. Existing protected
endpoints are unchanged. The `/api/v1` prefix follows `API_V1_STR`.

```json
{
  "question": "Find research on using AI to detect crop diseases in Vietnam from 2022 to 2025",
  "limit": 10
}
```

`question` must contain 1-500 characters after trimming whitespace. `limit`
defaults to 5 and accepts 1-20. Configure `LLM_ENABLED=true`, one provider API
key, and optionally its model setting and `LLM_TEMPERATURE`. Provider keys and
contact settings are described above. The saved `qid` is looked up by exact
question text after trimming surrounding whitespace in `questions.csv`; it is
empty when there is no match. An optional `qid` selects the matching dataset
row if the same question appears more than once; otherwise the first match is used.

The workflow:

1. An LLM extracts the question's intent and rewrites it using both academic
   and everyday terminology. The response's `analysis` object has this shape:

   ```json
   {
     "raw_question": "Find research on using AI to detect crop diseases in Vietnam from 2022 to 2025",
     "rewrite_questions": {
       "academic": "Artificial intelligence for plant disease detection in Vietnam, 2022-2025",
       "non_academic": "How has AI been used to find crop diseases in Vietnam from 2022 to 2025?"
     },
     "keywords": ["artificial intelligence", "plant disease detection", "Vietnam"],
     "field": "Agricultural sciences",
     "major": "Plant pathology",
     "ask_time": "2026-12-09T07:49:06Z",
     "year_require": {"start_year": 2022, "end_year": 2025},
     "location": "Vietnam"
   }
   ```

   `raw_question` and UTC `ask_time` are set by the server, not generated by
   the LLM. Unknown field, major, publication-year requirement, and study
   location are null. Year bounds are inclusive and can be open-ended.
   Relative dates use `ask_time`; "last N years" includes the current year.

2. The finding agent formulates one query for each of the four platforms.
   `plan.searches` contains `{platform, query}` entries and `plan.reason`
   explains the choice. Available platform identifiers are `openalex`,
   `semantic_scholar`, `arxiv`, and `crossref`.
3. The four platforms run concurrently, retrieving at most `limit` records
   each. Each platform is called once, with one retry after 60 seconds if it
   fails and a 40-second timeout per attempt. These search
   attempts use 40 seconds independently of `SCHOLAR_HTTP_TIMEOUT`.
   This workflow serializes its arXiv calls and spaces them by at least
   three seconds within one worker. Multiple workers, machines, and direct
   scholarly-tool calls still require shared external rate coordination.
4. Retrieved metadata is normalized and deduplicated by DOI or matching
   title/year/first author when a DOI is missing. The selection agent receives
   candidate metadata and source reports, then selects/ranks candidate IDs.
   The selected papers are filtered by requested publication years; papers
   without a known year are excluded when a year constraint exists.
   Returned metadata always comes from
   providers, never LLM-generated paper records.
5. The completed response is appended to `benchmark_result.csv`. A write failure
   returns HTTP 500.

Normally the standard workflow runs two LLM agents per question (analysis and
query planning), plus a third to select papers if candidates were retrieved.
Model and output-validation retries can increase the number of requests.

The JSON response contains `analysis`, `plan`, `platform_results`, `papers`,
and `partial`. `papers` contains at most `limit` records with title, authors,
year, publication date, abstract, venue, DOI, citation count, and `sources`.
Unavailable optional metadata is null or an empty list. Each source supplies
its platform, record ID, landing-page URL, PDF URL when available, and external
identifiers. These are lookup/download hints for a later API, not a guarantee
of downloadable full text. No paper files are fetched or returned; any
subsequent downloader must validate URLs and access rights independently.

`platform_results` reports each selected platform's query, status, attempt
count, retrieved `paper_count` (before filtering/deduplication), and error.
One failed platform does not discard successful results: HTTP 200 has
`partial: true`. All selected platforms failing returns HTTP 502 with source
reports. An LLM failure returns HTTP 502; disabled/missing LLM configuration
returns HTTP 503; invalid input returns HTTP 422. Empty successful searches
return an empty `papers` list, not an upstream-failure error.

This is a bounded search of the retrieved candidates, not an exhaustive
literature review. Location relevance is assessed from available metadata,
not author affiliation; it is not an independently verified geographic filter.
LLM structured-output correction is limited to three retries per stage, with
at most four model requests per stage and a 60-second model request timeout.
For both research search APIs, a failed LLM provider request is retried once
after a 60-second wait. This is separate from structured-output retries and
provider SDK retries.
The endpoint is intentionally public and can incur LLM/provider charges;
apply gateway rate limits and deployment-level access controls as appropriate.

## Paper Finder search API

`POST /api/v1/research/papersfinder/search` is a separate, public
evidence-based search. It uses the same LLM and provider configuration as
the existing endpoint:

```json
{
  "question": "Find research on graph learning for molecular prediction since 2022",
  "limit": 10,
  "operation_mode": "diligent"
}
```

`question` and `limit` have the same validation as the existing API.
`operation_mode` is `infer` (default), `fast`, or `diligent`. All modes
formulate one query per source and use the same search limits, attempt timeout,
and retry policy as the standard endpoint. The four searches also run for
metadata requests. Successful results are merged before judgment.
Model runs share request and token limits; token accounting depends on usage
reported by the model provider and may only be available after a response.
Candidates are judged in batches of at most 20; completed batches remain
available if a later model call fails.

The response includes the request ID, mode, actual workflow, analysis,
specifications, search plan, per-operation platform reports, papers,
`paper_assessments`, status, warnings, and stop reason. Assessments contain
criterion decisions, title/abstract/provider-metadata evidence and retrieval
provenance; a required criterion must match before a paper is returned.
Metadata constraints are judged from retrieved evidence, rather than resolved
through OpenAlex metadata filters or citation graph expansion. Relationships
that cannot be verified from the evidence are not treated as matches.

A failed provider or interrupted model follow-up is reported as partial;
LLM failure or failure of all four providers returns 502, and missing LLM
configuration returns 503. Invalid requests return 422. arXiv coordination is per worker only;
production deployments need shared rate limiting and appropriate abuse controls.
`SCHOLAR_PAPER_FINDER_CONCURRENCY` limits concurrent searches per worker
(default 4); excess requests return 503 with a `Retry-After` header.

## Benchmark data API

`POST /api/v1/research/benchmark` runs Paper Finder followed by the standard
research workflow for each record in an inclusive range (excluding the header) in
`datasets/pasa/RealScholarQuery/questions.csv`, preserving dataset order.
This input must contain only `qid` and `question`; answer-bearing files are
rejected. The questions file is an offline projection of the dataset:

```json
{
  "start_row": 1,
  "end_row": 20,
  "limit": 10,
  "operation_mode": "fast"
}
```

`start_row` and `end_row` are positive, 1-based data-record positions, and
`end_row` must not precede `start_row`. For a CSV with one physical line per
record, rows 1-20 correspond to file lines 2-21; quoted multiline questions
still count as one record. Missing or blank questions are skipped. A range
extending past the dataset processes only available questions; if none exist,
the response has `total_runs: 0` and no output file is created or modified.
`limit` defaults to 10 and accepts 1-20, applied to each provider search.
For each question, Paper Finder formulates one query per source and calls each
of the four sources once, without provider retries. Both workflows use the same
retrieved candidates and source reports; the standard workflow does not run its
own query-formulation agent. A failed source is reported by both workflows; if
all sources fail or Paper Finder produces no provider queries, the benchmark
stops. LLM retry policies are unchanged.
The example produces 40 workflow results from up to 80 provider calls.
`operation_mode` applies only to Paper Finder, accepts `infer`,
`fast`, or `diligent`, and defaults to `fast` for this endpoint. The standalone
Paper Finder endpoint retains its own default of `infer`.

`POST /api/v1/research/benchmark/papers` accepts the same input but runs only
the `/research/papers/search` workflow, including its own query-formulation agent.
Each provider is called once, with one retry after 60 seconds on failure; it
does not run Paper Finder. `operation_mode` is accepted but has no effect.
It writes one `papers` row per question and reports that count in `total_runs`.
Its elapsed time includes retrieval, unlike the `papers` rows from the shared
benchmark above. Each completed question is saved before the next one starts.
LLM retry policies are unchanged.

On success, new results are added below existing rows in
`datasets/pasa/RealScholarQuery/benchmark_result.csv`. Missing or empty files
are initialized with a header, and existing headers are not repeated. The
UTF-8 CSV contains one row per question/workflow
with `qid`, `question`, `system`, `limit`, `elapsed_seconds`, and `response`
(the complete JSON response, including empty or partial results). The API returns
`start_row`, `end_row`, `number_of_questions` (actually processed), `limit`,
`total_runs`, and `output_file`. Repeating a range appends another set of runs.
The `papersfinder` elapsed time includes retrieval; `papers` elapsed time
starts after retrieval and therefore is not directly comparable as end-to-end
search latency. Rows are saved in `papers`, then `papersfinder` order.

The first failed search stops the run and propagates its HTTP error; no further
searches are called. The combined benchmark writes only after all searches
succeed; the papers-only benchmark saves each successful search immediately.
Missing/invalid datasets or file-write failures return 500; invalid row ranges
or limits return 422.

This public, synchronous endpoint can incur substantial LLM/provider charges.
Use gateway access controls and a suitable request timeout. The dataset directory
must be writable; mount it as a persistent volume in Docker to retain results
when containers are replaced. Writes are serialized only within one worker;
avoid overlapping writes from multiple workers or processes.

### Offline evaluation API

`POST /api/v1/research/benchmark/evaluate` (no body) reads saved
`benchmark_result.csv` and reference answers from `test.csv`, then atomically
replaces `evaluation.csv`. It makes no search, network, or LLM calls and does
not modify search results. Searches with no matching `qid` are skipped with a
warning. The fixed paths are not caller-controlled. Restrict
these file-writing endpoints to the local research environment or trusted users.

The CSV contains `row_type=paper` for manual labeling and `row_type=run` for
charting. Filter to run rows before aggregating: timing is repeated on paper
rows for context and must not be summed. Group charts by `system`, `mode`, and
`qid`; compare scores on the same completed question set and report missing,
failed, and partial runs separately. The current benchmark runner stops on
failures and does not persist failed attempts; this evaluator cannot reconstruct
unrecorded failures or calculate an unbiased failure rate from that file.

All unique returned papers are matched by version-normalized arXiv ID, then
unambiguous exact normalized title only when no arXiv ID exists. A conflicting
arXiv ID prevents title-based matching. Unmatched papers without arXiv IDs have
`reference_match=uncertain`: title differences may prevent a match. No fuzzy matching or automatic semantic
relevance labeling is used. DOI, arXiv ID, and normalized title are used to
deduplicate papers conservatively; manually inspect ambiguous bibliographic
cases. `reference_match=false` does not mean irrelevant.

Completed and partial runs receive reference recall, hit and reciprocal rank
over all unique returned papers. Partial runs retain their status and should
be reported separately because their results may be incomplete. Sample,
failed and other non-completed runs receive no metrics. Samples are detected
using explicit sample markers in the saved response and receive no paper rows.
For manual precision, fill `relevance` with `relevant`, `irrelevant`, or
`uncertain`, plus evidence and assessor on paper rows. Leave unreviewed labels
empty. Re-run evaluation to calculate precision bounds only after every
returned unique paper has a label: relevant/returned and
(relevant+uncertain)/returned. A completed or partial empty result has zero scores.
These columns replace the former `@10` columns; compare runs with the same
requested limit when interpreting scores.

Existing manual fields are preserved using a content-derived run ID and paper
key. If replacement would discard annotations or references have changed,
evaluation returns 422 without replacing the file; archive the existing
evaluation CSV before intentionally starting a new evaluation. Input SHA-256
hashes are stored for provenance, and changed inputs during scoring abort the
write. Avoid external edits while evaluation is running. Missing files and I/O
errors return 500; malformed records return 422. Nothing here proves that
previously collected results were free of leakage.

### Evaluation analysis API

After evaluation, call `POST /api/v1/research/benchmark/analyze` without a
body. It compares paper rows in `evaluation.csv` with the reference titles in
`test.csv`, joining questions by `qid`. It replaces
`match_percentage_histogram.svg`, `match_percentage_scatter.svg`,
`paper_title_matches.csv`, and `brief_analyze.md` in the same directory.
The response lists the filenames, run counts, and exclusions. Completed and
partial runs are included and distinguished; sample and other statuses are
excluded and reported. If input is invalid, a reference question is missing,
or no eligible runs exist, the API returns 422; missing files and write
errors return 500.

Titles are normalized for case, Unicode, punctuation and whitespace. The
`difflib.SequenceMatcher` character similarity ratio must be strictly greater
than 0.8; each reference title can match at most one paper per run. A
maximum-cardinality one-to-one matching is used, preferring higher similarity
when choosing candidates. The paper-level CSV records matched reference titles,
similarities, both ranks, and unmatched titles from both sets. Fuzzy matches are
estimates and may contain false matches or miss real ones.

For each run, the report calculates matched and unmatched percentages
separately for reference titles and returned papers, using each set's own
size as the denominator. The histogram shows all four distributions; the
scatter compares the two matched percentages. Empty sets have undefined
percentages, and runs with either set empty are omitted from the scatter and
reported in warnings. Both charts combine systems and modes; the report
summarizes each system, mode, and status separately. These fuzzy comparisons
may differ from the evaluator's identifier-based metrics and do not establish
relevance. This endpoint does not perform searches,
run evaluation, or call an LLM. File writes are
serialized with evaluation within one worker only; restrict access to trusted
users and avoid concurrent writes from multiple workers or external processes.

Do not pass `test.csv`, reference matches, or labels to search prompts or tools.
Freeze queries/configurations before evaluation; do not tune on this test set
and report it as an untouched holdout. Use separate questions for development.
Reference answers are incomplete, and current indexes can return papers newer
than the dataset cutoff. Report these limits rather than treating all unmatched
papers as irrelevant or claiming full-literature recall.

References: [PaSa code and dataset](https://github.com/bytedance/pasa),
[PaSa paper](https://arxiv.org/abs/2501.10120).

## VS Code

There are already configurations in place to run the backend through the VS Code debugger, so that you can use breakpoints, pause and explore variables, etc.

The setup is also already configured so you can run the tests through the VS Code Python tests tab.

## Full Stack with Docker Compose

To run the backend and built frontend in Docker Compose:

```console
$ docker compose run --rm backend bash scripts/prestart.sh
$ docker compose watch
```

The application is available at `http://localhost:8000`.

### Docker Compose Override

The `compose.override.yml` file contains local settings for published ports, source synchronization, automatic image rebuilds, and backend reloads. Docker Compose applies it automatically when you run `docker compose` without an explicit file list.

To open a shell in the backend container:

```console
$ docker compose exec backend bash
```

## Backend Tests

To test the backend from the `backend` directory, run:

```console
$ uv run bash scripts/test.sh
```

The tests run with Pytest. Modify existing tests or add new ones in `./backend/tests/`.

If you use GitHub Actions, the tests will run automatically.

### Test a Running Stack

If your stack is already up and you just want to run the tests, you can use:

```bash
docker compose exec backend bash scripts/tests-start.sh
```

The `/app/backend/scripts/tests-start.sh` script calls `pytest`. If you need to pass extra arguments to `pytest`, you can pass them to that command and they will be forwarded.

For example, to stop on first error:

```bash
docker compose exec backend bash scripts/tests-start.sh -x
```

### Test Coverage

When the tests run, they generate `htmlcov/index.html`. Open it in your browser to inspect the test coverage.

## Migrations

Make sure you create a revision of your models and upgrade the database with that revision every time you change them. From the `backend` directory, use `uv` to run Alembic against the PostgreSQL container:

* Alembic is already configured to import your SQLModel models from `./backend/app/models.py`.

* After changing a model (for example, adding a column), create a revision:

```console
$ uv run alembic revision --autogenerate -m "Add column last_name to User model"
```

* Commit to the git repository the files generated in the alembic directory.

* After creating the revision, run the migration in the database (this is what will actually change the database):

```console
$ uv run alembic upgrade head
```

If you don't want to use migrations at all, uncomment the lines in the file at `./backend/app/core/db.py` that end in:

```python
SQLModel.metadata.create_all(engine)
```

and comment the line in the file `scripts/prestart.sh` that contains:

```console
$ alembic upgrade head
```

If you don't want to start with the default models and want to remove them / modify them, from the beginning, without having any previous revision, you can remove the revision files (`.py` Python files) under `./backend/app/alembic/versions/`. And then create a first migration as described above.

## Email Templates

The email templates are written with [React Email](https://react.email) in `./packages/react-email/`. The `emails` directory holds one component per email and the `ui` directory holds the shared components (layout, heading, button, link, callout).

The rendered HTML in `./backend/app/email-templates/` is generated from those components. It is what the application sends and should not be edited by hand.

To preview the emails while editing them, start the dev server from the root of the project:

```console
$ bun run email:dev
```

Values coming from the backend are declared as Jinja placeholders in the component props, for example `username = "{{ username }}"`. The context for each email is built in `generate_*_email()` in `./backend/app/utils.py`, so a new placeholder needs to be added there too.

Once you are done, regenerate the templates used by the application:

```console
$ bun run email:export
```
