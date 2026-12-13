from datetime import UTC, datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.scholar.schemas import (
    OperationMode,
    PaperMetadata,
    PaperSearchRequest,
    Platform,
    RewrittenQuestions,
    SearchText,
    YearRequirement,
)

ResponseStatus = Literal["completed", "partial", "refused", "no_actionable_data"]
Relevance = Literal["matched", "exact_title", "exact_id", "metadata"]
QueryType = Literal[
    "SPECIFIC_BY_TITLE",
    "SPECIFIC_BY_NAME",
    "BY_AUTHOR",
    "BROAD_BY_DESCRIPTION",
    "METADATA_ONLY_NO_AUTHOR",
    "UNKNOWN",
]


class PaperFinderRequest(PaperSearchRequest):
    operation_mode: OperationMode = "infer"


class Criterion(BaseModel):
    id: SearchText
    description: SearchText
    required: bool = True


class FinderAnalysis(BaseModel):
    status: Literal["success", "partial", "refused", "no_actionable_data"]
    query_type: QueryType
    rewrite_questions: RewrittenQuestions | None = None
    keywords: list[SearchText] = Field(default_factory=list, max_length=12)
    field: SearchText | None = None
    major: SearchText | None = None
    year_require: YearRequirement | None = None
    location: SearchText | None = None
    criteria: list[Criterion] = Field(default_factory=list, max_length=10)
    explanation: str = ""
    raw_question: str = ""
    ask_time: datetime | None = None

    @model_validator(mode="after")
    def unique_criteria(self) -> Self:
        ids = [criterion.id for criterion in self.criteria]
        if len(ids) != len(set(ids)):
            raise ValueError("Criterion IDs must be unique")
        return self


class FinderAnalysisOutput(FinderAnalysis):
    criteria: list[Criterion] = Field(default_factory=list, max_length=8)


class PaperRelationship(BaseModel):
    direction: Literal["references", "citations"]
    target_title: SearchText | None = None
    target_openalex_id: SearchText | None = None
    target_doi: SearchText | None = None

    @model_validator(mode="after")
    def one_target(self) -> Self:
        if (
            sum(
                item is not None
                for item in (
                    self.target_title,
                    self.target_openalex_id,
                    self.target_doi,
                )
            )
            != 1
        ):
            raise ValueError("Provide exactly one relationship target")
        return self


NodeId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,32}$")]
MAX_EXPRESSION_DEPTH = 3


class MetadataCondition(BaseModel):
    id: NodeId
    author: SearchText | None = None
    venue: SearchText | None = None
    relationship: PaperRelationship | None = None

    @model_validator(mode="after")
    def one_condition(self) -> Self:
        if (
            sum(
                item is not None
                for item in (self.author, self.venue, self.relationship)
            )
            != 1
        ):
            raise ValueError("Provide exactly one author, venue or relationship")
        return self


class MetadataGroup(BaseModel):
    id: NodeId
    operator: Literal["intersection", "union"]
    children: list[NodeId] = Field(min_length=2, max_length=5)


class MetadataExpression(BaseModel):
    root: NodeId
    conditions: list[MetadataCondition] = Field(min_length=1, max_length=8)
    groups: list[MetadataGroup] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def valid_tree(self) -> Self:
        ids = [item.id for item in self.conditions] + [item.id for item in self.groups]
        if len(ids) != len(set(ids)):
            raise ValueError("Expression node IDs must be unique")
        groups = {group.id: group for group in self.groups}
        parents: dict[str, int] = dict.fromkeys(ids, 0)
        for group in self.groups:
            if len(group.children) != len(set(group.children)):
                raise ValueError("A group cannot repeat a child")
            for child in group.children:
                if child not in parents:
                    raise ValueError(f"Unknown expression node: {child}")
                parents[child] += 1
        if self.root not in parents or parents[self.root]:
            raise ValueError("The root must be an unreferenced expression node")
        if any(count != 1 for node, count in parents.items() if node != self.root):
            raise ValueError("Every non-root node must have exactly one parent")

        def depth(node: str, level: int) -> int:
            if level > MAX_EXPRESSION_DEPTH:
                raise ValueError("The expression is nested too deeply")
            group = groups.get(node)
            if group is None:
                return level
            return max(depth(child, level + 1) for child in group.children)

        depth(self.root, 0)
        # A tree with one parent per non-root node is connected iff all nodes
        # are reachable; otherwise a detached cycle would remain.
        reachable: set[str] = set()
        stack = [self.root]
        while stack:
            node = stack.pop()
            reachable.add(node)
            if node in groups:
                stack.extend(groups[node].children)
        if reachable != set(ids):
            raise ValueError("Every expression node must be reachable from the root")
        return self


class PaperSpecifications(BaseModel):
    title: SearchText | None = None
    paper_openalex_id: SearchText | None = None
    paper_doi: SearchText | None = None
    authors: list[SearchText] = Field(default_factory=list, max_length=5)
    author_operator: Literal["intersection", "union"] = "intersection"
    venue: SearchText | None = None
    year_require: YearRequirement | None = None
    relationships: list[SearchText] = Field(default_factory=list, max_length=5)
    relationship_constraints: list[PaperRelationship] = Field(
        default_factory=list, max_length=5
    )
    relationship_operator: Literal["intersection", "union"] = "intersection"
    metadata_expression: MetadataExpression | None = None
    other_hard_constraints: list[SearchText] = Field(default_factory=list, max_length=8)
    prefer_recent: bool = False
    prefer_cited: bool = False


class FinderQuery(BaseModel):
    platform: Platform
    query: SearchText


class FinderFormulations(BaseModel):
    searches: list[FinderQuery] = Field(min_length=4, max_length=4)
    reason: str = ""

    @model_validator(mode="after")
    def unique_platforms(self) -> Self:
        if len({search.platform for search in self.searches}) != len(Platform):
            raise ValueError("Provide exactly one query for each platform")
        return self


class FinderPlan(BaseModel):
    searches: list[FinderQuery] = Field(default_factory=list)
    reason: str = ""
    workflow: str
    operation_mode: OperationMode
    operations: list[str] = Field(default_factory=list)
    fallback_history: list[str] = Field(default_factory=list)


class FinderPlatformResult(BaseModel):
    platform: Platform
    query: str
    status: Literal["success", "failed"]
    attempts: int
    paper_count: int
    error: str | None = None
    operation: str
    iteration: int
    duration_seconds: float
    seed_id: str | None = None


class Evidence(BaseModel):
    id: str
    kind: Literal["title", "abstract", "metadata", "snippet", "citation_context"]
    text: str
    source_url: str | None = None
    truncated: bool = False
    section: str | None = None
    offset_start: int | None = None
    offset_end: int | None = None
    # For citation context, the canonical ID of the paper whose text cites this one.
    cited_by: str | None = None


class CriterionDecision(BaseModel):
    criterion_id: str
    decision: Literal["match", "not_match", "unknown"]
    evidence_ids: list[str] = Field(default_factory=list)
    quote: str | None = None


class CandidateAssessment(BaseModel):
    paper_id: str
    criteria: list[CriterionDecision]


class BatchAssessment(BaseModel):
    assessments: list[CandidateAssessment]


class RetrievalEvent(BaseModel):
    platform: Platform
    record_id: str
    operation: str
    query: str
    rank: int = Field(ge=1)
    iteration: int = Field(ge=1)
    seed_id: str | None = None
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class PaperAssessment(BaseModel):
    criteria: list[CriterionDecision]
    evidence: list[Evidence]
    relevance: Relevance
    source_rank_score: float
    explanation: str
    provenance: list[RetrievalEvent] = Field(default_factory=list)


class FinderPaper(PaperMetadata):
    canonical_id: str


class PaperFinderResponse(BaseModel):
    request_id: str
    operation_mode: OperationMode
    workflow: str
    status: ResponseStatus
    analysis: FinderAnalysis
    specifications: PaperSpecifications
    plan: FinderPlan
    platform_results: list[FinderPlatformResult]
    papers: list[FinderPaper]
    partial: bool
    response_text: str
    warnings: list[str]
    paper_assessments: dict[str, PaperAssessment]
    stop_reason: str
