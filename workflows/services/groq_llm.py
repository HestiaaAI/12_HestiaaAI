"""Shared Groq chat completions for Brain Dump and Ask Hestia handbook answers."""

from __future__ import annotations

import logging

import requests
from django.conf import settings

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
logger = logging.getLogger(__name__)


class GroqLLMError(Exception):
    """Provider failure with a user-safe message."""


def groq_configured() -> bool:
    return bool((getattr(settings, "GROQ_API_KEY", "") or "").strip())


def groq_complete(
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 640,
    json_object: bool = False,
    timeout: tuple[float, float] = (3.05, 45),
) -> str:
    key = (getattr(settings, "GROQ_API_KEY", "") or "").strip()
    if not key:
        logger.warning("Groq completion skipped because GROQ_API_KEY is empty")
        raise GroqLLMError("Groq is not configured.")
    model = getattr(settings, "GROQ_MODEL", "openai/gpt-oss-20b")
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0,
        "max_completion_tokens": max_tokens,
    }
    if model in {"openai/gpt-oss-20b", "openai/gpt-oss-120b"}:
        # GPT-OSS counts reasoning and visible output against the same limit.
        payload.update(reasoning_effort="low", include_reasoning=False,
                       max_completion_tokens=max_tokens + 512)
    if json_object:
        payload["response_format"] = {"type": "json_object"}
    try:
        response = requests.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json=payload,
            timeout=timeout,
            allow_redirects=False,
        )
    except requests.Timeout as exc:
        logger.warning("Groq completion timed out")
        raise GroqLLMError("The AI service took too long.") from exc
    except requests.RequestException as exc:
        logger.warning("Groq completion failed to connect")
        raise GroqLLMError("The AI service could not be reached.") from exc
    if response.status_code != 200:
        logger.warning("Groq completion returned HTTP %s", response.status_code)
    if response.status_code in {401, 403}:
        raise GroqLLMError("The AI service needs a valid Groq API key.")
    if response.status_code == 429:
        raise GroqLLMError("The AI service is busy. Try again later.")
    if response.status_code != 200:
        raise GroqLLMError("The AI service could not complete this request.")
    try:
        choice = response.json()["choices"][0]
        content = choice["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        logger.warning("Groq completion returned an invalid response")
        raise GroqLLMError("The AI service returned an invalid response.") from exc
    if choice.get("finish_reason") == "length":
        logger.warning("Groq completion reached its token limit")
        raise GroqLLMError("The AI service did not finish its answer.")
    if not isinstance(content, str) or not content.strip():
        logger.warning("Groq completion returned no answer text")
        raise GroqLLMError("The AI service returned an empty answer.")
    return content.strip()
