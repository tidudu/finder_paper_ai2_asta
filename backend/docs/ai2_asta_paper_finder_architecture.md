# Ai2 Asta Paper Finder: How It Works and an Implementation Blueprint

## Scope and evidence labels

This note explains **Paper Finder**, the paper-discovery system first released
as a standalone Ai2 tool and later presented as Asta's **Find papers**
capability. It describes the single-query workflow in Ai2's public technical
write-up, with the frozen public code snapshot used as a second source where
its implementation is visible.

The source types below are kept distinct:

- **Published description** means Ai2's Paper Finder blog or Asta announcement
  states the behavior.
- **Snapshot code** means the public `asta-paper-finder` repository contains
  corresponding code. Ai2 says this is a frozen, non-maintained snapshot and
  that it differs from the live service.
- **Implementation blueprint** means a suggested way to build a comparable
  system. It is not a claim about Ai2's current private services.
- **Study finding** means a result from the supplied paper. It is evidence
  about the evaluated Asta literature-synthesis/citation behavior, not a
  description of Paper Finder's internal search implementation.

### Important product distinction

Paper Finder / Asta **Find papers** searches for and presents a set of papers.
Ai2 **ScholarQA** and Asta **Summarize literature** retrieve evidence and
generate a synthesized answer or report. The supplied study,
[Unraveling the Ai2 Asta Scholarly Research Assistant Citation System](<./Unraveling the Ai2 Asta Scholarly Research Assistant Citation.pdf>),
evaluates citations in **Summarize Literature** reports. Its observations
about report citations must not be used as evidence that Paper Finder uses the
same report-generation or citation-selection pipeline.

## High-level view

Ai2 describes Paper Finder as a **semi-rigid workflow**: code defines a
limited set of workflows, while LLM decisions analyze the query, reformulate
searches, judge relevance, and help explain results. It aims to mimic an
iterative research process rather than answering with only a short list of
popular papers.

```mermaid
flowchart LR
    U[Research question] --> A[Query analyzer]
    A --> Q[Structured intent and criteria]
    Q --> P[Workflow planner / router]

    P -->|Known paper| SP[Specific-paper workflow]
    P -->|Research topic| SS[Semantic search workflow]
    P -->|Author or metadata request| M[Author / metadata workflow]

    SP --> C[Candidate papers]
    SS --> C
    M --> C

    C --> J[LLM relevance judgment]
    J --> E{More search needed?}
    E -->|Yes: reformulate and/or follow citations| SS
    E -->|No| R[Combine relevance and requested metadata priorities]
    R --> O[Ranked papers with relevance explanations]
```

**Diagram basis:** Ai2's blog describes the query analyzer, planner, intent
sub-flows, relevance judgments, iterative follow-up, and final ranking. The
exact implementation is more branched than this simplified diagram; not every
request necessarily follows every branch.

## Workflow details

### 1. Analyze the research request

The query analyzer breaks a natural-language request into an actionable
representation. Ai2 says this includes identifying whether the user wants a
known paper or a set of papers, semantic requirements, metadata constraints
(such as author, venue, or year), and ranking preferences such as "recent,"
"central," or "classic."

The public snapshot reflects this separation in its query-analyzer and
data-model modules. Its analyzer represents query types including broad
description search, specific title/name search, author search, and
metadata-only search. This is evidence for the frozen snapshot, not a promise
that the live service uses identical data structures.

### 2. Route to an intent-specific workflow

Ai2 describes routing to pre-defined sub-flows, selected according to the
analyzed intent and available search services:

| Intent | Publicly described/snapshot behavior |
| --- | --- |
| Find a named or titled paper | The blog describes title lookup, locating citations near matching text, and LLM title suggestion followed by existence verification. The snapshot has separate specific-paper-by-name and by-title agents. |
| Search by semantic description | Reformulate the semantic criteria, retrieve snippets and keyword results, judge candidate papers, then optionally search again. |
| Search by author | Route author-name requests to an author-oriented search path. |
| Search by metadata | Handle queries centered on fields such as year or venue through a metadata-oriented path. |

These are functional categories, not a claim that the live service exposes
these exact internal agent names or API contracts.

### 3. Retrieve candidate papers

For semantic search, Ai2's published description says the system:

1. Uses an LLM to create several reformulations of the semantic criteria.
2. Sends the reformulations to **three dense indexes** with different
   properties; the indexes return paper snippets of varying lengths.
3. Issues a keyword-based query to the Semantic Scholar API.
4. Looks for citations in retrieved snippets and adds papers that are cited
   repeatedly to the candidate pool.
5. Groups retrieved snippets by the paper they came from.

The blog does **not** identify all production index details, embedding models,
query formulations, API parameters, or infrastructure. Do not infer these
from ScholarQA's separate full-text search description.

For a request that names a particular paper, Ai2 describes three strategies
run in parallel: Semantic Scholar title search; locating citations around
sentences containing the query terms; and asking an LLM for a candidate title,
then verifying that title against the Semantic Scholar title API.

### 4. Judge candidate relevance

The relevance component receives a candidate's title, abstract, retrieved
snippets, section headings where available, and snippets that cite the
candidate. Ai2 reports that it decomposes the semantic requirements into
separate sub-criteria, judges those individually, then combines them into a
final relevance judgment. This makes multi-part requirements more explicit
than a single overall similarity score.

The blog does not publish the complete scoring prompt, model settings, or
calibration procedure. A relevance judgment should therefore be treated as a
screening signal, not as proof that the paper satisfies every criterion.

### 5. Prioritize sources and search iteratively

Different search sources can be more or less useful for different questions.
Ai2 describes treating each source/query-formulation combination as an arm in
a **batched multi-armed-bandit** process. The system uses observed
relevance to prioritize which source pools to sample for relevance judgment,
with the stated goal of reducing the number of expensive judgments and
response time.

In the more extensive search, relevant papers seed new LLM query
reformulations and forward/backward citation tracking. Newly found papers are
then judged, and the process continues until enough relevant papers have
been found or a candidate/search limit is reached.

The blog also describes a fast mode that searches a smaller initial set and
skips additional reformulations and the iterative follow-up. At the time of
that post, it was the default mode, with an option to request more extensive
search. These are descriptions of the 2025 system and may not describe the
current Asta interface or configuration.

### 6. Rank and explain the final set

Ai2 says results are re-ranked by combining semantic relevance with
metadata priorities, including recency and citation prominence. Query
language such as "recent," "early," "central," or "classic" can change the
weight placed on those metadata criteria. The system returns papers with
short explanations of why they match the research request.

The public snapshot's top-level agent also adds fields needed by its output
and sorts the result set according to the analyzed preferences. Exact live
ranking weights and formulas are not fully specified in the blog.

## Low-level flow: retrieval, evidence, and feedback

This diagram expands the semantic-search path described publicly. The path
marked **candidate source** is not restricted to the dense index: it also
includes keyword search, citation-derived candidates, and LLM suggestions
visible in the frozen code snapshot.

```mermaid
flowchart TD
    IN[User question] --> ANA[Analyze intent, criteria, metadata and modifiers]
    ANA --> ROUTE{Route by query intent}

    ROUTE -->|Specific paper| SPEC[Parallel title lookup, citation-context search, and LLM title suggestion plus verification]
    ROUTE -->|Broad semantic| REFORM[Generate semantic query reformulations]
    ROUTE -->|Author or metadata| OTHER[Author or metadata workflow]

    REFORM --> DENSE[Search three dense indexes]
    REFORM --> KEY[Semantic Scholar keyword search]
    ROUTE -->|Broad semantic| SUGGEST[LLM-suggested papers]
    DENSE --> SNIP[Paper snippets]
    KEY --> PAPERS[Paper records]
    SUGGEST --> PAPERS
    SNIP --> CIT[Extract cited-paper candidates from snippets]
    CIT --> PAPERS

    SPEC --> MERGE[Merge and de-duplicate candidate paper IDs]
    OTHER --> MERGE
    PAPERS --> MERGE

    MERGE --> BANDIT[Prioritize source pools for batched sampling]
    BANDIT --> PACK[Assemble title, abstract, snippets, section labels and citation context]
    PACK --> JUDGE[LLM: judge each semantic sub-criterion]
    JUDGE --> KEEP[Retain and score relevant candidates]
    KEEP --> ENOUGH{Enough papers or search limit reached?}
    ENOUGH -->|No| EXPAND[Reformulate using query and relevant papers; follow references and citations]
    EXPAND --> DENSE
    EXPAND --> CIT
    ENOUGH -->|Yes| RANK[Rank relevance with requested recency / citation / metadata preferences]
    RANK --> EXPLAIN[Prepare paper list and relevance explanations]
    EXPLAIN --> OUT[Return results]
```

**Interpretation:** The bandit and iterative stopping loop are described in
Ai2's blog; the named source families (dense, keyword, citation, suggestions)
also appear in the public snapshot's broad-search code. The exact deployed
source configuration may differ.

## How to implement a comparable system

The following is an **implementation blueprint**, not a reverse-engineered
description of Ai2's private production stack. It follows the published
functional decomposition and uses ordinary replaceable service boundaries.

### Suggested component boundaries

| Component | Responsibility | Useful invariant |
| --- | --- | --- |
| Search API | Accept a question, search mode, optional constraints, and request identifier. | Validate input and return an explicit status/progress/result contract. |
| Query analyzer | Produce a typed object with intent, criteria, author/venue/year filters, ranking modifiers, and any uncertainty. | Keep the original question alongside extracted fields so downstream stages can audit interpretations. |
| Planner | Select a bounded workflow based on intent and enabled sources. | A planner decision should be inspectable; do not let an unconstrained LLM invent arbitrary tools. |
| Source adapters | Wrap dense retrieval, keyword search, title/author lookup, and citation traversal behind a common interface. | Each adapter returns stable paper IDs, source name, source rank/score, and evidence provenance. |
| Candidate store | Merge records and snippets from all sources and remove duplicate papers by canonical ID, with conservative ID resolution. | Preserve all source paths and evidence instead of overwriting one source's result with another. |
| Relevance judge | Score each required sub-criterion using the paper metadata and retrieved evidence. | Return criterion-level decisions and supporting evidence; do not silently turn missing evidence into a positive judgment. |
| Search controller | Select candidates from source pools, launch follow-up searches, and enforce time/candidate budgets. | Define stop conditions, maximum rounds, and retry behavior explicitly. |
| Ranker | Combine relevance with only the metadata preferences requested or configured. | Keep relevance and metadata components separately observable; avoid implying citation count equals quality. |
| Result formatter | Return papers with match explanations and source links. | Explanations must be traceable to stored evidence, with uncertainty retained. |
| Evaluation/telemetry | Record queries, source yields, judgments, latency, cost, and user feedback under an appropriate privacy policy. | Version prompts, models, indexes, and ranking configuration to make evaluations interpretable. |

### Suggested request and evidence records

These are design suggestions, not Ai2's published schemas:

```text
SearchRequest
  request_id
  original_query
  mode
  user_constraints

AnalyzedQuery
  intent
  semantic_criteria[]
  authors[]
  venues[]
  year_range
  ranking_preferences[]
  unresolved_questions[]

CandidateEvidence
  paper_id
  source_id
  source_rank
  source_score
  snippet_text
  section_title
  evidence_url
  retrieval_round

RelevanceAssessment
  paper_id
  criterion_results[]
  overall_relevance
  supporting_evidence_ids[]
  model_and_prompt_version
```

### Build sequence

1. **Start with one query analyzer and typed schema.** Test extraction of
   known-paper, broad semantic, author, year, and venue requests. Preserve the
   raw query and validation errors.
2. **Implement adapters independently.** Add a keyword/index search adapter
   and paper metadata/citation adapter first. Add dense indexes only when the
   chosen corpus and embedding/index access are established. The three
   production dense indexes mentioned by Ai2 are not publicly specified in
   enough detail to reproduce exactly.
3. **Merge candidates and preserve provenance.** Canonicalize stable paper
   identifiers, retain all relevant source scores/snippets, and make
   conflicts in metadata visible.
4. **Add criterion-level relevance judgments.** Ask the judge for structured
   output tied to evidence; validate the output schema and persist the
   assessment. Use human-reviewed examples to calibrate prompts and thresholds.
5. **Add bounded citation expansion.** Traverse references and citing papers
   from high-relevance seeds, track visited IDs to avoid repeated work, and
   set round/candidate/request budgets.
6. **Add source prioritization.** Begin with a deterministic allocation or
   simple yield metrics. Introduce a bandit only when there is enough logged
   source-specific feedback to evaluate its benefit. Ai2's blog reports a
   batched multi-armed-bandit method but does not publish enough details here
   to reproduce its policy exactly.
7. **Rank and explain separately.** Store relevance and metadata preference
   features separately, then apply a versioned ranking policy. Generate
   explanations from the candidate's actual evidence, not from its title alone.
8. **Evaluate retrieval and judgments independently.** Measure recall at
   candidate generation, precision/recall of relevance judgments, ranking
   quality, citation-expansion yield, latency, and model/API cost. Keep a
   frozen query set and report mode/configuration alongside each result.
9. **Add production controls.** Use provider timeouts, bounded concurrency,
   rate-limit handling, retry budgets, caching with corpus/version keys,
   request tracing, and user-visible partial failures. Apply data-retention
   and privacy rules to search queries and logs.

### Open-source starting point and limitations

Ai2's [public `asta-paper-finder` repository](https://github.com/allenai/asta-paper-finder)
is useful for studying a concrete decomposition:

- `agents/mabool/api/mabool/agents/paper_finder/paper_finder_agent.py`:
  top-level orchestration and routing.
- `agents/mabool/api/mabool/agents/query_analyzer/query_analyzer.py`:
  query-intent and constraint analysis.
- `agents/mabool/api/mabool/agents/complex_search/broad_search.py`:
  source orchestration, iterative search, candidate merging, and relevance
  judgment flow.
- `agents/mabool/api/mabool/agents/dense/` and
  `agents/mabool/api/mabool/agents/snowball/`: dense retrieval and
  citation-expansion areas in the snapshot.
- `agents/mabool/api/mabool/agents/common/computed_fields/`: relevance and
  evidence-related computed fields.

The repository README says this is a frozen, non-maintained snapshot, that
the online product has additional features and access to datasets/indexes not
available through its public API, and that the release removed some internal
search APIs and environment/UI/conversation code. It documents a FastAPI
server and dependencies on OpenAI, Semantic Scholar, Cohere, and Google API
keys for that snapshot. These are setup facts for the release, not a
recommendation to depend on those providers or a guarantee about Ai2's current
production configuration. Review its license and notices before reusing code
or bundled data.

## What the supplied citation study does and does not establish

The supplied study evaluates **Summarize Literature**, not the Paper Finder
search workflow. The journal page describes ten domain-specific queries and
two independent collection rounds. It reports high citation intensity in the
generated reports, variation in cited-reference sets for repeated queries,
and incomplete concordance between retrieved documents and those ultimately
cited. The authors also note limitations in query count and disciplinary
scope.

These findings are relevant to system design in a narrower way: synthesized
reports should make evidence selection traceable and repeated-run variability
measurable. They do **not** reveal Paper Finder's candidate retrieval
algorithm, its ranking weights, or the causal mechanism for citation choice
inside report generation.

Do not conflate Paper Finder with ScholarQA's separately published RAG
workflow. Ai2's ScholarQA description mentions a Vespa index, BM25 plus dense
retrieval, transformer reranking, quote extraction, and report generation;
those details are about ScholarQA and are not evidence that Paper Finder uses
the same retrieval stack.

## Reported limitations and cautions

Ai2's Paper Finder blog identifies challenges including metadata queries,
unfamiliar vocabulary, very long queries, criteria distributed across parts
of a paper, numeric constraints, and negated requirements. The blog also
describes the system as relatively rigid and notes multi-turn interaction as
work in progress at publication time. These statements describe the system
as presented in 2025, not a guarantee of current behavior.

The same blog reports its evaluation on LitSearch using a Semantic Scholar
corpus substantially larger than the benchmark's provided corpus, with
perfect relevance for 89% and high relevance for 98% of queries; it reports
85% and 97%, respectively, in fast mode. These are Ai2's reported results in
that post and setup, not an independent replication or a guarantee for other
query populations.

As with any research search assistant:

- A retrieved paper is not necessarily relevant, and a judged-relevant paper
  is not necessarily high-quality or methodologically sound.
- A query that omits terminology used by a field can miss relevant work.
- Citation links are discovery paths, not evidence that a paper is correct or
  important.
- Search results depend on the corpus, index freshness, metadata quality,
  licensing/access, and service configuration.
- A generated explanation is useful only when its supporting evidence can be
  inspected and checked against the paper.

## References

1. **Orduña-Malea, E., & Lopezosa, C. (2025).**
   *Unraveling the Ai2 Asta Scholarly Research Assistant Citation System.*
   Revista Panamericana de Comunicación, 7(2).
   [Journal article and DOI](https://doi.org/10.21555/rpc.v7i2.3675).
   [Article landing page](https://revistas.up.edu.mx/rpc/en/article/view/3675).
   Also supplied locally as
   [the PDF](<./Unraveling the Ai2 Asta Scholarly Research Assistant Citation.pdf>).
   Used here only for the study's Summarize Literature methods/results and
   limitations.
2. **Ai2. (2025-03-26; update 2025-08-21).**
   [Introducing Ai2 Paper Finder](https://allenai.org/blog/paper-finder).
   Primary source for the published workflow, source types, relevance
   judgments, batched multi-armed bandit, fast/extensive modes, evaluation
   claims, limitations, and the frozen-code announcement.
3. **Ai2.**
   [Frozen Paper Finder code and README](https://github.com/allenai/asta-paper-finder).
   Primary source for what the public snapshot contains, how it differs from
   the live product, and how the released server is configured.
   [Top-level agent](https://github.com/allenai/asta-paper-finder/blob/main/agents/mabool/api/mabool/agents/paper_finder/paper_finder_agent.py),
   [query analyzer](https://github.com/allenai/asta-paper-finder/blob/main/agents/mabool/api/mabool/agents/query_analyzer/query_analyzer.py),
   and [broad-search workflow](https://github.com/allenai/asta-paper-finder/blob/main/agents/mabool/api/mabool/agents/complex_search/broad_search.py).
4. **Ai2. (2025-08-26).**
   [Asta: Accelerating science through trustworthy agentic AI](https://allenai.org/blog/asta).
   Describes Find papers as part of Asta and distinguishes it from
   Summarize literature.
5. **Ai2. (2025-01-21; updated 2025-03-05).**
   [Introducing Ai2 ScholarQA](https://allenai.org/blog/ai2-scholarqa).
   Used only to identify the separate ScholarQA retrieval/synthesis workflow,
   not as evidence for Paper Finder internals.
6. **Semantic Scholar.**
   [Academic Graph API documentation](https://api.semanticscholar.org/api-docs/graph).
   Reference for the public academic graph API family cited by Ai2; this API
   documentation does not describe Ai2's private index configuration.
