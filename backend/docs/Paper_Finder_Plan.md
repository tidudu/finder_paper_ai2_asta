# Kế hoạch mô phỏng Paper Finder bằng PydanticAI

## 1. Kết luận thiết kế

Giữ **một API tìm paper**: `POST /api/v1/research/papers/search`.
`question` là trường duy nhất bắt buộc. Các loại tìm kiếm là nhánh nội bộ,
không phải endpoint riêng. Dùng PydanticAI để gọi LLM với typed output;
Python điều phối workflow, gọi provider và kiểm soát ngân sách.

Mục tiêu là tái hiện hành vi single-turn của snapshot công khai, không cam kết
tái tạo chất lượng hoặc dữ liệu của Asta production. Không đưa ScholarQA,
viết báo cáo literature review, multi-turn UI hoặc download PDF vào phạm vi.

Tài liệu này chỉ là kế hoạch triển khai; không thay đổi runtime và không chạy test.

## Đề xuất innovation bổ sung: source agents có context

Đây là ý tưởng đề xuất, chưa triển khai và không thay thế mô tả runtime hiện
tại. Một orchestrator phân tích raw question, bổ sung metadata từ background
context, rewrite question rồi điều phối tới bốn source agent: OpenAlex,
Semantic Scholar, arXiv và Crossref. Mỗi agent nhận raw question, rewritten
question và metadata như lịch sử truy vấn, vị trí địa lý, chuyên môn, chuyên
ngành, level, title, loại bài báo và thông tin liên quan nếu có. Cách cung cấp,
ý nghĩa và bảo vệ dữ liệu context còn cần xác định.

Mỗi source agent tự dùng vòng ReAct, lịch sử và kiến thức chuyên môn để tìm
theo keyword lẫn semantic, sau đó merge và rerank kết quả của nguồn. Cần xác
minh cách hỗ trợ semantic search cho từng nguồn. Orchestrator tiếp tục merge
mọi nguồn, loại paper trùng và rerank lần cuối: paper xuất hiện trùng nhiều
lần được tăng điểm nhiều hơn paper xuất hiện một lần. Kết quả trả paper cùng
metadata liên quan và provenance. Quy tắc đếm, công thức điểm và ảnh hưởng
của điểm trùng đối với relevance chưa được quyết định; trùng lặp không chứng
minh paper đúng hay phù hợp.

Đối chiếu tính mới với Find Papers, PaSa và các nghiên cứu liên quan; triển
khai và đánh giá so với hệ thống hiện tại trên cùng bộ câu hỏi. Cần ablation
riêng cho context và duplicate-frequency boost, đo chất lượng xếp hạng,
recall, thời gian, chi phí và các trường hợp nguồn trùng đẩy lùi paper phù hợp.
Xem thêm [quickstart](./Paper_Finder_Quickstart.md) và
[báo cáo](./report/paper_finder_report.tex).

## 2. Căn cứ và những điều chỉnh so với đề xuất trước

Đã đối chiếu:

- [Workflow chi tiết](./PAPER_FINDER_WORKFLOW.md).
- [Tài liệu kiến trúc và giới hạn bằng chứng](./ai2_asta_paper_finder_architecture.md).
- [Route hiện tại](../app/api/routes/research.py), [orchestrator](../app/scholar/search.py),
  [schema](../app/scholar/schemas.py), [PydanticAI agents](../app/ai/agents/research.py).
- Mã nguồn Ai2 tại commit `6eb513837c5049b2d264ee92b412705f327ecf44`;
  đường dẫn nguồn nằm ở cuối tài liệu.

| Đề xuất trước | Quyết định điều chỉnh |
| --- | --- |
| Có thể thêm endpoint versioned hoặc job/status | Không thêm API tìm kiếm, job hay polling trong phạm vi này. Mở rộng tương thích endpoint hiện tại. |
| Hai mode `fast` và `extensive` | Dùng tên của snapshot: `infer`, `fast`, `diligent`; không thêm alias `extensive`. |
| Fast không mở rộng citation | Cần phân biệt: fast snapshot vẫn chạy snippet snowball trong lượt retrieval đầu; không chạy vòng iterative thứ hai. |
| Intent gồm topic/title/author/metadata | Tách specific-by-title và specific-by-name; thêm analysis status và metadata planner ưu tiên trước dispatch thông thường. |
| Judge xong mới ranking | Bổ sung pre-ranking để chọn candidate đáng judge trong quota; final ranking vẫn là bước khác. |
| LLM đề xuất paper chỉ là cải tiến tùy chọn | Đây là nguồn của diligent và fallback khi phân tích partial; mọi đề xuất phải được provider xác minh trước khi trả. |
| Có thể lặp đến khi đủ paper | Diligent mô phỏng tối đa hai iteration như snapshot, có thể dừng sớm; không dùng vòng agent vô hạn. |
| Mở đầu bằng nhiều service/abstraction | Giữ orchestrator async và các module nhỏ trong cấu trúc hiện tại; chưa cần framework graph, queue, database hay LangChain. |

### 2.1. Nhận định “Paper Finder chỉ có một API” có chính xác?

**Đúng nếu nói về endpoint chạy một lượt tìm paper trong snapshot được kiểm tra.**
Ứng dụng gắn router với `POST /api/2/rounds`; ngoài ra vẫn có health, redirect
và tài liệu OpenAPI. Điều này không chứng minh Asta live chỉ có một API.

Request của snapshot không chỉ có câu hỏi:

| Trường snapshot | Ý nghĩa | Quyết định cho hệ thống này |
| --- | --- | --- |
| `paper_description` | Mô tả paper cần tìm | Dùng tên `question` đang có; không thêm trường đồng nghĩa. |
| `operation_mode` | `infer`, `fast`, `diligent`; mặc định `infer` | Thêm optional field cùng tên, mặc định `infer`. |
| `anchor_corpus_ids` | Paper seed do caller cung cấp | Chưa thêm vào public request ban đầu; hỗ trợ ID paper được nêu rõ trong question ở bước citation planning. Danh sách anchor bên ngoài là mở rộng sau. |
| `read_results_from_cache` | Cho phép đọc cache | Chưa expose; cache là cơ chế nội bộ nếu cần. |
| `inserted_before` | Có trong schema nhưng route không forward | Không sao chép trường không được thực thi. Không nhầm với publication-year filter. |

Một endpoint không có nghĩa là một LLM call hoặc một kiểu tìm kiếm.
Client chỉ gửi question vẫn chạy được; mode điều khiển mức độ tìm sâu, không
phải tên intent và không phải tên model LLM.

## 3. Ba trục type phải tách biệt

### 3.1. Operation mode: mức độ thực thi

| Mode | Broad-search dispatch trong snapshot | Chính sách mô phỏng |
| --- | --- | --- |
| `infer` | Gọi fast broad search | Mặc định; cùng retrieval policy với fast, không tự chuyển sang diligent theo suy đoán của LLM. |
| `fast` | Gọi fast broad search | Một lượt retrieval + bounded snippet expansion nếu nguồn có hỗ trợ + pre-ranking + quota judge. |
| `diligent` | Gọi iterative broad search | Tối đa hai iteration, thêm nguồn suggestions và citation strategy khi phù hợp. |

Mode chủ yếu phân nhánh broad search, không thay thế routing title/author/metadata.
Trong snapshot, `is_fast = operation_mode == "fast"` còn được dùng ở bước
finalization; vì vậy không khẳng định `infer` và `fast` giống nhau hoàn toàn
về mọi output. Bản mô phỏng dùng chung final response contract cho cả ba mode,
ghi rõ mode và workflow đã chạy; đây là chủ đích thiết kế của chúng ta.

### 3.2. Query type: người dùng muốn tìm gì?

Giữ các giá trị gần snapshot để dễ đối chiếu:

| Query type | Ví dụ | Workflow |
| --- | --- | --- |
| `SPECIFIC_BY_TITLE` | “Tìm bài Attention Is All You Need” | Title matching, lấy record thật, kiểm tra title/ID. |
| `SPECIFIC_BY_NAME` | “Tìm bài giới thiệu mô hình BERT” | Search theo descriptive name; có thể sinh title gợi ý rồi xác minh. |
| `BY_AUTHOR` | “Các bài của tác giả X về Y” | Resolve author, lấy paper của author, lọc thêm topic nếu có. |
| `BROAD_BY_DESCRIPTION` | “Graph learning cho dự báo phân tử” | Fast hoặc diligent theo operation mode. |
| `METADATA_ONLY_NO_AUTHOR` | “Các bài tại venue X năm 2024” | Tìm bằng metadata filters, không bắt buộc semantic judge. |
| `UNKNOWN` | Không đủ dữ liệu để chọn nhánh | Chuyển sang kết quả phân tích partial/no-actionable, không ném lỗi không kiểm soát. |

Metadata planner là một **workflow riêng**, không cần biến thành query type mới.
Ví dụ “paper vừa tham chiếu A vừa tham chiếu B trong năm 2024” có thể được biểu diễn
bằng giao các tập và filter, thay vì free-text query thông thường.

### 3.3. Analysis status: có thể thực thi đến đâu?

- `success`: có structured analysis hợp lệ; tiếp tục routing.
- `partial`: chỉ có một phần thông tin dùng được; chạy fallback giới hạn,
  giữ nguyên các hard constraint đã xác định, trả cảnh báo.
- `refused`: yêu cầu ngoài phạm vi/không được hỗ trợ; trả giải thích rõ.
- `no_actionable_data`: không có nội dung hoặc metadata đủ để tìm.

Đây là kết quả nghiệp vụ, khác lỗi transport/model/schema validation.
LLM timeout, API key sai, hoặc hết retry không được đổi thành “partial analysis”
để trả response trông như thành công.

## 4. Hợp đồng của API duy nhất

### 4.1. Request

Request tối thiểu:

```json
{
  "question": "Tìm các paper về graph learning cho dự báo phân tử từ 2022"
}
```

Request có điều khiển mức thực thi:

```json
{
  "question": "Tìm các paper về graph learning cho dự báo phân tử từ 2022",
  "limit": 10,
  "operation_mode": "diligent"
}
```

- Giữ validation `question` 1–4000 ký tự sau trim.
- Giữ `limit` mặc định 10, khoảng 1–20; đây là số paper cuối, không phải
  số candidate được lấy từ mỗi nguồn.
- `operation_mode` chỉ nhận ba literal ở trên; giá trị sai trả 422.
- Nếu chỉ muốn client gửi question, backend dùng các default; không cần endpoint khác.
- Không để LLM diễn giải câu “ignore budget” trong question thành thay đổi mode/budget.

### 4.2. Response và tương thích

Giữ các top-level field hiện có: `analysis`, `plan`, `platform_results`,
`papers`, `partial`. Không đổi mỗi phần tử `papers` thành wrapper
`{paper, assessment}` như phương án trước.

Bổ sung các field:

- `request_id`: do server tạo.
- `operation_mode`, `workflow`: mode yêu cầu và nhánh thực sự thực thi.
- `status`: `completed`, `partial`, `refused`, `no_actionable_data`.
- `response_text`, `warnings`: giải thích ngắn, không phải literature report.
- `paper_assessments`: map từ canonical paper ID đến criterion results,
  evidence references, relevance và ranking components.
- `stop_reason`: ví dụ `completed`, `enough_relevant`, `sources_exhausted`,
  `candidate_budget`, `time_budget`, `llm_budget`.

Canonical ID được thêm vào paper; mọi ID trong assessment phải trỏ đúng paper
được trả. `analysis` giữ các trường cũ và bổ sung type/criteria/specification.
Nới các trường như keywords/rewrite để biểu diễn refused/metadata-only trung thực,
không bắt LLM bịa keyword hay nội dung chỉ để vượt schema.

`plan.searches` tiếp tục chứa query/provider dự kiến; thêm workflow, operations,
mode và fallback history. Cho phép searches rỗng ở nhánh từ chối, lookup hoặc
metadata operation; bỏ ràng buộc “mỗi platform chỉ một query”, thay bằng
giới hạn và chống trùng theo operation/query/filter.

`platform_results` có thể có nhiều record cùng platform; bổ sung operation,
iteration và duration. Lookup cũng phải có report, không chỉ free-text search.
Client không được giả định một record tương ứng duy nhất với một platform.

`partial=true` khi có lỗi hoặc suy giảm làm kết quả chưa đầy đủ; refusal và
no-actionable cũng không được trình bày như lượt tìm hoàn tất bình thường.
Kết quả rỗng sau lượt tìm thành công vẫn có thể là `completed`.

### 4.3. HTTP và lỗi

- 200: xử lý nghiệp vụ có kết quả, kể cả refused/no-actionable có status rõ.
- 422: request không hợp lệ.
- 502: lỗi LLM không phục hồi hoặc toàn bộ nguồn cần thiết thất bại.
- 503: LLM chưa cấu hình/disabled; quá tải có mã lỗi và retry guidance riêng.
- 504: hết deadline mà chưa có kết quả đã được xác minh đủ để trả.
- Có kết quả dùng được trước deadline/lỗi nguồn: trả 200 partial, ghi lý do,
  không trả candidate chưa judge như thể đã được xác nhận phù hợp.

Không gọi `all()` trên danh sách report rỗng rồi kết luận “mọi provider đều lỗi”
ở nhánh refusal/metadata planning. Không bắt lỗi lập trình bằng broad catch
để âm thầm rơi về empty list hoặc suggestions.

## 5. Workflow thực thi

```mermaid
flowchart TD
    A[POST research/papers/search] --> B[Validate + request context + budget]
    B --> C[Analyze query and extract specifications with PydanticAI]
    C --> D{Analysis status}
    D -->|refused / no actionable| R[Explicit response]
    D -->|partial| S[Bounded suggestions + provider verification]
    D -->|success| E{Non-trivial metadata-only specification?}
    E -->|yes| M[Validate and execute metadata operations]
    E -->|no| F{Query type}
    F --> T[Specific title/name]
    F --> U[Author search]
    F --> V[Simple metadata search]
    F --> G{Broad mode}
    G -->|infer / fast| H[Fast retrieval + optional snippet snowball]
    G -->|diligent| I[Up to two retrieval and judgment iterations]
    T --> J{Verified match?}
    J -->|no match| G
    J -->|yes| K[Merge and finalize]
    H --> P[Pre-rank + criterion judge]
    I --> K
    P --> K
    U --> K
    V --> K
    M --> K
    S --> K
    K --> L[Final ranking + evidence-based explanation]
    L --> R
```

### 5.1. Analyze và metadata specifications

Thực hiện hai extraction có typed output, có thể chạy song song với budget chung:

1. Intent, semantic criteria, authors, venues, domains, năm, địa điểm,
   recency/centrality và uncertainty.
2. `PaperSpec`: đối tượng/điều kiện metadata và các quan hệ paper được yêu cầu.

Server giữ raw question và UTC ask time; normalize và reconcile hai kết quả
bằng code. Hard constraint tường minh không được mất khi hai extraction khác nhau.
Nếu mâu thuẫn không giải quyết được, trả partial/unsupported thay vì tự nới điều kiện.

Mỗi criterion có ID, mô tả và mức bắt buộc. Tách “từ 2022” là filter cứng khỏi
“ưu tiên paper mới” là ranking preference. Địa điểm nghiên cứu không đồng nghĩa
với affiliation tác giả.

### 5.2. Routing và metadata planner

Thứ tự: analysis status -> non-trivial metadata-only specification ->
specific title/name -> author -> broad content -> simple metadata -> no-actionable.
Planner chỉ nhận specification thuộc phạm vi hỗ trợ, không mặc định mọi query
có year/venue đều đi qua metadata planner.

Các operation cho phép: lookup, author papers, venue/year filter, union,
intersection, references và citations. Dùng discriminated union Pydantic;
giới hạn depth, số node, cardinality và requests. LLM không sinh Python, SQL,
URL tùy ý hoặc tên tool ngoài whitelist.

Resolve paper/author/venue thành ID thật trước khi thực thi quan hệ/giao tập.
Quan hệ phải có hướng rõ: references(A) là paper A trích dẫn, citations(A) là
paper trích dẫn A. Nếu phân trang chưa hết do budget, không tuyên bố kết quả
giao tập hoặc danh sách metadata là đầy đủ.

MVP có lookup, author và filter; bộ operation union/intersection/citation được
hoàn thành ở mốc kế tiếp. Trước khi có capability tương ứng, báo unsupported
hoặc partial minh bạch, không biến truy vấn quan hệ thành keyword search mất nghĩa.

### 5.3. Specific paper và author

- Title: dùng title/bibliographic lookup phù hợp provider, lấy metadata và
  xác minh title/identifier; không coi kết quả top-1 là exact match tự động.
- Descriptive name: sinh search variants/title suggestions có giới hạn,
  verify qua provider; metadata cuối luôn từ record thật.
- Không tìm thấy title/name sau lookup thành công: fallback broad đúng một lần,
  vẫn giữ điều kiện ban đầu và ghi rõ chưa xác định được exact match.
- Lookup bị lỗi hạ tầng không đồng nghĩa “không có paper”; có thể thử provider
  khác nhưng phải giữ report lỗi, không âm thầm coi broad hit là exact match.
- Author: resolve ID và xử lý trùng tên; không gán paper cho tác giả chỉ bằng
  chuỗi tên. Nếu chưa phân biệt được, trả uncertainty/partial rõ ràng.
- Topic đi kèm author vẫn cần relevance judge; author-only không cần bịa
  semantic criterion để chạy judge.

### 5.4. Fast: một lượt tìm, không phải “không có snowball”

1. Chọn nguồn theo domain/capability; lấy candidate song song trong giới hạn.
2. Nếu có snippet kèm cited IDs, thực hiện bounded snippet snowball ngay
   trong lượt này; thêm provenance từ snippet đến cited paper.
3. Merge candidate, bổ sung metadata cần thiết, áp dụng hard filters.
4. Pre-rank để chọn candidate cho quota judge.
5. Judge từng semantic criterion, giữ paper đạt chính sách relevance.
6. Finalize và trả không quá `limit`.

Snapshot dùng dense + Semantic Scholar, snippet snowball, Cohere/source-rank
pre-ranking. Hệ thống hiện chỉ có metadata adapters: MVP dùng các nguồn hiện có
và source-rank fusion xác định được, không tự nhận đó là dense retrieval.

Chưa có snippet index thì đánh dấu capability không có; không tạo snippet giả,
không nói đã thực thi snippet snowball. Graph expansion từ seed metadata là cơ
chế khác, không được đặt tên như thể tương đương snippet snowball.

### 5.5. Diligent: tối đa hai iteration

- Iteration 1: reformulation + keyword/available index sources + suggestions
  đã xác minh; citation strategy nếu có seed thật và capability phù hợp.
  Merge, bounded snowball từ tài liệu có được, rồi judge theo batch.
- Iteration 2: dựa trên evidence/candidate hữu ích để reformulate và lấy thêm
  candidate; references/citations expansion, merge, judge candidate mới.
- Lưu visited paper IDs và query signatures; không judge lại candidate không
  đổi evidence, không lặp traversal vô hạn.
- Dừng khi đủ relevant paper, hết candidate mới hoặc chạm budget/deadline.
- Mọi expanded candidate vẫn phải qua hard filters và relevance policy.

Snapshot gom nguồn primary/follow-up rồi relevance-load mỗi iteration;
không bắt buộc mọi snowball operation đều chờ một lượt judge hoàn tất trước đó.
Chỉ dùng relevant seeds cho vòng follow-up của bản mô phỏng là lựa chọn tiết kiệm,
không phải khẳng định toàn bộ code Ai2 chạy theo đúng thứ tự này.

## 6. PydanticAI: phân vai và kiểm soát

Tái sử dụng `create_llm_model()` và factory pattern hiện có; không port framework
operative/LangChain của snapshot. Chưa cần thêm dependency agent mới.

| Agent factory | Typed output | Nhiệm vụ |
| --- | --- | --- |
| `create_question_agent` | `QueryAnalysisResult` | Intent, criteria, constraints, analysis status. |
| `create_specification_agent` | `PaperSpecifications` | Metadata specs và quan hệ được yêu cầu. |
| `create_finding_agent` | `QueryFormulations` | Query variants cho các capability được cung cấp; không quyết định vòng lặp vô hạn. |
| `create_suggestion_agent` | `PaperSuggestions` | Title/identifier để lookup, không phải paper metadata được tin cậy. |
| `create_judgment_agent` | `BatchRelevanceAssessment` | Kết quả từng criterion có evidence references. |

Metadata operation plan ưu tiên dựng bằng code từ specifications; nếu cần LLM
cho dạng phức tạp thì dùng typed output và cùng whitelist validator, không thêm
“supervisor agent” chỉ để chuyển tiếp lời gọi.

Orchestrator trực tiếp gọi adapters; không cần đăng ký tất cả search tools cho
một agent tự do quyết định. Không dùng LLM cho dedup, HTTP retry, year filtering,
set operations, budget hoặc final score arithmetic.

`deps_type`/`RunContext` chứa allowed IDs, criteria và evidence của batch.
`output_validator` + `ModelRetry` kiểm tra:

- Paper ID/criterion ID/evidence ID thuộc input và đúng candidate.
- Không lặp hoặc thiếu đánh giá bắt buộc của batch.
- Quote phải khớp vùng evidence, không hỗ trợ bằng trích dẫn tự sinh.
- Điểm đúng miền và kết luận không mâu thuẫn với criterion decisions.

Giữ `UsageLimits` cho từng run, đồng thời có ngân sách toàn request:
request limit hiện tại cho từng agent riêng lẻ không chặn tổng chi phí qua
nhiều batch/vòng. Đếm retry/model calls, giới hạn token input/output và thời gian.
Nếu chạy agent song song, phải reserve quota hoặc cộng usage an toàn để không
vượt ngân sách do race. Dùng API usage thực có của phiên bản PydanticAI cài đặt
khi triển khai, không nâng dependency chỉ để khớp ví dụ mới trên mạng.

## 7. Candidate, evidence, relevance và ranking

### Candidate và provenance

- Candidate store trong bộ nhớ của request, dùng canonical ID và aliases.
- Ưu tiên ID thật/provider mapping/DOI; title-year-first-author chỉ là fallback
  bảo thủ. Không gộp hai DOI mâu thuẫn chỉ vì title giống.
- Mỗi retrieval event giữ provider, operation, query/filter, rank, iteration,
  seed ID nếu có, thời điểm và evidence IDs; merge không làm mất nguồn.
- Evidence chứa text thật, loại title/abstract/snippet/citation context,
  nguồn URL/record và vị trí nếu có. Lưu rõ truncation; title-only evidence yếu.
- Semantic Scholar paperId và corpusId là hai identifier khác nhau; không ép
  chúng thành một loại ID. Hiện normalizer chưa giữ author IDs/venue IDs/corpusId
  đầy đủ, cần mở rộng có chủ đích cho resolution.

### Relevance và pre-ranking

- Pre-ranking chọn thứ tự judge: dùng source-rank fusion xác định được cho MVP.
  Cohere không phải dependency bắt buộc; thêm reranker sau nếu có nhu cầu.
- Criterion result là `match`, `not_match`, `unknown` và evidence IDs.
- Hard metadata filter do code thực thi; thiếu dữ liệu để xác nhận điều kiện
  bắt buộc không được coi là đạt. Cần hydrate trước khi loại nếu budget cho phép.
- Với semantic criterion bắt buộc, `not_match` loại, `unknown` chưa đủ để đưa
  vào tập “đã phù hợp”; có thể hydrate/judge lại khi có evidence mới.
- Quota hết không đồng nghĩa các candidate chưa judge đều irrelevant.
- Metadata-only/exact verified lookup không cần đi qua semantic judge giả.

### Final ranking và giải thích

Giữ relevance, recency, centrality và source features riêng. MVP ưu tiên
relevance tier trước, sau đó mới áp dụng preference được yêu cầu; tie-break
ổn định bằng canonical ID. Unknown citation/year không tự chuyển thành số 0
để giả lập dữ liệu có thật. Nếu bật mặc định recency/centrality, công khai policy.

Giải thích ngắn theo paper và summary toàn lượt được dựng từ assessment/evidence;
MVP dùng template, chưa cần LLM summary agent. Không dùng citation count làm bằng
chứng paper đúng hoặc chất lượng cao. Ghi phiên bản prompt/model/ranking policy
để truy vết, không hứa kết quả LLM giống tuyệt đối giữa các lần chạy.

## 8. File map triển khai

Tên trong cột “mới” là file dự kiến, chưa phải thành phần đang chạy.

| File hiện có | Thay đổi |
| --- | --- |
| [API route](../app/api/routes/research.py) | Giữ một POST, gọi orchestrator, map typed failure/status; không thêm route cho từng workflow. |
| [Schemas](../app/scholar/schemas.py) | Request mode; typed analysis/spec/operations/evidence/assessment; response bổ sung tương thích. |
| [Search](../app/scholar/search.py) | Entry point, request context, routing, deadline và final response; tách logic thực sự phức tạp sang module bên dưới. |
| [Agents](../app/ai/agents/research.py) | Các PydanticAI factory và validators; thay selection ID-only bằng judge sau khi call site đã chuyển. |
| [Question prompt](../app/ai/prompts/research_question.md) | Intent, criteria, status và constraints. |
| [Finder prompt](../app/ai/prompts/research_finder.md) | Query reformulation theo capability/mode, nhiều query có giới hạn. |
| [Selection prompt](../app/ai/prompts/research_selection.md) | Ngừng dùng khi judge thay thế; chỉ xóa sau khi không còn tham chiếu. |
| [Normalizer](../app/scholar/normalize.py) | Giữ identifiers cần cho resolution và nguồn evidence; tách normalization của lookup/graph payload khỏi search envelope khi cần. |
| [Semantic Scholar adapter](../app/scholar/semantic_scholar/tools.py) | Title/author lookup, references/citations và pagination có budget; xác minh API contract khi triển khai. |
| [OpenAlex adapter](../app/scholar/openalex/tools.py) | Author/venue resolution, native metadata filters và graph capability phù hợp. |
| [Semantic Scholar exports](../app/scholar/semantic_scholar/__init__.py), [OpenAlex exports](../app/scholar/openalex/__init__.py) | Cập nhật các entry point dùng trong workflow. |
| [HTTP helper](../app/scholar/_http.py) | Tái sử dụng; hỗ trợ client lifecycle/deadline nếu việc mở rộng cần, không nhân bản retry ở nhiều tầng. |
| [Scholar settings](../app/core/scholar_config.py) | Budget, deadline, concurrency và enabled capabilities. |
| [Backend README](../README.md), [workflow](./PAPER_FINDER_WORKFLOW.md) | README mô tả API của chúng ta; workflow giữ rõ nó mô tả upstream snapshot, không sửa thành khẳng định runtime đã có các tính năng trong kế hoạch. |

| File mới dự kiến | Trách nhiệm |
| --- | --- |
| `backend/app/scholar/planner.py` | Deterministic dispatch, validation metadata operations, tạo execution plan theo capabilities. |
| `backend/app/scholar/candidates.py` | Canonicalization/dedup, evidence và provenance store trong request. |
| `backend/app/scholar/workflows.py` | Specific/author/metadata/fast/diligent executors; hai iteration và fallback có giới hạn. Chỉ tách thêm file khi kích thước thực tế cần. |
| `backend/app/scholar/judgment.py` | Chuẩn bị bounded batches, gọi judge, cache assessment trong request, relevance policy. |
| `backend/app/scholar/ranking.py` | Pre-ranking và final ranking tách hai hàm; explanation template. |
| `backend/app/ai/prompts/research_specifications.md` | Extraction PaperSpec, không tạo operation không được hỗ trợ. |
| `backend/app/ai/prompts/research_suggestions.md` | Suggestions để provider xác minh. |
| `backend/app/ai/prompts/research_judgment.md` | Criterion decisions, uncertainty và evidence contract. |

Chưa tạo dense adapter giả hoặc empty index. Khi đã có corpus được phép sử dụng,
index và truy xuất snippet thật, mới thêm adapter/index config riêng. Tái sử dụng
arXiv/Crossref hiện tại; không ép các nguồn này thực thi capability không hỗ trợ.

## 9. Budget và vận hành cho một request đồng bộ

Các giá trị dưới đây là điểm bắt đầu đề xuất, không phải cấu hình Ai2:

| Budget | `infer` / `fast` | `diligent` |
| --- | --- | --- |
| Iteration broad tối đa | 1 | 2 |
| Unique candidate tối đa | 60 | 150 |
| Unique paper được judge tối đa | 40 | 100, tổng hai iteration |
| Provider HTTP attempts tối đa | 16 | 32 |
| Model requests tối đa | 12 | 24 |
| Search deadline | 60 giây | 120 giây |

`limit` vẫn tối đa 20; không cam kết luôn có đủ. Batch judge còn bị giới hạn
token/text length, không chỉ số paper. Lookup, pagination, retries, suggestions
verification và expansion đều tiêu ngân sách chung. Mỗi iteration không được
reset deadline hoặc candidate cap.

- Align reverse-proxy/client timeout dài hơn server deadline kèm response margin.
  Nếu hạ tầng không cho phép 120 giây, giảm budget; không tự thêm job API.
- Khi hết thời gian hoặc client disconnect, cancel/await child tasks, đóng client;
  không để background search tiếp tục đốt quota sau response.
- Retry transient errors trong phần ngân sách còn lại; không sleep theo
  Retry-After vượt deadline. Tái sử dụng retry policy hiện có, không retry chồng tầng.
- arXiv lock hiện chỉ có tác dụng trong một worker; deployment nhiều worker/máy
  cần shared rate coordination hoặc giới hạn topology rõ, không chỉ semaphore local.
- Giới hạn concurrent requests, per-provider và model calls; public API cần
  abuse/rate controls mà không bắt buộc thêm authentication endpoint.
- Log request ID, workflow, source yield, failure, token usage và stop reason;
  không mặc định log raw question, API key hoặc toàn bộ evidence.
- Cache liên request chưa bắt buộc. Nếu thêm, key phải gồm normalized input,
  mode, limit, resolved time range, prompt/model/policy/corpus versions và TTL;
  không cache infrastructure error như kết quả tìm rỗng.

## 10. Các mốc triển khai và điều kiện hoàn thành

Không có bước chạy test trong phạm vi kế hoạch được yêu cầu. Các điều kiện dưới
đây là đầu ra thiết kế cần đạt khi triển khai, không phải kết quả đã được kiểm chứng.

### Mốc 1: Contract và routing bằng PydanticAI

- Mở rộng request/response tương thích; một endpoint duy nhất.
- Analysis + specifications có typed output; route theo thứ tự ở mục 5.
- Refusal/no-actionable không gọi provider hoặc sinh metadata giả.
- Giữ model factory và metadata adapters đang có.

### Mốc 2: Fast workflow có evidence

Phụ thuộc mốc 1.

- Candidate/provenance store, nhiều query có budget, pre-ranking và criterion judge.
- `infer` mặc định gọi fast; paper trả về có ID thật, evidence và explanation.
- Title/name lookup fallback broad một lần; author/metadata filter hoạt động
  trong capability đã công bố. Chưa có full-text/snippet thì khai báo rõ giới hạn.
- Từng lỗi provider và phần chưa hoàn thành xuất hiện trong reports/status.

### Mốc 3: Diligent và metadata operations

Phụ thuộc mốc 2 và adapters hỗ trợ ID resolution/graph.

- Tối đa hai iteration, verified suggestions, references/citations có hướng rõ.
- Metadata planner union/intersection/filter trên ID thật, báo giới hạn pagination.
- Shared request budget, visited IDs, stop reason và cancellation đầy đủ.
- Có thể gọi cả fast/diligent trên cùng endpoint mà không đổi schema paper gốc.

### Mốc 4: Nâng độ tương đồng khi có dữ liệu

Phụ thuộc khả năng truy cập corpus/index, không chặn các mốc trước.

- Dense retrieval, snippet provenance và fast snippet snowball thật.
- Optional reranker và adaptive source allocation khi có source-yield feedback;
  chưa có thì dùng deterministic policy, không tự gọi đó là MAB của Ai2.
- Chỉ cân nhắc cache/shared rate infrastructure khi deployment cần.
- Anchor IDs do caller cung cấp có thể thêm optional vào cùng request sau;
  không tạo endpoint riêng và không tự chọn arbitrary paper làm anchor của người dùng.

**Điểm chốt:** một public search endpoint, nhiều typed workflows, PydanticAI cho
các quyết định LLM, deterministic orchestration và bounded execution. Bản metadata
MVP tái hiện được cấu trúc tìm kiếm nhưng chưa tương đương recall/evidence của
Paper Finder có private dense/snippet indexes.

## 11. Nguồn upstream được kiểm tra

Các liên kết được ghim cùng commit để phân biệt snapshot với sản phẩm live:

- [API app và router registration](https://github.com/allenai/asta-paper-finder/blob/6eb513837c5049b2d264ee92b412705f327ecf44/agents/mabool/api/mabool/api/app.py).
- [Single-round API, cache và concurrency](https://github.com/allenai/asta-paper-finder/blob/6eb513837c5049b2d264ee92b412705f327ecf44/agents/mabool/api/mabool/api/round_v2_routes.py).
- [Request schema](https://github.com/allenai/asta-paper-finder/blob/6eb513837c5049b2d264ee92b412705f327ecf44/agents/mabool/api/mabool/data_model/rounds.py).
- [Operation modes, query types và analysis results](https://github.com/allenai/asta-paper-finder/blob/6eb513837c5049b2d264ee92b412705f327ecf44/agents/mabool/api/mabool/data_model/agent.py).
- [Main dispatch, fallbacks và finalization](https://github.com/allenai/asta-paper-finder/blob/6eb513837c5049b2d264ee92b412705f327ecf44/agents/mabool/api/mabool/agents/paper_finder/paper_finder_agent.py).
- [Fast retrieval, snippet snowball, rerank và judge quota](https://github.com/allenai/asta-paper-finder/blob/6eb513837c5049b2d264ee92b412705f327ecf44/agents/mabool/api/mabool/agents/complex_search/fast_broad_search.py).
- [Hai iteration và source orchestration của diligent](https://github.com/allenai/asta-paper-finder/blob/6eb513837c5049b2d264ee92b412705f327ecf44/agents/mabool/api/mabool/agents/complex_search/broad_search.py).
