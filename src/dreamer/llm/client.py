"""Unified LLM client supporting OpenAI-compatible and Anthropic APIs.

Reads provider/model/key configuration from the OpenClaw config file
(``~/.openclaw/openclaw.json``) by default, falling back to explicit
constructor arguments.  Any provider that exposes an OpenAI-compatible
``/chat/completions`` endpoint (DeepSeek, Moonshot, OpenRouter, etc.)
is handled transparently via the ``openai`` SDK.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Response model
# ---------------------------------------------------------------------------


@dataclass
class LLMResponse:
    """Structured response from an LLM completion request."""

    content: str
    model: str
    usage: dict[str, int] | None = None


# ---------------------------------------------------------------------------
# Provider -> base-URL mapping for OpenAI-compatible services
# ---------------------------------------------------------------------------

_OPENAI_COMPATIBLE_URLS: dict[str, str | None] = {
    "openai": None,  # SDK default
    "deepseek": "https://api.deepseek.com",
    "moonshot": "https://api.moonshot.cn/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}

# Provider -> environment variable name for API keys
_KEY_ENV_MAP: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "google": "GOOGLE_API_KEY",
    "moonshot": "MOONSHOT_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


class LLMClient:
    """Unified LLM client supporting OpenAI-compatible and Anthropic APIs.

    When instantiated without explicit parameters the client reads the
    default model reference from ``~/.openclaw/openclaw.json`` and resolves
    the API key from environment variables / credential files.

    Parameters
    ----------
    provider:
        LLM provider name (``"openai"``, ``"anthropic"``, ``"deepseek"``, …).
    model:
        Model identifier understood by the provider.
    api_key:
        API key.  Resolved automatically when omitted.
    base_url:
        Override the base URL for OpenAI-compatible providers.
    """

    def __init__(
        self,
        provider: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> None:
        if provider and model:
            self.provider = provider
            self.model = model
            self.api_key = api_key or self._find_api_key(provider)
            self.base_url = base_url or self._get_base_url(provider)
        else:
            # Auto-detect from OpenClaw config
            resolved_provider, resolved_model, resolved_key = (
                self._resolve_from_openclaw()
            )
            self.provider = provider or resolved_provider
            self.model = model or resolved_model
            self.api_key = api_key or resolved_key or self._find_api_key(self.provider)
            self.base_url = base_url or self._get_base_url(self.provider)

        log.info(
            "LLMClient initialised: provider=%s model=%s base_url=%s",
            self.provider,
            self.model,
            self.base_url or "(default)",
        )

    # ------------------------------------------------------------------
    # Config resolution helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_from_openclaw() -> tuple[str, str, str | None]:
        """Read provider, model, API key from the OpenClaw config file.

        Returns
        -------
        tuple[str, str, str | None]
            ``(provider, model, api_key)`` extracted from the config.

        Raises
        ------
        RuntimeError
            If the config file cannot be found or parsed.
        """
        config_path = Path("~/.openclaw/openclaw.json").expanduser()
        if not config_path.exists():
            raise RuntimeError(
                f"No LLM config: {config_path} not found. "
                "Pass provider/model explicitly or create the OpenClaw config."
            )

        try:
            config = json.loads(config_path.read_text())
        except (json.JSONDecodeError, OSError) as exc:
            raise RuntimeError(f"Failed to read OpenClaw config: {exc}") from exc

        model_raw = config.get("agents", {}).get("defaults", {}).get("model", "")
        if not model_raw:
            raise RuntimeError(
                "OpenClaw config does not contain agents.defaults.model"
            )

        # model can be a plain string "provider/model" or an object
        # {"primary": "provider/model", "fallbacks": [...]}
        if isinstance(model_raw, dict):
            model_ref = model_raw.get("primary", "")
        else:
            model_ref = str(model_raw)

        if "/" in model_ref:
            provider, model = model_ref.split("/", maxsplit=1)
        else:
            provider, model = "openai", model_ref

        api_key = LLMClient._find_api_key(provider)
        log.debug(
            "Resolved from OpenClaw config: provider=%s model=%s key=%s",
            provider,
            model,
            "***" if api_key else "(none)",
        )
        return provider, model, api_key

    @staticmethod
    def _find_api_key(provider: str) -> str | None:
        """Locate an API key from environment variables or credential files.

        Resolution order:

        1. Well-known environment variable (``<PROVIDER>_API_KEY``).
        2. JSON credential file at ``~/.openclaw/credentials/<provider>.json``
           containing an ``apiKey``, ``api_key``, or ``key`` field.
        """
        env_var = _KEY_ENV_MAP.get(provider, f"{provider.upper()}_API_KEY")
        key = os.environ.get(env_var)
        if key:
            return key

        cred_path = Path(f"~/.openclaw/credentials/{provider}.json").expanduser()
        if cred_path.exists():
            try:
                creds = json.loads(cred_path.read_text())
                return (
                    creds.get("apiKey")
                    or creds.get("api_key")
                    or creds.get("key")
                )
            except (json.JSONDecodeError, OSError) as exc:
                log.warning("Failed to read credential file %s: %s", cred_path, exc)

        # Try OpenClaw auth-profiles.json (keys stored as provider:default)
        for agent_dir in ("main",):
            auth_path = Path(
                f"~/.openclaw/agents/{agent_dir}/agent/auth-profiles.json"
            ).expanduser()
            if auth_path.exists():
                try:
                    data = json.loads(auth_path.read_text())
                    profiles = data.get("profiles", {})
                    profile = profiles.get(f"{provider}:default", {})
                    key = profile.get("key")
                    if key:
                        return key
                except (json.JSONDecodeError, OSError) as exc:
                    log.warning(
                        "Failed to read auth-profiles %s: %s", auth_path, exc
                    )

        return None

    @staticmethod
    def _get_base_url(provider: str) -> str | None:
        """Return the base URL for an OpenAI-compatible provider.

        Checks OpenClaw's ``models.providers.<provider>.baseUrl`` first,
        then falls back to the built-in mapping.
        """
        # Check OpenClaw config for provider-specific baseUrl
        config_path = Path("~/.openclaw/openclaw.json").expanduser()
        if config_path.exists():
            try:
                config = json.loads(config_path.read_text())
                base_url = (
                    config.get("models", {})
                    .get("providers", {})
                    .get(provider, {})
                    .get("baseUrl")
                )
                if base_url:
                    return base_url
            except (json.JSONDecodeError, OSError):
                pass
        return _OPENAI_COMPATIBLE_URLS.get(provider)

    # ------------------------------------------------------------------
    # Completion
    # ------------------------------------------------------------------

    async def complete(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int = 4096,
        temperature: float = 0.3,
    ) -> LLMResponse:
        """Send a chat-completion request and return the response.

        Parameters
        ----------
        system:
            The system prompt.
        user:
            The user prompt.
        max_tokens:
            Maximum tokens to generate.
        temperature:
            Sampling temperature.

        Returns
        -------
        LLMResponse
            The model's reply together with usage metadata.

        Raises
        ------
        RuntimeError
            If the underlying API call fails after logging the error.
        """
        log.info(
            "LLM request: provider=%s model=%s system_len=%d user_len=%d "
            "max_tokens=%d temperature=%.2f",
            self.provider,
            self.model,
            len(system),
            len(user),
            max_tokens,
            temperature,
        )
        t0 = time.monotonic()

        try:
            if self.provider == "anthropic":
                response = await self._complete_anthropic(
                    system, user, max_tokens, temperature
                )
            else:
                response = await self._complete_openai(
                    system, user, max_tokens, temperature
                )
        except Exception as exc:
            elapsed = time.monotonic() - t0
            log.error(
                "LLM request failed after %.2fs: %s: %s",
                elapsed,
                type(exc).__name__,
                exc,
            )
            raise RuntimeError(
                f"LLM completion failed ({self.provider}/{self.model}): {exc}"
            ) from exc

        elapsed = time.monotonic() - t0
        log.info(
            "LLM response: model=%s tokens=%s elapsed=%.2fs",
            response.model,
            response.usage,
            elapsed,
        )
        return response

    # ------------------------------------------------------------------
    # Provider-specific implementations
    # ------------------------------------------------------------------

    async def _complete_openai(
        self,
        system: str,
        user: str,
        max_tokens: int,
        temperature: float,
    ) -> LLMResponse:
        """Call an OpenAI-compatible chat-completions endpoint."""
        from openai import AsyncOpenAI

        client = AsyncOpenAI(api_key=self.api_key, base_url=self.base_url)
        resp = await client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=max_tokens,
            temperature=temperature,
        )
        choice = resp.choices[0]
        usage = None
        if resp.usage:
            usage = {
                "input": resp.usage.prompt_tokens,
                "output": resp.usage.completion_tokens,
            }
        return LLMResponse(
            content=choice.message.content or "",
            model=resp.model,
            usage=usage,
        )

    async def _complete_anthropic(
        self,
        system: str,
        user: str,
        max_tokens: int,
        temperature: float,
    ) -> LLMResponse:
        """Call the Anthropic messages endpoint."""
        import anthropic

        client = anthropic.AsyncAnthropic(api_key=self.api_key)
        resp = await client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            temperature=temperature,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        content = resp.content[0].text if resp.content else ""
        usage = None
        if resp.usage:
            usage = {
                "input": resp.usage.input_tokens,
                "output": resp.usage.output_tokens,
            }
        return LLMResponse(
            content=content,
            model=resp.model,
            usage=usage,
        )
