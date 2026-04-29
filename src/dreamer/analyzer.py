"""Session analyzer: orchestrates the collection-redaction-LLM-write pipeline.

This is the core brain of the Dreamer. It takes collected sessions, feeds
them through the LLM for categorization, and returns structured analysis
results ready for the writers.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from .collectors.base import SessionData
from .llm.client import LLMClient
from .llm.prompts import Prompts
from .redactor import redact_session_content

log = logging.getLogger(__name__)


class AnalysisResult:
    """Structured output from the analyzer."""

    def __init__(self) -> None:
        self.facts: list[dict[str, Any]] = []
        self.procedures: list[dict[str, Any]] = []
        self.patterns: list[dict[str, Any]] = []
        self.tools: list[dict[str, Any]] = []
        self.lessons: list[dict[str, Any]] = []
        self.report: str = ""
        self.sessions_analyzed: int = 0
        self.sources_summary: dict[str, int] = {}
        self.errors: list[str] = []

    def to_dict(self) -> dict[str, Any]:
        return {
            "facts": self.facts,
            "procedures": self.procedures,
            "patterns": self.patterns,
            "tools": self.tools,
            "lessons": self.lessons,
            "report": self.report,
            "sessions_analyzed": self.sessions_analyzed,
            "sources_summary": self.sources_summary,
        }

    def is_empty(self) -> bool:
        return not any([self.facts, self.procedures, self.patterns, self.tools, self.lessons])


def _sessions_to_text(sessions: list[SessionData], max_chars: int = 8000) -> str:
    """Convert session data to a compact text representation for the LLM."""
    parts: list[str] = []

    for sess in sessions:
        header = f"=== Session [{sess.source}] {sess.session_id[:12]}"
        if sess.project:
            header += f" project={sess.project}"
        if sess.model:
            header += f" model={sess.model}"
        header += " ==="
        parts.append(header)

        char_budget = max_chars // max(len(sessions), 1)
        msg_text = ""
        for msg in sess.messages:
            role_tag = msg.role.upper()
            line = f"[{role_tag}]"
            if msg.tool_name:
                line += f" ({msg.tool_name})"
            line += f" {msg.content}"
            msg_text += line + "\n"
            if len(msg_text) > char_budget:
                msg_text += "... [truncated]\n"
                break

        parts.append(msg_text.strip())
        parts.append("")

    combined = "\n".join(parts)
    # Final safety truncation
    if len(combined) > max_chars * len(sessions):
        combined = combined[: max_chars * len(sessions)] + "\n... [truncated]"
    return combined


async def analyze_sessions(
    sessions: list[SessionData],
    llm: LLMClient,
    max_tokens_per_session: int = 8000,
    batch_size: int = 10,
) -> AnalysisResult:
    """Analyze a batch of sessions and return structured knowledge.

    Steps:
    1. Redact sensitive content from all messages
    2. Convert sessions to text
    3. Call LLM for categorization
    4. Parse the structured output
    5. Generate a dream report
    """
    result = AnalysisResult()
    result.sessions_analyzed = len(sessions)

    if not sessions:
        log.info("No sessions to analyze")
        return result

    # Count by source
    for sess in sessions:
        result.sources_summary[sess.source] = result.sources_summary.get(sess.source, 0) + 1

    # Redact all message content
    for sess in sessions:
        for msg in sess.messages:
            msg.content = redact_session_content(msg.content)

    # Process in batches
    for i in range(0, len(sessions), batch_size):
        batch = sessions[i : i + batch_size]
        batch_text = _sessions_to_text(batch, max_chars=max_tokens_per_session)

        log.info(
            "Analyzing batch %d/%d (%d sessions, %d chars)",
            i // batch_size + 1,
            (len(sessions) + batch_size - 1) // batch_size,
            len(batch),
            len(batch_text),
        )

        # Step 1: Categorize
        try:
            system, user = Prompts.categorize_sessions(batch_text)
            resp = await llm.complete(system, user, max_tokens=4096, temperature=0.3)
            parsed = _parse_analysis_json(resp.content)
            _merge_into_result(result, parsed)
        except Exception as exc:
            err = f"Categorization failed for batch {i // batch_size + 1}: {exc}"
            log.error(err)
            result.errors.append(err)

    # Step 2: Generate dream report
    if not result.is_empty():
        try:
            analysis_json = json.dumps(result.to_dict(), ensure_ascii=False, indent=2)
            from .localtime import now as local_now
            date_str = local_now().strftime("%Y-%m-%d")
            system, user = Prompts.generate_dream_report(analysis_json, date_str)
            resp = await llm.complete(system, user, max_tokens=2048, temperature=0.5)
            result.report = resp.content
        except Exception as exc:
            err = f"Dream report generation failed: {exc}"
            log.error(err)
            result.errors.append(err)

    return result


def _parse_analysis_json(text: str) -> dict[str, Any]:
    """Extract JSON from the LLM response, tolerating markdown fences."""
    # Strip markdown code fences if present
    cleaned = text.strip()
    if cleaned.startswith("```"):
        # Remove opening fence
        first_newline = cleaned.index("\n") if "\n" in cleaned else len(cleaned)
        cleaned = cleaned[first_newline + 1 :]
        # Remove closing fence
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3]

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as exc:
        log.warning("Failed to parse analysis JSON: %s", exc)
        # Try to find JSON object in the text
        start = cleaned.find("{")
        end = cleaned.rfind("}") + 1
        if start >= 0 and end > start:
            try:
                return json.loads(cleaned[start:end])
            except json.JSONDecodeError:
                pass
        log.error("Could not extract valid JSON from LLM response")
        return {}


def _merge_into_result(result: AnalysisResult, parsed: dict[str, Any]) -> None:
    """Merge parsed analysis JSON into the result object."""
    for key in ("facts", "procedures", "patterns", "tools", "lessons"):
        items = parsed.get(key, [])
        if isinstance(items, list):
            getattr(result, key).extend(items)
