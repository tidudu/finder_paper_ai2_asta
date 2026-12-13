from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

SearchText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
]
OperationMode = Literal["infer", "fast", "diligent"]


class Platform(StrEnum):
    OPENALEX = "openalex"
    SEMANTIC_SCHOLAR = "semantic_scholar"
    ARXIV = "arxiv"
    CROSSREF = "crossref"


class PaperSearchRequest(BaseModel):
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]
    limit: int = Field(default=5, ge=1, le=20)
    qid: str = ""


class BenchmarkRequest(BaseModel):
    start_row: int = Field(ge=1)
    end_row: int = Field(ge=1)
    limit: int = Field(default=10, ge=1, le=20)
    operation_mode: OperationMode = "fast"

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.end_row < self.start_row:
            raise ValueError("end_row must be greater than or equal to start_row")
        return self


class BenchmarkResponse(BaseModel):
    start_row: int
    end_row: int
    number_of_questions: int
    limit: int
    total_runs: int
    output_file: str


class RewrittenQuestions(BaseModel):
    academic: SearchText
    non_academic: SearchText


class YearRequirement(BaseModel):
    start_year: int | None = Field(default=None, ge=1, le=9999)
    end_year: int | None = Field(default=None, ge=1, le=9999)

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.start_year is None and self.end_year is None:
            raise ValueError("A year requirement must have at least one bound")
        if (
            self.start_year is not None
            and self.end_year is not None
            and self.start_year > self.end_year
        ):
            raise ValueError("start_year must not exceed end_year")
        return self


class QuestionTerms(BaseModel):
    rewrite_questions: RewrittenQuestions
    keywords: list[SearchText] = Field(min_length=1, max_length=12)
    field: SearchText | None
    major: SearchText | None
    year_require: YearRequirement | None
    location: SearchText | None


class QuestionAnalysis(QuestionTerms):
    raw_question: str
    ask_time: datetime


class PlatformQuery(BaseModel):
    platform: Platform
    query: SearchText


class SearchPlan(BaseModel):
    searches: list[PlatformQuery] = Field(min_length=4, max_length=4)
    reason: SearchText

    @model_validator(mode="after")
    def unique_platforms(self) -> Self:
        platforms = [search.platform for search in self.searches]
        if len(platforms) != len(set(platforms)):
            raise ValueError("Select each platform at most once")
        return self


class PaperSource(BaseModel):
    platform: Platform
    record_id: str
    landing_page_url: str | None = None
    pdf_url: str | None = None
    external_ids: dict[str, str] = Field(default_factory=dict)
    author_ids: list[str] = Field(default_factory=list)
    venue_id: str | None = None


class PaperMetadata(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(min_length=1)
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    publication_date: str | None = None
    abstract: str | None = None
    venue: str | None = None
    doi: str | None = None
    citation_count: int | None = None
    sources: list[PaperSource] = Field(min_length=1)


class PlatformResult(BaseModel):
    platform: Platform
    query: str
    status: Literal["success", "failed"]
    attempts: int = Field(ge=1, le=4)
    paper_count: int = Field(default=0, ge=0)
    error: str | None = None


class PaperSelection(BaseModel):
    paper_ids: list[int] = Field(max_length=20)


class PaperSearchResponse(BaseModel):
    analysis: QuestionAnalysis
    plan: SearchPlan
    platform_results: list[PlatformResult]
    papers: list[PaperMetadata]
    partial: bool
