from typing import Any

import httpx

from app.core.config import scholar_settings


async def get_json(
    url: str,
    *,
    params: dict[str, Any],
    headers: dict[str, str] | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    async with httpx.AsyncClient(
        timeout=timeout if timeout is not None else scholar_settings.SCHOLAR_HTTP_TIMEOUT
    ) as client:
        response = await client.get(url, params=params, headers=headers)
        response.raise_for_status()
        data = response.json()
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object from {response.url.host}")
    return data


async def post_json(
    url: str,
    *,
    params: dict[str, Any],
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> Any:
    async with httpx.AsyncClient(
        timeout=scholar_settings.SCHOLAR_HTTP_TIMEOUT
    ) as client:
        response = await client.post(url, params=params, json=payload, headers=headers)
        response.raise_for_status()
        return response.json()


def require_text(value: str, name: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError(f"{name} must not be empty")
    return value


def validate_page(start: int, limit: int, max_limit: int) -> None:
    if start < 0:
        raise ValueError("The page offset must be non-negative")
    if not 1 <= limit <= max_limit:
        raise ValueError(f"limit must be between 1 and {max_limit}")
