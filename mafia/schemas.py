"""Strict JSON schemas used for structured model output."""

from __future__ import annotations

from typing import Any

# Providers that enforce a JSON schema server-side. Anthropic has no stable
# equivalent, so its replies are validated in code instead.
_SCHEMA_PROVIDERS = frozenset({"openrouter", "openai"})


def supports_json_schema(provider: str) -> bool:
    """True when the provider can constrain output to a JSON schema."""
    return provider in _SCHEMA_PROVIDERS


def response_format_for(
    schema: dict[str, Any] | None,
    provider: str,
) -> dict[str, Any] | None:
    """Return the ``response_format`` payload to send, or None to omit it.

    Omitting it is not an error: ``llm.request_choice`` still retries and then
    falls back to a random legal target, so an illegal name cannot leak through.
    """
    if schema is None or not supports_json_schema(provider):
        return None
    return schema


def _target_choice_schema(
    allowed_targets: list[str],
    *,
    schema_name: str,
    target_description: str,
) -> dict[str, Any]:
    targets = list(allowed_targets)
    if not targets:
        raise ValueError("allowed_targets must contain at least one player name")
    return {
        "type": "json_schema",
        "json_schema": {
            "name": schema_name,
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "reasoning": {
                        "type": "string",
                        "description": "Private one-sentence tactical thought behind this choice.",
                    },
                    "target": {
                        "type": "string",
                        "enum": targets,
                        "description": target_description,
                    },
                },
                "required": ["reasoning", "target"],
                "additionalProperties": False,
            },
        },
    }


def action_schema(allowed_targets: list[str]) -> dict[str, Any]:
    """Night action: kill, investigate, or protect one legal player."""
    return _target_choice_schema(
        allowed_targets,
        schema_name="player_action",
        target_description="The player this action is applied to.",
    )


def vote_schema(allowed_targets: list[str]) -> dict[str, Any]:
    """Day vote: eliminate one legal player."""
    return _target_choice_schema(
        allowed_targets,
        schema_name="player_vote",
        target_description="The player this vote eliminates.",
    )
