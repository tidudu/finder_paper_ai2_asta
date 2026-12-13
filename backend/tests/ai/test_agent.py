import pytest
from pydantic import SecretStr
from pydantic_ai import Agent

from app.ai.agents.assistant import create_assistant_agent
from app.ai.llm.model import create_llm_model
from app.core.config import settings


def test_llm_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "LLM_ENABLED", False)

    with pytest.raises(RuntimeError, match="LLM is disabled"):
        create_llm_model()


def test_llm_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "LLM_ENABLED", True)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", None)

    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        create_llm_model()


def test_create_assistant_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "LLM_ENABLED", True)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", SecretStr("test-key"))
    monkeypatch.setattr(settings, "OPENAI_MODEL", "test-model")
    monkeypatch.setattr(settings, "LLM_BASE_URL", "http://localhost:1234/v1")

    assert create_llm_model().model_name == "test-model"
    assert isinstance(create_assistant_agent(), Agent)
