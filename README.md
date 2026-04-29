# Dreamer - Self-Evolution Daemon

Background daemon that reads session transcripts from **OpenClaw**, **Claude Code**, and **Devin**, distills knowledge using an LLM, and writes consolidated outputs to memory files, skills, and rules.

## Quick Start

```bash
cd /Volumes/data/project/dreamer

# One-shot run (for testing)
uv run dreamer --once

# Start daemon (runs on cron schedule)
uv run dreamer --daemon

# Check status
uv run dreamer --status
```

## Configuration

Copy and edit `config.yaml`:

```bash
cp config.example.yaml config.yaml
# Edit to taste
```

By default, the dreamer reads LLM provider/model/API keys from `~/.openclaw/openclaw.json`.

## Install as macOS LaunchAgent

```bash
cp launchd/com.dreamer.agent.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.dreamer.agent.plist
```

## Data Sources

| Source | Location | Format |
|--------|----------|--------|
| OpenClaw | `~/.openclaw/agents/*/sessions/*.jsonl` | JSONL transcripts |
| Claude Code | `~/.claude/projects/*/*.jsonl` | JSONL transcripts |
| Devin | `~/.local/share/devin/cli/sessions.db` | SQLite |

## Outputs

- `~/.openclaw/workspace/memory/dreams/YYYY-MM-DD.md` - Dream reports
- `~/.openclaw/workspace/skills/*/SKILL.md` - Auto-generated skills
- `~/.openclaw/workspace/DREAMS.md` - Appended dream diary
- `~/.config/devin/skills/*/SKILL.md` - Devin-format skills
