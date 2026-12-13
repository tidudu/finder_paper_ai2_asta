from pathlib import Path

from pydantic_ai import Agent, ModelRetry, RunContext

from app.ai.llm.model import ResearchRetryModel, create_llm_model
from app.core.config import settings
from app.scholar.schemas import PaperSelection, QuestionTerms, SearchPlan

_PROMPTS = Path(__file__).parent.parent / "prompts"


def create_question_agent() -> Agent[None, QuestionTerms]:
    return Agent(
        ResearchRetryModel(create_llm_model(), agent_name="research_question"),
        name="research_question",
        output_type=QuestionTerms,
        system_prompt=(_PROMPTS / "research_question.md").read_text(encoding="utf-8"),
        model_settings={"temperature": settings.LLM_TEMPERATURE, "timeout": 60},
        retries=3,
    )


def create_finding_agent() -> Agent[None, SearchPlan]:
    return Agent(
        ResearchRetryModel(create_llm_model(), agent_name="research_finder"),
        name="research_finder",
        output_type=SearchPlan,
        system_prompt=(_PROMPTS / "research_finder.md").read_text(encoding="utf-8"),
        model_settings={"temperature": settings.LLM_TEMPERATURE, "timeout": 60},
        retries=3,
    )


def create_selection_agent() -> Agent[tuple[int, int], PaperSelection]:
    agent = Agent(
        ResearchRetryModel(create_llm_model(), agent_name="research_finder_selection"),
        name="research_finder_selection",
        deps_type=tuple[int, int],
        output_type=PaperSelection,
        system_prompt=(_PROMPTS / "research_selection.md").read_text(encoding="utf-8"),
        model_settings={"temperature": settings.LLM_TEMPERATURE, "timeout": 60},
        retries=3,
    )

    @agent.output_validator
    def validate_selection(
        ctx: RunContext[tuple[int, int]], output: PaperSelection
    ) -> PaperSelection:
        candidate_count, limit = ctx.deps
        if len(output.paper_ids) > limit:
            raise ModelRetry(f"Select at most {limit} papers")
        if len(output.paper_ids) != len(set(output.paper_ids)):
            raise ModelRetry("Do not select duplicate paper IDs")
        if any(index < 0 or index >= candidate_count for index in output.paper_ids):
            raise ModelRetry("Only select IDs supplied in the candidates")
        return output

    return agent
