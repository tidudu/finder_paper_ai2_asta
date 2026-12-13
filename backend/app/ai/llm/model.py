import asyncio
import logging

import httpx
from anthropic import APIError as AnthropicAPIError
from google.genai.errors import APIError as GoogleAPIError
from openai import APIError as OpenAIAPIError
from pydantic_ai.exceptions import AgentRunError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings

from app.core.config import settings

logger = logging.getLogger(__name__)
LLM_CALL_ERRORS = (
    AgentRunError,
    AnthropicAPIError,
    GoogleAPIError,
    OpenAIAPIError,
    httpx.HTTPError,
    TimeoutError,
)


class ResearchRetryModel(WrapperModel):
    def __init__(self, wrapped: Model, *, agent_name: str = "research") -> None:
        super().__init__(wrapped)
        self.agent_name = agent_name

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        logger.info(
            "Research LLM input agent=%s attempt=1 messages=%s request_parameters=%s",
            self.agent_name,
            messages,
            model_request_parameters,
        )
        try:
            return await self.wrapped.request(
                messages, model_settings, model_request_parameters
            )
        except LLM_CALL_ERRORS as exc:
            logger.warning(
                "Research LLM request failed (%s); retrying once in 60 seconds",
                type(exc).__name__,
            )
            await asyncio.sleep(60)
        logger.info(
            "Research LLM input agent=%s attempt=2 messages=%s request_parameters=%s",
            self.agent_name,
            messages,
            model_request_parameters,
        )
        return await self.wrapped.request(
            messages, model_settings, model_request_parameters
        )


def is_llm_configured() -> bool:
    return any(
        key is not None
        for key in (
            settings.CLAUDE_API_KEY,
            settings.OPENAI_API_KEY,
            settings.GEMINI_API_KEY,
        )
    )


def create_llm_model() -> Model:
    if not settings.LLM_ENABLED:
        raise RuntimeError("LLM is disabled. Set LLM_ENABLED=true to enable it.")

    if settings.CLAUDE_API_KEY is not None:
        provider = AnthropicProvider(
            api_key=settings.CLAUDE_API_KEY.get_secret_value(),
            base_url=settings.LLM_BASE_URL,
        )
        return AnthropicModel(settings.CLAUDE_MODEL, provider=provider)

    if settings.OPENAI_API_KEY is not None:
        provider = OpenAIProvider(
            api_key=settings.OPENAI_API_KEY.get_secret_value(),
            base_url=settings.LLM_BASE_URL,
        )
        return OpenAIChatModel(settings.OPENAI_MODEL, provider=provider)

    if settings.GEMINI_API_KEY is not None:
        provider = GoogleProvider(
            api_key=settings.GEMINI_API_KEY.get_secret_value(),
            base_url=settings.LLM_BASE_URL,
        )
        return GoogleModel(settings.GEMINI_MODEL, provider=provider)

    raise ValueError(
        "At least one provider API key must be configured when LLM_ENABLED is true "
        "(CLAUDE_API_KEY, OPENAI_API_KEY, or GEMINI_API_KEY)."
    )
