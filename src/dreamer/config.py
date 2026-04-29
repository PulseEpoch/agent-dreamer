"""Configuration loading for the Dreamer project.

Loads and validates configuration from YAML files with sensible defaults,
supporting nested Pydantic v2 models for schedule, sources, LLM, outputs,
and processing settings.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Config models
# ---------------------------------------------------------------------------


class ScheduleConfig(BaseModel):
    """Cron-based schedule configuration."""

    cron: str = "0 3 * * *"
    timezone: str = "Asia/Shanghai"


class OpenClawSourceConfig(BaseModel):
    """Source paths for OpenClaw session data."""

    enabled: bool = True
    sessions_dir: str = "~/.openclaw/agents"
    workspace_dir: str = "~/.openclaw/workspace"


class ClaudeSourceConfig(BaseModel):
    """Source paths for Claude session data."""

    enabled: bool = True
    projects_dir: str = "~/.claude/projects"
    history_file: str = "~/.claude/history.jsonl"


class DevinSourceConfig(BaseModel):
    """Source paths for Devin session data."""

    enabled: bool = True
    sessions_db: str = "~/.local/share/devin/cli/sessions.db"


class SourcesConfig(BaseModel):
    """Aggregate source configuration."""

    openclaw: OpenClawSourceConfig = Field(default_factory=OpenClawSourceConfig)
    claude: ClaudeSourceConfig = Field(default_factory=ClaudeSourceConfig)
    devin: DevinSourceConfig = Field(default_factory=DevinSourceConfig)


class LLMConfig(BaseModel):
    """LLM provider configuration.

    By default the provider/model/key are read from the OpenClaw config
    (``config_from="openclaw"``).  Set explicit overrides to bypass that.
    """

    config_from: str = "openclaw"
    provider: str | None = None
    model: str | None = None
    api_key_env: str | None = None


class OutputsConfig(BaseModel):
    """Paths where Dreamer writes its artefacts."""

    openclaw_memory: str = "~/.openclaw/workspace/memory"
    openclaw_skills: str = "~/.openclaw/workspace/skills"
    openclaw_dreams: str = "~/.openclaw/workspace/DREAMS.md"
    devin_skills: str = "~/.config/devin/skills"
    claude_memory: str = "~/.claude/memory"
    reports_dir: str = "~/.openclaw/dreamer/reports"


class ProcessingConfig(BaseModel):
    """Knobs that control how sessions are processed."""

    max_session_age_days: int = 7
    max_tokens_per_session: int = 8000
    batch_size: int = 10


class DreamerConfig(BaseModel):
    """Top-level Dreamer configuration."""

    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    sources: SourcesConfig = Field(default_factory=SourcesConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    outputs: OutputsConfig = Field(default_factory=OutputsConfig)
    processing: ProcessingConfig = Field(default_factory=ProcessingConfig)
    state_file: str = "~/.openclaw/dreamer/state.json"
    log_file: str = "~/.openclaw/dreamer/dreamer.log"


# ---------------------------------------------------------------------------
# Path expansion helper
# ---------------------------------------------------------------------------

_PATH_FIELDS_BY_MODEL: dict[type[BaseModel], list[str]] = {
    OpenClawSourceConfig: ["sessions_dir", "workspace_dir"],
    ClaudeSourceConfig: ["projects_dir", "history_file"],
    DevinSourceConfig: ["sessions_db"],
    OutputsConfig: [
        "openclaw_memory",
        "openclaw_skills",
        "openclaw_dreams",
        "devin_skills",
        "claude_memory",
        "reports_dir",
    ],
}


def _expand_paths(config: DreamerConfig) -> DreamerConfig:
    """Return a copy of *config* with ``~`` expanded in all path fields."""

    updates: dict[str, Any] = {}

    # Top-level path fields
    updates["state_file"] = str(Path(config.state_file).expanduser())
    updates["log_file"] = str(Path(config.log_file).expanduser())

    # Nested models that carry path fields
    for model_field, sub in [
        ("sources", config.sources),
        ("outputs", config.outputs),
    ]:
        if model_field == "sources":
            source_updates: dict[str, Any] = {}
            for source_name in ("openclaw", "claude", "devin"):
                source_model = getattr(sub, source_name)
                path_fields = _PATH_FIELDS_BY_MODEL.get(type(source_model), [])
                field_updates = {
                    f: str(Path(getattr(source_model, f)).expanduser())
                    for f in path_fields
                }
                source_updates[source_name] = source_model.model_copy(
                    update=field_updates
                )
            updates[model_field] = sub.model_copy(update=source_updates)
        else:
            path_fields = _PATH_FIELDS_BY_MODEL.get(type(sub), [])
            field_updates = {
                f: str(Path(getattr(sub, f)).expanduser()) for f in path_fields
            }
            updates[model_field] = sub.model_copy(update=field_updates)

    return config.model_copy(update=updates)


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

_SEARCH_PATHS = [
    "./config.yaml",
    "~/.config/dreamer/config.yaml",
    "~/.openclaw/dreamer.yaml",
]


def resolve_config_path(path: str | None = None) -> str | None:
    """Find the first existing config file path, or None."""
    candidates: list[str] = []
    if path is not None:
        candidates.append(path)
    candidates.extend(_SEARCH_PATHS)
    for candidate in candidates:
        resolved = Path(candidate).expanduser()
        if resolved.is_file():
            return str(resolved)
    return None


def save_config(data: dict[str, Any], path: str) -> None:
    """Write a raw config dict to a YAML file."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w") as fh:
        yaml.dump(data, fh, default_flow_style=False, allow_unicode=True, sort_keys=False)


def load_config(path: str | None = None) -> DreamerConfig:
    """Load the Dreamer configuration from a YAML file.

    Resolution order:

    1. Explicit *path* argument.
    2. ``./config.yaml``
    3. ``~/.config/dreamer/config.yaml``
    4. ``~/.openclaw/dreamer.yaml``

    If no file is found the built-in defaults are used.

    Parameters
    ----------
    path:
        Optional explicit path to a YAML configuration file.

    Returns
    -------
    DreamerConfig
        Validated configuration with all ``~`` paths expanded.
    """

    candidates: list[str] = []
    if path is not None:
        candidates.append(path)
    candidates.extend(_SEARCH_PATHS)

    config_data: dict[str, Any] = {}
    for candidate in candidates:
        resolved = Path(candidate).expanduser()
        if resolved.is_file():
            with open(resolved) as fh:
                config_data = yaml.safe_load(fh) or {}
            break

    config = DreamerConfig.model_validate(config_data)
    return _expand_paths(config)


# ---------------------------------------------------------------------------
# OpenClaw LLM config loader
# ---------------------------------------------------------------------------

_API_KEY_ENV_VARS = [
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "DEEPSEEK_API_KEY",
    "GOOGLE_API_KEY",
    "MISTRAL_API_KEY",
    "GROQ_API_KEY",
]


def load_openclaw_llm_config(
    openclaw_config_path: str = "~/.openclaw/openclaw.json",
) -> tuple[str, str, dict[str, str]]:
    """Read provider, model and credentials from the OpenClaw configuration.

    The ``openclaw.json`` file is expected to contain::

        {
            "agents": {
                "defaults": {
                    "model": "provider/model-name"
                }
            }
        }

    Credentials are gathered from well-known environment variables
    (``OPENAI_API_KEY``, ``ANTHROPIC_API_KEY``, …) **and** from files
    located under ``~/.openclaw/credentials/``.

    Parameters
    ----------
    openclaw_config_path:
        Path to the OpenClaw JSON config file.

    Returns
    -------
    tuple[str, str, dict[str, str]]
        A 3-tuple of ``(provider, model, credentials)`` where *credentials*
        maps environment-variable-style key names to their values.

    Raises
    ------
    FileNotFoundError
        If *openclaw_config_path* does not exist.
    ValueError
        If the model string is not in ``"provider/model"`` format.
    """

    config_path = Path(openclaw_config_path).expanduser()
    with open(config_path) as fh:
        data: dict[str, Any] = json.load(fh)

    model_raw = data["agents"]["defaults"]["model"]

    # model can be a plain string "provider/model" or an object
    # {"primary": "provider/model", "fallbacks": [...]}
    if isinstance(model_raw, dict):
        model_string = model_raw.get("primary", "")
    else:
        model_string = str(model_raw)

    if "/" not in model_string:
        raise ValueError(
            f"Expected 'provider/model' format, got {model_string!r}"
        )
    provider, model = model_string.split("/", maxsplit=1)

    # Collect credentials from environment variables
    credentials: dict[str, str] = {}
    for env_var in _API_KEY_ENV_VARS:
        value = os.environ.get(env_var)
        if value:
            credentials[env_var] = value

    # Collect credentials from ~/.openclaw/credentials/ directory
    creds_dir = Path("~/.openclaw/credentials").expanduser()
    if creds_dir.is_dir():
        for cred_file in sorted(creds_dir.iterdir()):
            if cred_file.is_file():
                key_name = cred_file.name.upper().replace("-", "_")
                credentials[key_name] = cred_file.read_text().strip()

    return provider, model, credentials
