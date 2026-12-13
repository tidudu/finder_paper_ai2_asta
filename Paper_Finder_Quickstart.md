# Paper Finder Quickstart

Run Python and backend commands from the `backend` directory. Use the
interactive API documentation to submit the JSON requests below.

## 1. Configure the environment

Create a root `.env` file using `.env.example` as the template. Keep any
existing configuration rather than overwriting it.

Set `LLM_ENABLED=true` and configure at least one of the following providers:

| Provider | API key setting | Model setting | Default model |
| --- | --- | --- | --- |
| Anthropic Claude | `CLAUDE_API_KEY` | `CLAUDE_MODEL` | `claude-sonnet-4-5` |
| OpenAI | `OPENAI_API_KEY` | `OPENAI_MODEL` | `gpt-4o-mini` |
| Google Gemini | `GEMINI_API_KEY` | `GEMINI_MODEL` | `gemini-2.5-flash` |

Use a model available to your provider account; set `LLM_TEMPERATURE` if needed
(default `0.2`). If several keys are configured, the application selects
Claude first, then OpenAI, then Gemini. It does not automatically fall back to
another provider after a failed request. To select a different provider, remove
or unset higher-priority keys. Optional `LLM_BASE_URL` is passed to the selected
provider; leave it unset unless that provider requires a compatible custom
endpoint. Keep keys private; do not commit `.env`.

### OpenRouter and other OpenAI-compatible providers

The simulation uses `nvidia/nemotron-3.5-lightning:free` via OpenRouter.
OpenRouter uses the existing OpenAI-compatible configuration; no extra header
or code change is needed. Set these values in `.env`:

```dotenv
LLM_ENABLED=true
OPENAI_API_KEY=your-openrouter-api-key
OPENAI_MODEL=nvidia/nemotron-3.5-lightning:free
LLM_BASE_URL=https://openrouter.ai/api/v1
```

`OPENAI_API_KEY` holds the OpenRouter key, not an OpenAI key. Enter only the
key, without the `Bearer` prefix: the OpenAI SDK automatically sends
`Authorization: Bearer <key>`. Leave `CLAUDE_API_KEY` unset to select this
configuration; it has priority over `OPENAI_API_KEY`. `GEMINI_API_KEY` has
lower priority. The shared `LLM_BASE_URL` is also passed to Claude and Gemini,
so remove or change it when switching to another provider.

To run with a different model, change `OPENAI_MODEL` to an available ID from the
[model catalog](https://openrouter.ai/models). The research agents need a
model and provider that support the required tool calling and structured
outputs; OpenAI-compatible authentication alone does not guarantee those
capabilities. Other providers may use the same settings if they support
OpenAI-compatible Chat Completions and Bearer authentication; use their own
base URL, API key, and model ID. Results are saved in `benchmark_result.csv`,
which does not record the model ID; record the model and settings separately.

The `SCHOLAR_*` and provider-specific variables configure the public scholarly
metadata APIs used for search.
OpenAlex and Semantic Scholar API keys are optional; add your keys if you have
them, especially if you need higher provider rate limits. `SCHOLAR_CONTACT_EMAIL`
is optional but recommended for polite API access. `SCHOLAR_HTTP_TIMEOUT`
configures other scholarly tool calls; both search APIs use 40 seconds per
provider attempt. Paper Finder concurrency defaults to four searches.
arXiv and Crossref do not use API keys in this configuration.

The example file also includes `PROJECT_NAME`, `FIRST_SUPERUSER`,
`FIRST_SUPERUSER_PASSWORD`, secret-key, email, and database settings. The
application requires `PROJECT_NAME`, `FIRST_SUPERUSER`, and
`FIRST_SUPERUSER_PASSWORD` even when the database is disabled. Replace the
example superuser password with a private value. The research endpoints do
not require a database, so leave `ENABLE_DATABASE=false` for this guide.
OpenAlex and Semantic Scholar API keys and the contact email are optional.

## 2. Install dependencies

Open a terminal in the `backend` directory, then run:

```console
uv sync
```

Install [uv](https://docs.astral.sh/uv/) first if the `uv` command is not
available.

## 3. Start the Python API server

```console
uv run python -m fastapi dev
```

Keep the server running and open <http://localhost:8000/docs>. Expand the
desired endpoint, select **Try it out**, enter its JSON request body when
required, and select **Execute**. Starting the API does not require running
the test suite.

## 4. Call the research APIs

Both endpoints accept JSON and are public; no login is needed. The only
required request field is `question` (1–500 characters after trimming).
`limit` is optional and defaults to `5`; when supplied it must be from `1` to
`20`.

### Standard paper search

`POST http://localhost:8000/api/v1/research/papers/search`

```json
{
  "question": "Find research on AI for crop disease detection in Vietnam from 2022 to 2025",
  "limit": 10
}
```

The standard workflow analyzes the question, creates one provider-specific
query for each of OpenAlex, Semantic Scholar, arXiv, and Crossref, and combines
their metadata before selecting papers. It normally uses two LLM agent calls,
plus a third when candidates are available; retries can increase this count.
Each successful response is appended to `benchmark_result.csv`. Its `qid` is
looked up using the question text in `questions.csv` after trimming surrounding
whitespace, or left blank if there is no match. If identical questions have
different IDs, an optional request `qid` can select a matching row; otherwise
the first matching row is used.

### Paper Finder search

`POST http://localhost:8000/api/v1/research/papersfinder/search`

`operation_mode` is optional; it accepts `infer` (default), `fast`, or
`diligent`.

| Mode | Current behavior |
| --- | --- |
| `infer` | Default. Broad requests are labeled `fast`; one retrieval iteration runs. |
| `fast` | Broad requests are labeled `fast`; one retrieval iteration runs. |
| `diligent` | Broad requests are labeled `diligent`, but still run only one retrieval iteration. It has larger LLM usage limits. |

All three modes currently formulate one search per provider, retrieve up to
`limit` records per provider, deduplicate them, and assess candidates in
batches. PydanticAI usage ceilings for `diligent` are 24 requests and 240,000
input / 40,000 output tokens; for `infer` and `fast` they are 12 requests and
120,000 input / 20,000 output tokens. Each agent run also has a request limit
relative to usage already consumed, so these are ceilings rather than
guaranteed allocations; the wrapper's retry is a separate underlying call.
The mode does not currently enable a second retrieval iteration,
citation expansion, or a larger candidate pool. It is not an adaptive mode
selector; the returned workflow label can also reflect the request's intent
or metadata rather than its mode. Inspect `workflow`, `status`, `warnings`,
`stop_reason`, and `platform_results` in the response.

```json
{
  "question": "Find research on graph learning for molecular prediction since 2022",
  "limit": 10,
  "operation_mode": "diligent"
}
```

Try changing `question` to these examples. Each is a complete example of the
required field:

| What you want to find | Example `question` |
| --- | --- |
| A specific paper | `Find the paper titled Attention Is All You Need` |
| Papers by an author | `Find papers by Geoffrey Hinton about neural networks` |
| Papers at a venue in a year | `Find papers published in Nature in 2024` |
| A paper by DOI | `Find the paper with DOI 10.1038/s41586-020-2649-2` |
| Papers citing a paper | `Find papers that cite the paper with DOI 10.1038/s41586-020-2649-2` |
| Broad topic search | `Find papers about reliable machine learning for healthcare` |

Use the Paper Finder endpoint for operation modes, evidence-based assessments,
and metadata-based evidence assessment. The standard
endpoint is a general paper search and does not accept `operation_mode`.

Requests may use an LLM and scholarly providers and can incur usage charges.
Invalid input usually returns HTTP 422; missing LLM configuration returns 503;
provider or LLM failures may return 502.

Both APIs search all four providers in parallel, with up to `limit` papers per
provider and a 40-second timeout per attempt. On HTTP errors, request errors,
timeouts, or invalid metadata, standard paper search retries a failed provider
once after 60 seconds. Paper Finder allows up to three attempts with a
five-second delay. arXiv calls are additionally spaced within a worker.
Successful sources are retained if another source fails; all four failing
returns 502. These retry settings do not necessarily apply to other scholarly tools.

For research LLM calls, a recognized agent, provider, HTTP, or timeout error
triggers one additional model request after a 60-second delay; if that request
also fails, the error is propagated. This is separate from PydanticAI's
output-validation retries: Paper Finder agents configure one retry, while the
standard search agents configure three. LLM requests have a 60-second model
timeout, but the full search has no fixed overall deadline. Retries can
increase latency and cost and do not guarantee success. Check `partial` and
provider reports rather than treating an HTTP success as a complete search.

These scholarly integrations search provider metadata. They do not download complete paper
documents or guarantee that a PDF is available.

## 5. Prepare the benchmark files

Start the server as described in Section 3 and open its interactive API docs.
For evaluation alone, `LLM_ENABLED` can be `false`; the application's other
required environment settings still apply.

Dataset source: [PaSa](https://github.com/bytedance/pasa), specifically
RealScholarQuery. This is a local-file workflow, not a database import or file
upload API. The fixed directory is:

```text
backend\datasets\pasa\RealScholarQuery
  test.jsonl              Original downloaded dataset
  test.csv                Questions and reference answers; evaluation only
  questions.csv           qid and question only; search input
  benchmark_result.csv    Saved system responses; evaluation input
  evaluation.csv          Generated metrics and manual judgments
```

Conversion has already been completed. Use the supplied
`backend\datasets\pasa\RealScholarQuery\test.csv` and
`backend\datasets\pasa\RealScholarQuery\questions.csv`; no conversion command
is needed. Reference arrays and objects are stored as JSON strings in CSV cells.

This offline preparation reads the downloaded reference data, but exports only
`qid` and `question` to search input. The benchmark runner rejects extra
columns in `questions.csv`. Never put reference titles, answers, or evaluation
labels into search prompts. Freeze the selected questions and system settings
before evaluation; do not use test scores to tune the system and then describe
the same questions as an untouched holdout.

## 6. Collect or import benchmark results

Choose **one** option. Archive earlier benchmark and evaluation files before
starting a new experiment. Do not edit files or run these endpoints concurrently.

### Option A: Collect results from the two local APIs

Enable the LLM configuration from Section 1. The following request produces 40
workflow results for the first 20 questions in `questions.csv`. For each
question, Paper Finder queries each of the four sources once without provider
retries, then both workflows use the same retrieved candidates. The `papers`
workflow does not formulate its own queries in this benchmark. Paper Finder
elapsed time includes retrieval; `papers` elapsed time does not, so they are
not directly comparable as end-to-end latencies. LLM retry policies are unchanged.
The selection is dataset order, not random sampling.
To use a different selection, prepare and record the selected questions-only
input before running; use between 20 and 50 questions for the planned report.

In `/docs`, execute `POST /api/v1/research/benchmark` with:

```json
{
  "start_row": 1,
  "end_row": 20,
  "limit": 10,
  "operation_mode": "fast"
}
```

This can take a long time and incur provider charges. Success appends to
`benchmark_result.csv` (creating it if needed); the endpoint does not collect Asta or Google Scholar.
Rows are 1-based question records excluding the header, with both ends included.
Only available, nonblank questions in the range are processed; an empty range
returns `total_runs: 0` without changing the file. Repeated ranges append new runs.
It stops at the first failed search and preserves the previous file, so keep
an external record of failed attempts. The optional `operation_mode` applies
only to Paper Finder and accepts `infer`, `fast`, or `diligent`; it defaults to
`fast` for benchmark requests.

### Papers-only benchmark

`POST /api/v1/research/benchmark/papers` accepts the same JSON request and
processes the selected inclusive, 1-based range from `questions.csv` in file
order. It calls the standard paper-search workflow once per question, not Paper
Finder; `operation_mode` has no effect. Each provider is called once, with one
retry after 60 seconds on failure. Each successful response is immediately
appended as a `papers` row to `benchmark_result.csv`, creating the file and
header if needed. If a later question fails, earlier saved rows remain.
The response reports the selected range, processed question count, limit,
`total_runs`, and output filename. The CSV columns are
`qid,question,system,limit,elapsed_seconds,response`.

### Option B: Import an already collected results file

If results have already been collected, use
`backend\datasets\pasa\RealScholarQuery\benchmark_result.csv` directly and
skip Option A. Check that they are real runs: sample rows receive no scores.
To import another experiment, archive the existing files, then place its CSV
at that same path using your file manager. No conversion or upload call is
needed for a file already in the required format.

Required columns are `qid,question,system,limit,elapsed_seconds,response`.
`response` must be a JSON object in a correctly quoted CSV cell with a `papers`
array, not a Python dictionary string. Each paper uses the metadata schema
shown in `/docs`, including its title and any real identifiers. Do not invent
missing authors, abstracts, identifiers, or timing values. The recorded limit
must be positive. For manual Asta/Scholar records use distinct `system`
names; normalize records to this format before importing. Additional
`submitted_query`, `search_date`, and `filters` columns are read when present.
The evaluator does not import provider exports or website HTML automatically.
Each imported paper must have a nonempty `sources` array. Its `platform` must
be one of `openalex`, `semantic_scholar`, `arxiv`, or `crossref`, and
`record_id` must be a real identifier from that provider. Asta and Scholar
are system names, not valid source platforms: resolve each record against a
real provider and retain the original result separately for auditing. This
normalization takes manual work and is not implemented by the evaluator.
Record actual elapsed time: the evaluator requires a finite nonnegative value
and cannot represent an unknown time. Do not substitute zero for missing time.
Keep an independent failure log: even though an imported response can mark
a run as failed, failures without a valid measured duration cannot be imported.

## 7. Evaluate the saved results

This request has no body, does not call either search API, and does not use an
LLM or a network provider. It reads local `benchmark_result.csv` and `test.csv`
and replaces local `evaluation.csv`. Searches without a matching dataset `qid`
are skipped with a warning.

In `/docs`, execute `POST /api/v1/research/benchmark/evaluate` with no request
body. Read the output at
`backend\datasets\pasa\RealScholarQuery\evaluation.csv`.

The response lists run and paper-row counts and warnings. Explicit sample
responses receive `run_status=sample` and no scores; they are not experiments.
Partial runs receive scores based on the returned papers but retain their
`partial` status. Failed and other non-completed runs receive no scores. An invalid CSV,
question mismatch, or unsafe replacement returns 422; missing files or I/O
errors return 500. The API does not require `LLM_ENABLED=true`.

The output contains two row types:

- `paper`: all deduplicated results, reference matching, and manual labels.
- `run`: one row per saved run, with reference recall, hit, reciprocal rank,
  returned count, timing, and precision bounds once labeling is complete.

Reference matching uses arXiv IDs without version suffixes, or an unambiguous
exact normalized title when no arXiv ID exists. A reference match is not a
manual relevance judgment, and an unmatched result is not automatically
irrelevant. Unmatched papers without arXiv IDs are marked uncertain for
reference matching. Check bibliographic ambiguities manually.

## 8. Label papers, recompute scores, and prepare charts

Open `evaluation.csv` in a CSV-aware spreadsheet editor. On `paper` rows, fill:

- `relevance`: exactly `relevant`, `irrelevant`, or `uncertain`.
- `evidence_url`, `evidence_note`, and `assessor`: evidence and who reviewed it.
- Other manual fields only when measured: `manual_effort_seconds`,
  `api_llm_cost`, and `notes`. Do not replace missing measurements with zero.

Leave unreviewed labels empty; that is different from `uncertain`. Preserve
`run_id`, `paper_key`, hashes, identifiers, and row types. Keep arXiv IDs as text
when opening/saving spreadsheets, and save as UTF-8 CSV.

Call the evaluation endpoint again after saving. It preserves manual fields
for unchanged runs and calculates precision only after all returned papers in
that run have labels. Precision lower bound is relevant/returned; upper bound is
(relevant+uncertain)/returned, where returned is the number of unique papers.
A completed or partial empty result has zero scores. The previous `@10` columns are
replaced by columns computed across all returned papers. Existing
annotations that would be lost, or references changed since annotation, cause
rejection instead of silent replacement. Archive the old evaluation file
before intentionally evaluating a new experiment.

For charts, filter `row_type=run` and report partial runs separately from
completed runs because results may be incomplete. Compare systems on
the same question IDs and requested limits. Plot mean reference recall, mean
reciprocal rank, precision
bounds after labeling, and median elapsed time. Report sample sizes and excluded
runs. Do not sum timing across paper rows: it is repeated for context. Leave
precision blank until labeling is complete. Input hashes support provenance,
but do not prove that earlier collection was free of leakage.

To generate charts and a short English report, call
`POST /api/v1/research/benchmark/analyze` with no body after evaluation. It
joins `evaluation.csv` to `test.csv` by `qid` and writes
`match_percentage_histogram.svg`, `match_percentage_scatter.svg`,
`paper_title_matches.csv`, and `brief_analyze.md` beside `evaluation.csv`.
It normalizes titles and matches them one-to-one using a SequenceMatcher
character similarity strictly above 80%; inspect the paper-level CSV because
approximate matches can be wrong. The report gives matched and unmatched
percentages for each run, separately for the reference and returned sets.
Each percentage uses its own set size as the denominator. The histogram
shows all four percentage distributions; the scatter compares matched
percentages for the two sets. Percentages for empty sets are undefined, and
runs with either set empty are excluded from the scatter. The match CSV
includes unmatched titles from both sets. Completed and partial runs are included and distinguished.
Other statuses are excluded and reported. The charts combine systems and
modes, while the report separates their summaries. These scores can differ from
the evaluator's ID-based reference matches. No search or LLM call is made.

## 9. Remaining work for the trial task

Sample runs are not measured results. An existing `evaluation.csv` is not by
itself evidence of an experiment. Do not use either as a reported score.

1. **Verify the live service.** Run representative topic, exact-title,
   author/venue, and citation requests. Save the original responses, settings,
   date, provider failures and warnings, and check paper links and evidence.
   The code exists, but live end-to-end operation and result quality are not
   established merely by starting the server.
2. **Observe Asta and Scholar directly.** Record their current interfaces,
   available modes and filters, actual query text, ranked outputs, dates,
   timings, and screenshots or notes. Published descriptions and a source
   snapshot are not observations of the current live interface. Respect
   each service's access and usage rules.
3. **Freeze the comparison protocol.** Choose and record 20--50 question IDs
   and a selection method, system versions/settings, search date, per-system
   query formulation policy, result depth, timing start/end, and retry/failure
   rules. The first 20 in file order are convenient, not a random sample.
   Record study limitations, including dataset domain and reference-date
   mismatch. Do not use reference answers to formulate or tune test queries.
4. **Collect all systems.** The collector runs only the two local endpoints,
   in `infer` mode for Paper Finder, and aborts on the first failure without
   preserving its attempts. It cannot run `diligent` or collect Asta/Scholar.
   Capture those runs separately, keeping raw responses and a complete attempt
   log, then combine normalized records in the required CSV format. Record
   `submitted_query`, `search_date`, and `filters` explicitly; otherwise a
   missing submitted query defaults to the benchmark question. Save system
   configuration, model, temperature, code version and dataset hashes
   separately; the local collector does not record all of them.
5. **Judge and compare.** Pool records by question and paper, review the
   underlying paper where accessible, and apply a written relevance rubric
   consistently. Evaluation rows are per run, so copy a shared judgment to
   every matching paper row; the evaluator does not pool labels automatically.
   Blind system identity where feasible, document adjudication and uncertainty,
   and record assessor and evidence. Verify questionable matches and duplicate
   versions manually; automatic identifier/title matching is not exhaustive.
   Report paired per-query scores and sample sizes, partial/failure rates,
   timing, and cost when measured. Scoring only jointly completed questions
   can bias comparisons; also disclose all attempted runs and exclusions.
6. **Complete the proposed innovation.** The proposed context-aware
   multi-agent design is described below; it is not implemented. Check prior
   work, implement it, and compare it with a suitable baseline on the same
   questions. A credible ablation must change the feature under test while
   holding other settings fixed; the current benchmark collector has no general
   innovation-ablation switch.
7. **Finish the submission.** Fill the report's empty abstract, innovation,
   experimental results, and conclusion only when supported. Add observed
   strengths and weaknesses, error analysis, limitations, and the actual AI
   tools and human verification used. Compile the final PDF and verify that
   the report body is at most six pages, excluding references. Prepare and
   record the required five-minute presentation and system demo.

## 10. Proposed innovation: context-aware source agents

This is the researcher's idea for future work, not a description of the
current API:

### Proposed workflow

```mermaid
flowchart TD
    Q["Raw research question"] --> O["Orchestrator: analyze request"]
    C["Background context"] --> O
    O --> M["Enrich metadata from context"]
    O --> R["Rewrite question"]

    Q --> P["Dispatch raw question, rewrite, and metadata"]
    M --> P
    R --> P

    subgraph Sources["Four independent source agents"]
        direction LR
        OA["OpenAlex agent<br/>ReAct: keyword and semantic search*<br/>Inspect, refine, merge, and rerank"]
        SS["Semantic Scholar agent<br/>ReAct: keyword and semantic search*<br/>Inspect, refine, merge, and rerank"]
        AX["arXiv agent<br/>ReAct: keyword and semantic search*<br/>Inspect, refine, merge, and rerank"]
        CR["Crossref agent<br/>ReAct: keyword and semantic search*<br/>Inspect, refine, merge, and rerank"]
    end

    P --> OA
    P --> SS
    P --> AX
    P --> CR

    OA --> G["Merge results from all sources, deduplicate papers"]
    SS --> G
    AX --> G
    CR --> G
    G --> S["Final reranking<br/>Boost papers found by more sources"]
    S --> OUT["Return ranked papers, metadata, and source provenance"]
```

Each agent would receive the raw question, rewritten question, and enriched
metadata, then run its own search-and-refinement loop. The duplicate-frequency
boost is a proposed ranking signal, not proof of relevance. Semantic-search
support must be verified for each provider before implementation.

1. An orchestrator analyzes the raw question, enriches metadata using
   background context, rewrites the question, and dispatches all three to
   one agent per source: OpenAlex, Semantic Scholar, arXiv, and Crossref.
2. Available metadata may include query history, geographic location,
   expertise, discipline, level, title, paper type, and other relevant context.
   The exact meaning, source, and privacy handling of these fields are not yet
   specified.
3. Each source agent uses a ReAct-style reasoning/action loop, query history,
   and domain knowledge to perform keyword and semantic searches, then merges
   and reranks its own candidates. Semantic search availability and how to
   implement it for each provider still need verification.
4. The orchestrator merges all source results, deduplicates papers, and
   reranks the final set. A paper found more often receives a larger
   duplicate-frequency boost. Return papers with relevant metadata and source
   provenance. Frequency is a ranking signal, not proof of relevance.

Define how occurrences are counted, the score formula, and how the boost
interacts with relevance before implementation. Evaluate against the current
system and separately ablate context and the frequency boost; compare relevance,
reference recall, rank, latency, cost, failures, and cases where the boost
displaces relevant single-source papers. Check the proposed combination
against Find Papers, PaSa, and other prior work before claiming novelty.

## References

- [PaSa repository and dataset links](https://github.com/bytedance/pasa).
- [PaSa paper and RealScholarQuery methodology](https://arxiv.org/abs/2501.10120).
- [Backend benchmark and evaluation API details](../README.md#benchmark-data-api).
