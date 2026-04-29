"""Redact sensitive content from session data before LLM analysis.

Strips API keys, tokens, credentials, phone numbers, and other PII
so that the summarization LLM never sees real secrets.
"""

from __future__ import annotations

import re
import logging

log = logging.getLogger(__name__)

# Patterns that match common secret formats
_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("api_key", re.compile(r"(?:sk|pk|ak|rk)-[A-Za-z0-9_\-]{20,}", re.ASCII)),
    ("bearer_token", re.compile(r"Bearer\s+[A-Za-z0-9_\-\.]{20,}", re.ASCII)),
    ("api_key_header", re.compile(
        r"(?:api[_-]?key|token|secret|password|authorization|credential)"
        r"\s*[:=]\s*[\"']?([A-Za-z0-9_\-\.]{16,})[\"']?",
        re.IGNORECASE,
    )),
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}", re.ASCII)),
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |DSA )?PRIVATE KEY-----[\s\S]*?-----END (?:RSA |EC |DSA )?PRIVATE KEY-----")),
    ("base64_long", re.compile(r"[A-Za-z0-9+/]{64,}={0,2}")),
    ("phone_cn", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("email", re.compile(r"[a-zA-Z0-9._%+\-]{3,}@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")),
]

# Environment variable names that hold secrets
_SECRET_ENV_VARS = {
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY",
    "GOOGLE_API_KEY", "MISTRAL_API_KEY", "GROQ_API_KEY",
    "MOONSHOT_API_KEY", "GITHUB_TOKEN", "GH_TOKEN",
    "AWS_SECRET_ACCESS_KEY", "AWS_ACCESS_KEY_ID",
    "TELEGRAM_BOT_TOKEN", "DISCORD_BOT_TOKEN",
    "SLACK_BOT_TOKEN", "FEISHU_APP_SECRET",
}

# Path patterns that might contain secrets
_SECRET_PATHS = re.compile(
    r"(?:credentials|secrets|\.env|\.key|\.pem|auth-profiles\.json)",
    re.IGNORECASE,
)


def redact_text(text: str) -> str:
    """Remove sensitive patterns from *text*, replacing them with ``[REDACTED]``.

    This is a best-effort filter. It catches common key formats, tokens,
    phone numbers, and email addresses. It does **not** guarantee perfect
    removal of all PII.
    """
    if not text:
        return text

    result = text

    for name, pattern in _SECRET_PATTERNS:
        if name == "api_key_header":
            # Special: only redact the value part, keep the key name
            result = pattern.sub(
                lambda m: m.group(0).replace(m.group(1), "[REDACTED]") if m.group(1) else "[REDACTED]",
                result,
            )
        elif name == "base64_long":
            # Only redact very long base64 that looks like keys (not code)
            def _redact_b64(m: re.Match[str]) -> str:
                val = m.group(0)
                if len(val) > 128:
                    return "[REDACTED_BASE64]"
                return val
            result = pattern.sub(_redact_b64, result)
        else:
            result = pattern.sub(f"[REDACTED_{name.upper()}]", result)

    return result


def redact_env_values(text: str) -> str:
    """Remove values of known secret environment variables from *text*."""
    import os

    for var in _SECRET_ENV_VARS:
        val = os.environ.get(var)
        if val and len(val) > 8 and val in text:
            text = text.replace(val, f"[REDACTED_{var}]")

    return text


def redact_session_content(text: str) -> str:
    """Full redaction pipeline: env values first, then pattern-based."""
    text = redact_env_values(text)
    text = redact_text(text)
    return text
