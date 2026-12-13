# PaperFinder Workflow

This guide describes the single-turn PaperFinder snapshot in this repository. It follows the implementation, which is not identical to the live product and does not include its multi-turn conversation or UI behavior.

## What PaperFinder does

PaperFinder turns a natural-language request into structured search criteria, selects a search strategy, gathers candidate papers, judges and ranks them, then returns a paper collection with a human-readable explanation. It uses LLM calls for query interpretation and selected relevance judgments, alongside search services and hand-coded orchestration.

## High-level workflow

```mermaid
flowchart TD
    U[User paper description] --> API[POST /api/2/rounds]
    API --> CACHE{Cached result requested<br/>and available?}
    CACHE -->|Yes| RESP[Return cached result]
    CACHE -->|No| INPUT[Build PaperFinder input]
    INPUT --> ANALYZE[Analyze query and extract specifications]
    ANALYZE --> ROUTE{Select workflow}

    ROUTE -->|Non-trivial metadata-only specification| META[Metadata planner]
    ROUTE -->|Title or named paper| SPEC[Specific-paper search]
    ROUTE -->|Author request| AUTHOR[Author search]
    ROUTE -->|Content/topic request| BROAD[Broad content search]
    ROUTE -->|Venue/year without content| FILTER[Metadata-only search]
    ROUTE -->|Partial analysis| SUGGEST[LLM paper suggestions]
    ROUTE -->|Refusal or no actionable criteria| REFUSAL[Refusal / partial response]

    SPEC --> POST[Complete and sort paper records]
    AUTHOR --> POST
    BROAD --> POST
    FILTER --> POST
    META --> POST
    SUGGEST --> POST
    REFUSAL --> RESP
    POST --> RESP[Return papers, explanation, and query analysis]
```

### Workflow selection at a glance

The analyzer extracts content/relevance criteria, authors, venues, domains, time range, broad-vs-specific intent, and other query properties. A second LLM extraction produces structured paper specifications for metadata planning.

| Request intent | Main path |
|---|---|
| An exact paper title | Match a title, then retrieve the matched paper; if no paper is found, retry as a broad search |
| A paper by a descriptive name | Search using the extracted paper name and query details |
| Papers by one or more authors | Search and filter papers associated with the authors |
| Papers about a topic | Broad search; `diligent` uses the iterative search, while `infer` and `fast` use the fast search |
| Venue/year or other supported metadata-only constraints | Metadata planner, or metadata-only search when there is no author/content query |
| Incomplete analysis | Return suggested papers based on the original query |
| Unsupported/refused or non-actionable request | Return a refusal/partial response, or an empty result with an explanation |

## Detailed workflow

```mermaid
flowchart TD
    subgraph ENTRY["1. API and request setup"]
        A[POST /api/2/rounds] --> B{Read results from cache?}
        B -->|Hit| Z[Return serialized result]
        B -->|Miss / cache bypass| C[Create empty input collection and PaperFinderInput]
        C --> D[Run PaperFinder within concurrency-limited round]
    end

    subgraph INTERPRET["2. Query interpretation"]
        D --> E[Concurrently: decompose query and extract paper specifications]
        E --> F[Normalize fields, infer query type, resolve title if applicable]
        F --> G{Analysis result}
    end

    subgraph ROUTING["3. Route to a search workflow"]
        G -->|Success + non-trivial metadata-only specification| H[Build metadata operation plan]
        G -->|Success: specific title| I[Specific-by-title agent]
        G -->|Success: specific name| J[Specific-by-name agent]
        G -->|Success: authors| K[Search-by-authors agent]
        G -->|Success: broad content| L{operation_mode}
        L -->|diligent| M[Iterative broad search]
        L -->|infer or fast| N[Fast broad search]
        G -->|Success: metadata-only| O[Metadata-only agent]
        G -->|Partial success| P[LLM suggested papers]
        G -->|Refusal| Q{Refusal handling}
        G -->|No actionable data| R[Empty result + failure explanation]
        Q -->|Search may proceed| S[Run applicable search path]
        Q -->|Soft refusal / cancel| T[Partial response with explanation]
    end

    subgraph RETRIEVAL["4. Broad-search retrieval and judgment"]
        M --> M1[Iteration 1: dense retrieval + keyword search + suggestions]
        M1 --> M2{Citation strategy enabled<br/>or anchors supplied?}
        M2 -->|Yes| M3[Also search by citations]
        M2 -->|No| M4[Merge candidates]
        M3 --> M4
        M4 --> M5[Run relevance judgments; adaptively load up to quota]
        M5 --> M6[Snowball from relevant documents/snippets]
        M6 --> M7[Iteration 2: dense retrieval + snowball]
        M7 --> M8[Judge/update candidates; keep relevant papers and apply metadata filters]

        N --> N1[Parallel dense-index retrieval and Semantic Scholar relevance search]
        N1 --> N2[Snippet-based snowball retrieval]
        N2 --> N3[Apply author, venue, and time filters]
        N3 --> N4[Cohere reranking; fall back to source ranks if unavailable]
        N4 --> N5[LLM relevance judgments on a quota-limited candidate set]
        N5 --> N6[Keep relevant papers]
    end

    subgraph FINAL["5. Finalize response"]
        H --> V[Load required document fields]
        I --> W[Retry broad search if no title match]
        J --> V
        K --> V
        O --> V
        P --> V
        S --> V
        W --> V
        M8 --> V
        N6 --> V
        V --> X[Sort using query relevance and requested/assumed recency or centrality]
        X --> Y[Compute final agent score and build summary/explanation]
        Y --> Z
        R --> Z
        T --> Z
    end
```

### Broad-search modes

- **Fast (`infer` or `fast`)**: retrieves dense results for the analyzed content from applicable dense indexes and Semantic Scholar in parallel; expands candidates from relevant snippets; filters metadata; reranks with Cohere when possible (otherwise source rank); and judges a quota-limited set for relevance.
- **Diligent**: runs up to two search iterations. It combines dense retrieval, keyword search, and LLM suggestions in the first iteration, adds citation-based search when the query is classified as suitable or anchors are present, judges the merged results, then follows references/snippets and runs another dense/snowball iteration. Relevance short-circuiting can stop additional work early.

## Important implementation details

1. **Anchors**: supplied corpus IDs are enriched with matching snippets/metadata. For content searches, the analyzer may use an LLM to minimally add anchor context to the content query. Anchors also inform the broad-search citation strategy.
2. **Metadata planning**: structured `PaperSpec` criteria are converted into document operations, such as title or venue/year search, unions, intersections, and citation/reference operations where supported. This is separate from the metadata-only agent route.
3. **Relevance and ranking are different**: broad-search relevance judgments determine which candidates survive. The final ordering then uses the query's preferences, including recency/centrality when specified or configured as defaults. The output also loads a `final_agent_score` field.
4. **Fallbacks**: if a specific-title/name route returns no papers, PaperFinder retries in broad mode. If query analysis is partial, it falls back to LLM-suggested papers. Failures and refusals can produce partial responses rather than normal completed responses.
5. **Caching and concurrency**: the API route wraps rounds in a file-based cache and limits concurrent rounds with a priority semaphore.

## API wiring note

The request model includes `inserted_before`, but the current `/api/2/rounds` route passes only the paper description, anchor corpus IDs, and operation mode to the cached round runner. It does not forward `inserted_before` into the search workflow, and it is not part of that runner's cache key. Treat the field as **not currently enforced by this route**.

## Code map

- API route and cache boundary: [round_v2_routes.py](agents/mabool/api/mabool/api/round_v2_routes.py)
- Request schema: [rounds.py](agents/mabool/api/mabool/data_model/rounds.py)
- Main workflow and dispatch: [paper_finder_agent.py](agents/mabool/api/mabool/agents/paper_finder/paper_finder_agent.py)
- Query decomposition and route classification: [query_analyzer.py](agents/mabool/api/mabool/agents/query_analyzer/query_analyzer.py)
- Anchor enrichment: [anchor_docs.py](agents/mabool/api/mabool/agents/paper_finder/anchor_docs.py), [anchor.py](agents/mabool/api/mabool/agents/query_analyzer/anchor.py)
- Iterative broad search: [broad_search.py](agents/mabool/api/mabool/agents/complex_search/broad_search.py)
- Fast broad search: [fast_broad_search.py](agents/mabool/api/mabool/agents/complex_search/fast_broad_search.py)
- Dense query formulation and retrieval: [dense_agent.py](agents/mabool/api/mabool/agents/dense/dense_agent.py)
- Metadata operation planning: [plan.py](agents/mabool/api/mabool/agents/metadata_only/plan.py)
- Relevance filtering: [relevance_judgement_utils.py](agents/mabool/api/mabool/agents/common/relevance_judgement_utils.py)
