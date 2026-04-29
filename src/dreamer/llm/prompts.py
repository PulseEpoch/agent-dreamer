"""Prompt templates for Dreamer's LLM-powered analysis pipeline.

Each static method returns a ``(system, user)`` tuple ready to be passed
to :pymethod:`LLMClient.complete`.  System prompts are written in Chinese
(matching the dominant language of the sessions being analysed), while
JSON keys and structural elements remain in English for interoperability.
"""

from __future__ import annotations

import json
from typing import Any

# ---------------------------------------------------------------------------
# JSON schema snippets (shared across prompts)
# ---------------------------------------------------------------------------

_CATEGORISE_SCHEMA = """\
{
  "facts": [
    {"content": "...", "confidence": 0.0, "source": "openclaw|claude|devin"}
  ],
  "procedures": [
    {"name": "...", "description": "...", "steps": ["..."], "source": "..."}
  ],
  "patterns": [
    {"content": "...", "context": "...", "source": "..."}
  ],
  "tools": [
    {"tool": "...", "insight": "...", "source": "..."}
  ],
  "lessons": [
    {"content": "...", "severity": "info|warning|critical", "source": "..."}
  ]
}"""


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------


class Prompts:
    """Static prompt factories for the Dreamer analysis pipeline."""

    # -- 1. Session categorisation -----------------------------------------

    @staticmethod
    def categorize_sessions(sessions_text: str) -> tuple[str, str]:
        """Return ``(system, user)`` prompts for categorising session content.

        The LLM is asked to extract structured knowledge from raw session
        transcripts and classify each piece into one of five categories.

        Recommended temperature: **0.3** (low, for deterministic extraction).
        """
        system = (
            "你是一个专业的知识提取引擎。你的任务是从编程会话记录中提取有价值的知识，"
            "并将其分类为以下五个类别：\n\n"
            "1. **facts** - 用户偏好、实体信息、事实性知识（如：用户偏好的框架、项目架构决策）\n"
            "2. **procedures** - 可复用的工作流程、分步骤操作指南（如：部署流程、环境搭建步骤）\n"
            "3. **patterns** - 反复出现的模式、反模式、架构决策（如：常用的代码组织方式、设计模式选择）\n"
            "4. **tools** - 工具使用技巧、命令快捷方式、API 使用模式（如：特定 CLI 参数组合、SDK 用法）\n"
            "5. **lessons** - 踩过的坑、学到的教训、调试经验（如：某个 bug 的根因分析、性能优化发现）\n\n"
            "提取规则：\n"
            "- 只提取明确、具体、可复用的知识，忽略琐碎的对话内容\n"
            "- 每条知识必须能脱离原始上下文独立理解\n"
            "- confidence 取值 0.0-1.0，反映你对该知识准确性的把握\n"
            "- source 字段填写会话来源平台（openclaw / claude / devin）\n"
            "- severity 仅用于 lessons 类别：info（一般信息）、warning（需要注意）、critical（重要教训）\n"
            "- 如果某个类别没有可提取的内容，返回空数组\n\n"
            "严格按照以下 JSON schema 返回，不要添加任何额外文字：\n"
            f"{_CATEGORISE_SCHEMA}"
        )
        user = f"以下是需要分析的编程会话记录：\n\n{sessions_text}"
        return system, user

    # -- 2. Dream report generation ----------------------------------------

    @staticmethod
    def generate_dream_report(analysis_json: str, date: str) -> tuple[str, str]:
        """Return ``(system, user)`` prompts for generating a dream report.

        Converts the structured analysis JSON into a human-readable
        Markdown document summarising the day's insights.

        Recommended temperature: **0.5** (moderate, for readable prose).
        """
        system = (
            "你是一个技术写作助手。你的任务是将结构化的知识分析结果转化为一份简洁易读的 Markdown 报告。\n\n"
            "报告要求：\n"
            "- 标题使用日期，格式：# Dream Report - {date}\n"
            "- 按类别分节，每节使用二级标题\n"
            "- 用简洁的要点列表呈现每条知识\n"
            "- 每条要点末尾用括号标注来源平台，如 `(openclaw)`、`(claude)`、`(devin)`，来源取自每条数据的 source 字段\n"
            "- 如果某个类别为空，省略该节\n"
            "- 在报告末尾添加一个「摘要」小节，用 2-3 句话概括当天的主要收获\n"
            "- 保持专业、简洁的技术写作风格\n"
            "- 直接输出 Markdown，不要包裹在代码块中"
        )
        user = (
            f"日期：{date}\n\n"
            f"以下是今天的知识分析结果（JSON）：\n\n{analysis_json}"
        )
        return system, user

    # -- 3. Skill file generation ------------------------------------------

    @staticmethod
    def generate_skill(procedure: dict[str, Any]) -> tuple[str, str]:
        """Return ``(system, user)`` prompts for generating a SKILL.md file.

        Transforms a single procedure entry into a self-contained
        Markdown skill document.

        Recommended temperature: **0.3**.
        """
        system = (
            "你是一个技术文档生成器。你的任务是将一个工作流程（procedure）转化为一份标准的 SKILL.md 文件。\n\n"
            "文件格式要求：\n"
            "- 一级标题：流程名称\n"
            "- 「概述」小节：简要描述该流程的目的和适用场景\n"
            "- 「前置条件」小节：列出执行该流程前需要满足的条件（如有）\n"
            "- 「步骤」小节：编号列表，每步包含具体操作说明\n"
            "- 「注意事项」小节：关键提示、常见陷阱（如有）\n"
            "- 如果步骤中涉及命令或代码，使用代码块标注\n"
            "- 直接输出 Markdown，不要包裹在代码块中"
        )
        user = (
            "请根据以下 procedure 生成 SKILL.md：\n\n"
            f"{json.dumps(procedure, ensure_ascii=False, indent=2)}"
        )
        return system, user

    # -- 4. Memory merging -------------------------------------------------

    @staticmethod
    def merge_memory(
        existing_memory: str,
        new_facts: list[dict[str, Any]],
    ) -> tuple[str, str]:
        """Return ``(system, user)`` prompts for merging facts into MEMORY.md.

        The LLM is asked to integrate new facts into an existing memory
        document, deduplicating and resolving conflicts.

        Recommended temperature: **0.3**.
        """
        system = (
            "你是一个知识库维护助手。你的任务是将新提取的知识条目合并到现有的 MEMORY.md 文件中。\n\n"
            "合并规则：\n"
            "- 如果新条目与现有内容语义重复，保留信息更完整的版本\n"
            "- 如果新条目与现有内容冲突，以新条目为准并标注更新日期\n"
            "- 按主题对条目进行分组，使用二级标题分节\n"
            "- 每条知识使用要点列表格式\n"
            "- 保持文档结构整洁，避免冗余\n"
            "- 如果现有内容为空，直接根据新条目创建文档结构\n"
            "- 直接输出完整的 MEMORY.md 内容，不要包裹在代码块中"
        )
        facts_json = json.dumps(new_facts, ensure_ascii=False, indent=2)
        user = (
            "现有 MEMORY.md 内容：\n\n"
            f"{existing_memory if existing_memory.strip() else '（空文件）'}\n\n"
            "---\n\n"
            f"需要合并的新知识条目：\n\n{facts_json}"
        )
        return system, user
