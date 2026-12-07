"""LLM client: provider dispatch, structured calls, retries, legal-choice fallback.

Supported backends are OpenRouter (default), OpenAI, and Anthropic. OpenRouter
and OpenAI share the OpenAI chat-completions shape; Anthropic uses its own
``/v1/messages`` transport, so the two are handled separately.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import requests
from dotenv import load_dotenv

from . import rand, schemas
from .schemas import action_schema

load_dotenv()

DEFAULT_PROVIDER = "openrouter"
ANTHROPIC_VERSION = "2023-06-01"
MAX_ATTEMPTS = 3
REQUEST_TIMEOUT = 60
JSON_MAX_TOKENS = 400
SPEECH_MAX_TOKENS = 120
MAX_SPEECH_WORDS = 30
FALLBACK_SPEECH = "I have nothing to add right now."
# Sampled per call so two runs never share the same sampling profile.
TEMPERATURE_MIN = 0.75
TEMPERATURE_MAX = 1.0
ERROR_DETAIL_LIMIT = 300

_FENCE_PATTERN = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


@dataclass(frozen=True)
class Provider:
    """Everything that differs between the supported backends."""

    base_url: str
    path: str
    key_env: tuple[str, ...]
    default_model: str
    # "openai" reuses the chat-completions shape, "anthropic" does not.
    style: str


PROVIDERS: dict[str, Provider] = {
    "openrouter": Provider(
        base_url="https://openrouter.ai/api/v1",
        path="/chat/completions",
        # API_KEY stays supported so existing .env files keep working.
        key_env=("OPENROUTER_API_KEY", "API_KEY"),
        default_model="deepseek/deepseek-v4.1-flash-1017",
        style="openai",
    ),
    "openai": Provider(
        base_url="https://api.openai.com/v1",
        path="/chat/completions",
        key_env=("OPENAI_API_KEY",),
        default_model="gpt-6.2-sol",
        style="openai",
    ),
    "anthropic": Provider(
        base_url="https://api.anthropic.com",
        path="/v1/messages",
        key_env=("ANTHROPIC_API_KEY",),
        default_model="claude-sonnet-5-5",
        style="anthropic",
    ),
}


@dataclass(frozen=True)
class Settings:
    """Resolved provider, model, key, and endpoint for this process."""

    provider: str
    model: str
    api_key: str
    url: str

    @property
    def style(self) -> str:
        return PROVIDERS[self.provider].style


class LLMError(RuntimeError):
    """Raised when the provider returns a response we cannot use."""


def _resolve(provider: str | None = None, model: str | None = None) -> Settings:
    """Resolve settings from explicit values, then the environment, then defaults."""
    name = (provider or os.getenv("LLM_PROVIDER") or DEFAULT_PROVIDER).strip().lower()
    spec = PROVIDERS.get(name)
    if spec is None:
        valid = ", ".join(sorted(PROVIDERS))
        raise ValueError(f"unknown LLM provider {name!r}; expected one of: {valid}")

    api_key = ""
    for env_name in spec.key_env:
        value = (os.getenv(env_name) or "").strip()
        if value:
            api_key = value
            break
    if not api_key:
        env_list = " or ".join(spec.key_env)
        raise ValueError(f"{env_list} is not set in .env or environment variables.")

    chosen_model = (model or os.getenv("MODEL") or spec.default_model).strip()
    if not chosen_model:
        raise ValueError("model name is empty; set MODEL or pass --model")

    return Settings(
        provider=name,
        model=chosen_model,
        api_key=api_key,
        url=spec.base_url + spec.path,
    )


_settings: Settings | None = None


def configure(provider: str | None = None, model: str | None = None) -> Settings:
    """Resolve and validate settings, replacing any previous resolution."""
    global _settings
    _settings = _resolve(provider, model)
    return _settings


def current_settings() -> Settings:
    """Settings for this process, resolved from the environment on first use."""
    if _settings is None:
        return configure()
    return _settings


# Retry and fallback notices are plain prints by default; a front end can
# redirect them (the Textual UI shows them in its own action feed).
_diagnostic_hook: Callable[[str], None] | None = None


def set_diagnostic_hook(hook: Callable[[str], None] | None) -> None:
    """Send retry and fallback notices to ``hook`` instead of stdout."""
    global _diagnostic_hook
    _diagnostic_hook = hook


def _diagnose(text: str) -> None:
    hook = _diagnostic_hook
    if hook is None:
        print(f"    {text}")
    else:
        hook(text)


def _temperature() -> float:
    """Sample a temperature in ``[TEMPERATURE_MIN, TEMPERATURE_MAX)``, 2dp."""
    value = round(rand.uniform(TEMPERATURE_MIN, TEMPERATURE_MAX), 2)
    return min(value, TEMPERATURE_MAX - 0.01)


# --------------------------------------------------------------------- requests


def _headers(settings: Settings) -> dict[str, str]:
    if settings.style == "anthropic":
        return {
            "x-api-key": settings.api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "Content-Type": "application/json",
        }
    return {
        "Authorization": f"Bearer {settings.api_key}",
        "Content-Type": "application/json",
    }


def _openai_body(
    settings: Settings,
    messages: list[dict[str, str]],
    *,
    schema: dict[str, Any] | None,
    max_tokens: int,
    reasoning: bool,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": settings.model,
        "messages": messages,
        "temperature": _temperature(),
        "max_completion_tokens": max_tokens,
    }
    if settings.provider == "openrouter":
        # Reasoning tokens count against max_completion_tokens, so short
        # speech replies disable it to keep the whole budget for content.
        body["reasoning"] = {"enabled": reasoning}
        # Provider routing is an OpenRouter-only extension.
        body["provider"] = {
            "order": ["deepinfra/fp8"],
            "allow_fallbacks": True,
            "require_parameters": True,
            "data_collection": "deny",
            "zdr": True,
        }
    response_format = schemas.response_format_for(schema, settings.provider)
    if response_format is not None:
        body["response_format"] = response_format
    return body


def _anthropic_messages(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """Collapse the history into alternating turns, which the API expects."""
    turns: list[dict[str, str]] = []
    for message in messages:
        role = message.get("role")
        content = (message.get("content") or "").strip()
        if role not in ("user", "assistant") or not content:
            continue
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"] = f"{turns[-1]['content']}\n\n{content}"
        else:
            turns.append({"role": role, "content": content})
    if not turns:
        raise LLMError("no user or assistant messages to send")
    return turns


def _anthropic_body(
    settings: Settings,
    messages: list[dict[str, str]],
    *,
    max_tokens: int,
) -> dict[str, Any]:
    system_chunks = [
        message.get("content", "")
        for message in messages
        if message.get("role") == "system" and message.get("content")
    ]
    body: dict[str, Any] = {
        "model": settings.model,
        "max_tokens": max_tokens,
        "temperature": _temperature(),
        "messages": _anthropic_messages(messages),
    }
    if system_chunks:
        body["system"] = "\n\n".join(system_chunks)
    return body


def _error_detail(response: requests.Response) -> str:
    """Pull the provider's own error text so a bad model name is obvious."""
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip()[:ERROR_DETAIL_LIMIT] or "no response body"
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict):
        message = error.get("message")
        if isinstance(message, str) and message:
            return message[:ERROR_DETAIL_LIMIT]
    if isinstance(error, str) and error:
        return error[:ERROR_DETAIL_LIMIT]
    return json.dumps(payload)[:ERROR_DETAIL_LIMIT]


def _post(settings: Settings, body: dict[str, Any]) -> dict[str, Any]:
    try:
        response = requests.post(
            settings.url,
            headers=_headers(settings),
            json=body,
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise LLMError(f"request failed: {exc}") from exc

    if response.status_code >= 400:
        raise LLMError(
            f"HTTP {response.status_code} from {settings.provider}: "
            f"{_error_detail(response)}"
        )
    try:
        payload = response.json()
    except ValueError as exc:  # non-JSON HTTP body
        raise LLMError("provider returned a non-JSON body") from exc
    if not isinstance(payload, dict):
        raise LLMError(f"malformed provider response: {payload!r}")
    return payload


def _extract_content(payload: dict[str, Any], style: str) -> str:
    if style == "anthropic":
        blocks = payload.get("content")
        if not isinstance(blocks, list):
            raise LLMError(f"malformed provider response: {payload!r}")
        texts = [
            block.get("text", "")
            for block in blocks
            if isinstance(block, dict) and block.get("type", "text") == "text"
        ]
        return "".join(texts)

    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"malformed provider response: {payload!r}") from exc
    return content or ""


def call_model(
    messages: list[dict[str, str]],
    *,
    schema: dict[str, Any] | None = None,
    max_tokens: int = JSON_MAX_TOKENS,
    reasoning: bool = True,
) -> str:
    """Single completion request. Raises on transport or payload problems."""
    settings = current_settings()
    if settings.style == "anthropic":
        body = _anthropic_body(settings, messages, max_tokens=max_tokens)
    else:
        body = _openai_body(
            settings,
            messages,
            schema=schema,
            max_tokens=max_tokens,
            reasoning=reasoning,
        )
    return _extract_content(_post(settings, body), settings.style)


# ---------------------------------------------------------------------- parsing


def extract_json(text: str) -> dict[str, Any] | None:
    """Pull the outermost JSON object out of a model reply, ignoring fences."""
    if not text:
        return None
    candidate = text.strip()
    fenced = _FENCE_PATTERN.search(candidate)
    if fenced:
        candidate = fenced.group(1).strip()
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(candidate[start : end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def request_choice(
    messages: list[dict[str, str]],
    allowed_targets: list[str],
    *,
    label: str,
    schema: dict[str, Any] | None = None,
    max_tokens: int = JSON_MAX_TOKENS,
) -> str:
    """Ask for one legal target. Retries, then falls back to a random legal pick."""
    targets = list(allowed_targets)
    if not targets:
        raise ValueError(f"{label}: no legal targets available")

    response_format = schema or action_schema(targets)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            raw = call_model(messages, schema=response_format, max_tokens=max_tokens)
        except LLMError as exc:
            _diagnose(f"[retry {attempt}/{MAX_ATTEMPTS}] {label}: {exc}")
            continue
        data = extract_json(raw)
        target = (data or {}).get("target")
        if isinstance(target, str) and target in targets:
            return target
        _diagnose(f"[retry {attempt}/{MAX_ATTEMPTS}] {label}: unusable target {target!r}")

    fallback = rand.choice(targets)
    _diagnose(f"[fallback] {label}: choosing {fallback} at random")
    return fallback


def clean_speech(text: str) -> str:
    """Strip fences, name prefixes, and collapsed whitespace from a speech."""
    if not text:
        return ""
    cleaned = _FENCE_PATTERN.sub(lambda match: match.group(1), text)
    cleaned = " ".join(cleaned.split())
    return cleaned.strip().strip('"')


def truncate_words(text: str, limit: int = MAX_SPEECH_WORDS) -> str:
    """Hard-cap a speech at the word limit."""
    words = text.split()
    if len(words) <= limit:
        return text
    return " ".join(words[:limit])


def request_speech(
    messages: list[dict[str, str]],
    *,
    label: str,
    max_words: int = MAX_SPEECH_WORDS,
) -> str:
    """Ask for a plain-text day speech, truncated to the word budget."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            raw = call_model(
                messages, max_tokens=SPEECH_MAX_TOKENS, reasoning=False
            )
        except LLMError as exc:
            _diagnose(f"[retry {attempt}/{MAX_ATTEMPTS}] {label}: {exc}")
            continue
        speech = truncate_words(clean_speech(raw), max_words)
        if speech:
            return speech
        _diagnose(f"[retry {attempt}/{MAX_ATTEMPTS}] {label}: empty reply")

    _diagnose(f"[fallback] {label}: using a placeholder line")
    return FALLBACK_SPEECH
