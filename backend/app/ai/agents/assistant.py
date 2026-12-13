from pathlib import Path

from pydantic_ai import Agent

from app.ai.llm.model import create_llm_model
from app.core.config import settings

_PROMPT_PATH = Path(__file__).parent.parent / "prompts" / "assistant.md"
_SYSTEM_PROMPT = _PROMPT_PATH.read_text(encoding="utf-8").strip()


def create_assistant_agent() -> Agent[None, str]:
    return Agent(
        create_llm_model(),
        name="assistant",
        system_prompt=_SYSTEM_PROMPT,
        model_settings={"temperature": settings.LLM_TEMPERATURE},
    )
