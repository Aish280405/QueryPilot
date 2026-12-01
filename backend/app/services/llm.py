"""Thin wrapper around Gemini. Everything else talks to this, so switching provider means editing one file."""
import logging
import time
from typing import TypeVar

from google import genai
from google.genai import errors, types
from pydantic import BaseModel

from app.config import settings

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

_RETRY_CODES = {429, 500, 503}
_BACKOFF_SECONDS = (2, 6)


class LLMError(RuntimeError):
    """The model could not be reached or kept failing. Message is safe to show to the user."""


_client: genai.Client | None = None


def _get_client() -> genai.Client:
    global _client
    if not settings.gemini_api_key:
        raise LLMError("GEMINI_API_KEY is not set. Add it to backend/.env and restart the server.")
    if _client is None:
        _client = genai.Client(api_key=settings.gemini_api_key)
    return _client


def _call(contents: str, config: types.GenerateContentConfig):
    client = _get_client()
    for attempt in range(len(_BACKOFF_SECONDS) + 1):
        try:
            return client.models.generate_content(model=settings.gemini_model, contents=contents, config=config)
        except errors.APIError as exc:
            if exc.code in _RETRY_CODES and attempt < len(_BACKOFF_SECONDS):
                log.warning("Gemini returned %s, retrying in %ss", exc.code, _BACKOFF_SECONDS[attempt])
                time.sleep(_BACKOFF_SECONDS[attempt])
                continue
            if exc.code == 429:
                raise LLMError("Gemini rate limit reached (free tier). Wait a minute and try again.") from exc
            raise LLMError(f"Gemini request failed ({exc.code}).") from exc
    raise LLMError("Gemini request failed.")


def generate_structured(system: str, prompt: str, schema: type[T]) -> T:
    config = types.GenerateContentConfig(
        system_instruction=system,
        temperature=0,
        response_mime_type="application/json",
        response_schema=schema,
    )
    response = _call(prompt, config)
    parsed = response.parsed
    if not isinstance(parsed, schema):
        raise LLMError("The model returned a response in an unexpected format.")
    return parsed


def generate_text(system: str, prompt: str, temperature: float = 0.2) -> str:
    config = types.GenerateContentConfig(system_instruction=system, temperature=temperature)
    response = _call(prompt, config)
    return (response.text or "").strip()
