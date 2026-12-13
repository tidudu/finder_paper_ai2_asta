from pathlib import Path

from pydantic_ai import Agent, ModelRetry, RunContext

from app.ai.llm.model import ResearchRetryModel, create_llm_model
from app.core.config import settings
from app.scholar.paper_finder_schemas import (
    BatchAssessment,
    FinderAnalysisOutput,
    FinderFormulations,
    PaperSpecifications,
)

_PROMPTS = Path(__file__).parent.parent / "prompts"


def create_finder_analysis_agent() -> Agent[None, FinderAnalysisOutput]:
    return Agent(
        ResearchRetryModel(create_llm_model(), agent_name="paper_finder_analysis"),
        name="paper_finder_analysis",
        output_type=FinderAnalysisOutput,
        system_prompt=(_PROMPTS / "paper_finder_analysis.md").read_text(
            encoding="utf-8"
        ),
        model_settings={"temperature": settings.LLM_TEMPERATURE, "timeout": 60},
        retries=1,
    )


def create_specification_agent() -> Agent[None, PaperSpecifications]:
    return Agent(
        ResearchRetryModel(create_llm_model(), agent_name="paper_finder_specifications"),
        name="paper_finder_specifications",
        output_type=PaperSpecifications,
        system_prompt=(_PROMPTS / "paper_finder_specifications.md").read_text(
            encoding="utf-8"
        ),
        model_settings={"temperature": settings.LLM_TEMPERATURE, "timeout": 60},
        retries=1,
    )


def create_formulation_agent() -> Agent[None, FinderFormulations]:
    return Agent(
        ResearchRetryModel(create_llm_model(), agent_name="paper_finder_formulation"),
        name="paper_finder_formulation",
        output_type=FinderFormulations,
        system_prompt=(_PROMPTS / "paper_finder_formulation.md").read_text(
            encoding="utf-8"
        ),
        model_settings={"temperature": settings.LLM_TEMPERATURE, "timeout": 60},
        retries=1,
    )


def create_judgment_agent() -> Agent[dict[str, dict[str, str]], BatchAssessment]:
    agent = Agent(
        ResearchRetryModel(create_llm_model(), agent_name="paper_finder_judgment"),
        name="paper_finder_judgment",
        deps_type=dict[str, dict[str, str]],
        output_type=BatchAssessment,
        system_prompt=(_PROMPTS / "paper_finder_judgment.md").read_text(
            encoding="utf-8"
        ),
        model_settings={"temperature": settings.LLM_TEMPERATURE, "timeout": 60},
        retries=1,
    )

    @agent.output_validator
    def validate_assessments(
        ctx: RunContext[dict[str, dict[str, str]]], output: BatchAssessment
    ) -> BatchAssessment:
        # The special key contains criterion IDs; all other keys are paper IDs.
        criteria = set(ctx.deps["__criteria__"])
        paper_ids = set(ctx.deps) - {"__criteria__"}
        received = [assessment.paper_id for assessment in output.assessments]
        if len(received) != len(set(received)) or set(received) != paper_ids:
            raise ModelRetry("Assess every supplied paper exactly once")
        for assessment in output.assessments:
            decisions = assessment.criteria
            ids = [decision.criterion_id for decision in decisions]
            if len(ids) != len(set(ids)) or set(ids) != criteria:
                raise ModelRetry("Assess every supplied criterion exactly once")
            evidence = ctx.deps[assessment.paper_id]
            for decision in decisions:
                if len(decision.evidence_ids) != len(set(decision.evidence_ids)):
                    raise ModelRetry("Do not duplicate evidence IDs")
                if any(
                    evidence_id not in evidence for evidence_id in decision.evidence_ids
                ):
                    raise ModelRetry("Evidence must belong to this paper")
                if decision.decision != "unknown" and not decision.evidence_ids:
                    raise ModelRetry("A match or non-match requires evidence")
                if decision.quote is not None and (
                    not decision.quote
                    or not any(
                        decision.quote in evidence[evidence_id]
                        for evidence_id in decision.evidence_ids
                    )
                ):
                    raise ModelRetry("Quotes must occur verbatim in cited evidence")
        return output

    return agent
