"""AI provider abstraction (Phase 11).

Features ask for structured output against a JSON schema and get a dict back; they never import a
vendor SDK. Today there is one provider, Claude (Anthropic API). Adding another means one class with
`structured()` and an entry in PROVIDERS.

Settings (client value -> all-clients value -> .env): AI_PROVIDER, ANTHROPIC_API_KEY and the model
key the feature names (INTAKE_MODEL, INVESTIGATION_MODEL).
"""

import json
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field

import anthropic

from app.core.config import get_settings

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AIError(Exception):
    """A user-facing reason the AI call produced nothing. `code`: refusal, max_tokens, config, api, invalid."""

    def __init__(self, message: str, status: int = 502, code: str = "api"):
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass
class AIResult:
    data: dict
    model: str
    provider: str
    usage: dict = field(default_factory=dict)


class AIProvider(ABC):
    name: str = ""

    @abstractmethod
    def structured(self, *, system: str, prompt: str, schema: dict, effort: str = "medium",
                   max_tokens: int = 16000) -> AIResult:
        """One request; the reply must validate against `schema`. Raises AIError."""


class ClaudeProvider(AIProvider):
    """Claude through the official SDK: structured outputs (strict JSON schema) and server-side refusal
    fallback (`fallbacks: "default"`), so a declined request is retried on Anthropic's recommended model."""

    name = "claude"

    def __init__(self, api_key: str = "", model: str = "", client_factory: Callable[[], anthropic.Anthropic] | None = None):
        self.api_key = api_key
        self.model = model or get_settings().investigation_model
        self.client_factory = client_factory

    def _client(self) -> anthropic.Anthropic:
        if self.client_factory:
            return self.client_factory()
        # No key configured anywhere: the SDK resolves ANTHROPIC_API_KEY / auth token / `ant` profile itself.
        return anthropic.Anthropic(api_key=self.api_key) if self.api_key else anthropic.Anthropic()

    def structured(self, *, system: str, prompt: str, schema: dict, effort: str = "medium",
                   max_tokens: int = 16000) -> AIResult:
        try:
            response = self._client().beta.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                betas=[FALLBACK_BETA],
                fallbacks="default",
                output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
                system=system,
                messages=[{"role": "user", "content": prompt}],
            )
        except anthropic.AuthenticationError:
            raise AIError("Claude isn't configured: set the Anthropic API key in Settings (all clients) "
                          "or on the client's page.", 503, "config") from None
        except anthropic.PermissionDeniedError:
            raise AIError("The Anthropic API key isn't allowed to use this model.", 503, "config") from None
        except anthropic.RateLimitError:
            raise AIError("Claude is rate-limited right now. Try again in a minute.", 503) from None
        except anthropic.BadRequestError as exc:
            raise AIError(f"Claude rejected the request: {exc.message}", 502) from None
        except anthropic.APIStatusError as exc:
            raise AIError(f"The Anthropic API returned an error ({exc.status_code}). Try again later.", 502) from None
        except anthropic.APIConnectionError:
            raise AIError("Couldn't reach the Anthropic API from the Launchpad host.", 503) from None

        if response.stop_reason == "refusal":
            raise AIError("Claude declined this request.", 422, "refusal")
        if response.stop_reason == "max_tokens":
            raise AIError("The request was too long to finish in one go.", 422, "max_tokens")
        text = next((b.text for b in response.content if getattr(b, "type", None) == "text"), None)
        if not text:
            raise AIError("Claude returned no result. Try again.", 502, "invalid")
        try:
            data = json.loads(text)
        except ValueError:
            raise AIError("Claude's reply wasn't valid JSON. Try again.", 502, "invalid") from None
        usage = getattr(response, "usage", None)
        return AIResult(
            data=data, model=getattr(response, "model", "") or self.model, provider=self.name,
            usage={"input_tokens": getattr(usage, "input_tokens", None), "output_tokens": getattr(usage, "output_tokens", None)}
            if usage is not None else {},
        )


PROVIDERS: dict[str, type[AIProvider]] = {"claude": ClaudeProvider}


def provider_for(db, client_id: uuid.UUID | None, purpose: str, model_key: str = "INVESTIGATION_MODEL") -> AIProvider:
    """The configured provider for this client, with its key and model resolved (key reads are audited)."""
    from app.services import integrations  # noqa: PLC0415 — integrations imports models; keep this module light

    name = (integrations.value(db, "AI_PROVIDER", client_id) or "claude").strip().lower()
    if name not in PROVIDERS:
        raise AIError(f"Unknown AI provider {name!r}. Supported: {', '.join(PROVIDERS)}", 503, "config")
    key = integrations.value(db, "ANTHROPIC_API_KEY", client_id, purpose=purpose)
    model = integrations.value(db, model_key, client_id)
    return PROVIDERS[name](api_key=key, model=model)
