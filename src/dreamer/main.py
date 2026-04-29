"""Dreamer main entry point.

Usage:
    dreamer once   [--verbose]        # Run a single dream sweep
    dreamer daemon [--verbose]        # Start the cron daemon
    dreamer status                    # Show current state
    dreamer install                   # Install launchd service
    dreamer uninstall                 # Remove launchd service
    dreamer start                     # Start (load) the launchd service
    dreamer stop                      # Stop (unload) the launchd service
    dreamer config get <key>          # Read a config value
    dreamer config set <key> <value>  # Write a config value
    dreamer config show               # Dump full config as JSON

    --config PATH   # Use a specific config file (global option)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import platform
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from .config import DreamerConfig, load_config, save_config, resolve_config_path

console = Console()
log = logging.getLogger("dreamer")

# launchd service label
LAUNCHD_LABEL = "com.dreamer.agent"


# ---------------------------------------------------------------------------
# Core dream pipeline
# ---------------------------------------------------------------------------


async def run_dream_sweep(config: DreamerConfig) -> dict:
    """Execute a single dream sweep: collect -> analyze -> write.

    Returns a summary dict suitable for logging / state recording.
    """
    from . import localtime
    from .analyzer import analyze_sessions
    from .collectors import ClaudeCollector, DevinCollector, OpenClawCollector
    from .llm.client import LLMClient
    from .state import RunRecord, StateManager
    from .writers import DreamDiaryWriter, MemoryWriter, ReportWriter, SkillWriter

    localtime.configure(config.schedule.timezone)
    start_time = time.monotonic()
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=config.processing.max_session_age_days)

    state = StateManager(config.state_file)
    files_written: list[str] = []
    errors: list[str] = []

    # --- Collect ---
    all_sessions = []

    if config.sources.openclaw.enabled:
        try:
            collector = OpenClawCollector(config.sources.openclaw.sessions_dir)
            sessions = collector.collect(since=since)
            # Filter out already-processed sessions
            new_sessions = [s for s in sessions if not state.is_processed(s.session_id)]
            log.info("OpenClaw: %d sessions (%d new)", len(sessions), len(new_sessions))
            all_sessions.extend(new_sessions)
        except Exception as exc:
            err = f"OpenClaw collector failed: {exc}"
            log.error(err)
            errors.append(err)

    if config.sources.claude.enabled:
        try:
            collector = ClaudeCollector(
                config.sources.claude.projects_dir,
                config.sources.claude.history_file,
            )
            sessions = collector.collect(since=since)
            new_sessions = [s for s in sessions if not state.is_processed(s.session_id)]
            log.info("Claude: %d sessions (%d new)", len(sessions), len(new_sessions))
            all_sessions.extend(new_sessions)
        except Exception as exc:
            err = f"Claude collector failed: {exc}"
            log.error(err)
            errors.append(err)

    if config.sources.devin.enabled:
        try:
            collector = DevinCollector(config.sources.devin.sessions_db)
            sessions = collector.collect(since=since)
            new_sessions = [s for s in sessions if not state.is_processed(s.session_id)]
            log.info("Devin: %d sessions (%d new)", len(sessions), len(new_sessions))
            all_sessions.extend(new_sessions)
        except Exception as exc:
            err = f"Devin collector failed: {exc}"
            log.error(err)
            errors.append(err)

    if not all_sessions:
        log.info("No new sessions to analyze — skipping")
        state.save()
        return {"sessions": 0, "files": [], "errors": errors}

    log.info("Total new sessions to analyze: %d", len(all_sessions))

    # --- Analyze ---
    llm = LLMClient(
        provider=config.llm.provider,
        model=config.llm.model,
        api_key=_resolve_api_key(config),
    )

    result = await analyze_sessions(
        all_sessions,
        llm,
        max_tokens_per_session=config.processing.max_tokens_per_session,
        batch_size=config.processing.batch_size,
    )
    errors.extend(result.errors)

    # --- Write ---
    if not result.is_empty():
        # Memory writer
        try:
            mw = MemoryWriter(config.outputs.openclaw_memory)
            written = await mw.write(result.to_dict())
            files_written.extend(written)
        except Exception as exc:
            err = f"MemoryWriter failed: {exc}"
            log.error(err)
            errors.append(err)

        # Skill writer
        if result.procedures:
            try:
                sw = SkillWriter(
                    config.outputs.openclaw_skills,
                    config.outputs.devin_skills,
                )
                written = await sw.write({"procedures": result.procedures})
                files_written.extend(written)
            except Exception as exc:
                err = f"SkillWriter failed: {exc}"
                log.error(err)
                errors.append(err)

        # Dream diary
        if result.report:
            try:
                dw = DreamDiaryWriter(config.outputs.openclaw_dreams)
                written = await dw.write({"report": result.report})
                files_written.extend(written)
            except Exception as exc:
                err = f"DreamDiaryWriter failed: {exc}"
                log.error(err)
                errors.append(err)

    # --- Update state ---
    for sess in all_sessions:
        state.mark_processed(sess.session_id)

    state.prune_old_sessions(max_age_days=config.processing.max_session_age_days * 3)

    record = RunRecord(
        timestamp=now.isoformat(),
        sessions_processed=len(all_sessions),
        facts_found=len(result.facts),
        skills_created=len(result.procedures),
        files_written=files_written,
        errors=errors,
        duration_seconds=round(time.monotonic() - start_time, 2),
    )
    state.record_run(record)
    state.save()

    log.info(
        "Dream sweep complete: %d sessions, %d facts, %d skills, %d files, %.1fs",
        record.sessions_processed,
        record.facts_found,
        record.skills_created,
        len(files_written),
        record.duration_seconds,
    )

    summary = {
        "sessions": record.sessions_processed,
        "facts": record.facts_found,
        "skills": record.skills_created,
        "files": files_written,
        "errors": errors,
        "duration": record.duration_seconds,
        "report": result.report if not result.is_empty() else "",
    }

    # --- Execution report ---
    try:
        rw = ReportWriter(config.outputs.reports_dir)
        report_files = await rw.write(summary)
        files_written.extend(report_files)
    except Exception as exc:
        err = f"ReportWriter failed: {exc}"
        log.error(err)
        errors.append(err)

    return summary


def _resolve_api_key(config: DreamerConfig) -> str | None:
    """Resolve the API key based on config."""
    if config.llm.api_key_env:
        return os.environ.get(config.llm.api_key_env)
    return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _setup_logging(config: DreamerConfig, verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    handlers = [RichHandler(console=console, show_path=False, show_time=True)]

    log_path = Path(config.log_file)
    if log_path.parent.exists() or log_path.parent == Path("."):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(str(log_path), encoding="utf-8")
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        handlers.append(file_handler)

    logging.basicConfig(level=level, handlers=handlers, force=True)


def _dreamer_project_dir() -> Path:
    """Return the root of the dreamer project (where pyproject.toml lives)."""
    return Path(__file__).resolve().parent.parent.parent


def _plist_install_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def _uv_path() -> str:
    return shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")


def _generate_plist(project_dir: Path, config_path: str | None = None) -> str:
    """Generate a launchd plist XML string."""
    uv = _uv_path()
    args_lines = "\n".join(
        f"        <string>{v}</string>"
        for v in [
            uv,
            "run",
            "--project",
            str(project_dir),
            "dreamer",
            "daemon",
        ]
    )
    home = str(Path.home())
    return f"""\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" \
"http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{LAUNCHD_LABEL}</string>

    <key>ProgramArguments</key>
    <array>
{args_lines}
    </array>

    <key>WorkingDirectory</key>
    <string>{project_dir}</string>

    <key>RunAtLoad</key>
    <true/>

    <key>KeepAlive</key>
    <dict>
        <key>SuccessfulExit</key>
        <false/>
    </dict>

    <key>StandardOutPath</key>
    <string>{home}/.openclaw/dreamer/stdout.log</string>

    <key>StandardErrorPath</key>
    <string>{home}/.openclaw/dreamer/stderr.log</string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/usr/local/bin:/usr/bin:/bin:{home}/.local/bin</string>
    </dict>

    <key>ProcessType</key>
    <string>Background</string>

    <key>LowPriorityBackgroundIO</key>
    <true/>
</dict>
</plist>
"""


def _is_launchd_loaded() -> bool:
    """Check whether the dreamer launchd service is currently loaded."""
    try:
        r = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{LAUNCHD_LABEL}"],
            capture_output=True,
            text=True,
        )
        return r.returncode == 0
    except FileNotFoundError:
        return False


def _launchd_pid() -> int | None:
    """Return the PID of the running dreamer daemon, or None."""
    try:
        r = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{LAUNCHD_LABEL}"],
            capture_output=True,
            text=True,
        )
        if r.returncode != 0:
            return None
        for line in r.stdout.splitlines():
            stripped = line.strip()
            if stripped.startswith("pid ="):
                val = stripped.split("=", 1)[1].strip()
                return int(val) if val and val != "0" else None
        return None
    except (FileNotFoundError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------


def _cmd_once(config: DreamerConfig, verbose: bool = False) -> None:
    _setup_logging(config, verbose=verbose)
    console.print("[bold green]Running single dream sweep...[/]")
    result = asyncio.run(run_dream_sweep(config))
    console.print(
        f"\n[bold]Done:[/] {result['sessions']} sessions, "
        f"{result.get('facts', 0)} facts, "
        f"{result.get('skills', 0)} skills, "
        f"{len(result['files'])} files written"
    )
    if result["errors"]:
        console.print(f"[bold red]Errors: {len(result['errors'])}[/]")
        for err in result["errors"]:
            console.print(f"  [red]{err}[/]")


def _cmd_daemon(config: DreamerConfig, verbose: bool = False) -> None:
    from .scheduler import DreamerScheduler

    _setup_logging(config, verbose=verbose)
    console.print("[bold green]Starting Dreamer daemon...[/]")
    console.print(f"  Schedule: {config.schedule.cron} ({config.schedule.timezone})")
    console.print(f"  Log: {config.log_file}")

    async def _job():
        try:
            await run_dream_sweep(config)
        except Exception as exc:
            log.error("Dream sweep failed: %s", exc, exc_info=True)

    scheduler = DreamerScheduler(
        cron_expr=config.schedule.cron,
        timezone=config.schedule.timezone,
        job_fn=_job,
    )
    asyncio.run(scheduler.run_forever())


def _cmd_status(config: DreamerConfig) -> None:
    from .state import StateManager

    _setup_logging(config)
    state = StateManager(config.state_file)
    status = state.get_status()

    table = Table(title="Dreamer Status")
    table.add_column("Key", style="bold")
    table.add_column("Value")

    # Daemon status
    plist = _plist_install_path()
    installed = plist.exists()
    loaded = _is_launchd_loaded() if installed else False
    pid = _launchd_pid() if loaded else None
    table.add_row("Installed", "yes" if installed else "no")
    table.add_row("Service", "running" if loaded else "stopped")
    if pid:
        table.add_row("PID", str(pid))

    table.add_row("State file", status["state_file"])
    table.add_row("Sessions processed", str(status["total_processed"]))
    table.add_row("Last run", status["last_run"] or "never")
    table.add_row("Run history", f"{status['recent_runs']} records")
    table.add_row("Schedule", config.schedule.cron)
    table.add_row("Timezone", config.schedule.timezone)

    if status["last_run_stats"]:
        stats = status["last_run_stats"]
        table.add_row("Last: sessions", str(stats.get("sessions_processed", 0)))
        table.add_row("Last: facts", str(stats.get("facts_found", 0)))
        table.add_row("Last: skills", str(stats.get("skills_created", 0)))
        table.add_row("Last: duration", f"{stats.get('duration_seconds', 0)}s")
        if stats.get("errors"):
            table.add_row("Last: errors", str(len(stats["errors"])))

    table.add_row("OpenClaw", "enabled" if config.sources.openclaw.enabled else "disabled")
    table.add_row("Claude", "enabled" if config.sources.claude.enabled else "disabled")
    table.add_row("Devin", "enabled" if config.sources.devin.enabled else "disabled")

    console.print(table)


def _cmd_install(config: DreamerConfig) -> None:
    if platform.system() != "Darwin":
        console.print("[red]launchd install only supported on macOS[/]")
        sys.exit(1)

    plist_path = _plist_install_path()
    project_dir = _dreamer_project_dir()

    # Unload first if already loaded
    if plist_path.exists() and _is_launchd_loaded():
        subprocess.run(
            ["launchctl", "bootout", f"gui/{os.getuid()}", str(plist_path)],
            capture_output=True,
        )

    plist_path.parent.mkdir(parents=True, exist_ok=True)
    plist_content = _generate_plist(project_dir)
    plist_path.write_text(plist_content)
    console.print(f"[green]Plist written to {plist_path}[/]")

    # Load the service
    r = subprocess.run(
        ["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist_path)],
        capture_output=True,
        text=True,
    )
    if r.returncode == 0:
        console.print(f"[green]Service {LAUNCHD_LABEL} installed and started[/]")
    else:
        # Might already be bootstrapped, try kickstart
        console.print(f"[yellow]bootstrap returned {r.returncode}, trying load...[/]")
        subprocess.run(["launchctl", "load", str(plist_path)], capture_output=True)
        console.print(f"[green]Service {LAUNCHD_LABEL} loaded[/]")


def _cmd_uninstall(_config: DreamerConfig) -> None:
    if platform.system() != "Darwin":
        console.print("[red]launchd uninstall only supported on macOS[/]")
        sys.exit(1)

    plist_path = _plist_install_path()
    if not plist_path.exists():
        console.print("[yellow]Service not installed[/]")
        return

    if _is_launchd_loaded():
        subprocess.run(
            ["launchctl", "bootout", f"gui/{os.getuid()}", str(plist_path)],
            capture_output=True,
        )
    plist_path.unlink()
    console.print(f"[green]Service {LAUNCHD_LABEL} uninstalled[/]")


def _cmd_start(_config: DreamerConfig) -> None:
    plist_path = _plist_install_path()
    if not plist_path.exists():
        console.print("[red]Not installed. Run 'dreamer install' first.[/]")
        sys.exit(1)
    if _is_launchd_loaded():
        pid = _launchd_pid()
        console.print(f"[yellow]Already running (pid={pid})[/]")
        return
    r = subprocess.run(
        ["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist_path)],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        subprocess.run(["launchctl", "load", str(plist_path)], capture_output=True)
    console.print(f"[green]Service {LAUNCHD_LABEL} started[/]")


def _cmd_stop(_config: DreamerConfig) -> None:
    plist_path = _plist_install_path()
    if not plist_path.exists():
        console.print("[yellow]Not installed[/]")
        return
    if not _is_launchd_loaded():
        console.print("[yellow]Not running[/]")
        return
    subprocess.run(
        ["launchctl", "bootout", f"gui/{os.getuid()}", str(plist_path)],
        capture_output=True,
    )
    console.print(f"[green]Service {LAUNCHD_LABEL} stopped[/]")


def _cmd_config_show(config: DreamerConfig) -> None:
    """Dump full config as JSON."""
    print(json.dumps(config.model_dump(), indent=2))


def _cmd_config_get(config: DreamerConfig, key: str) -> None:
    """Read a dotted config key (e.g. schedule.cron)."""
    parts = key.split(".")
    obj: object = config
    for part in parts:
        if isinstance(obj, dict):
            obj = obj[part]
        else:
            obj = getattr(obj, part, None)
        if obj is None:
            console.print(f"[red]Unknown key: {key}[/]")
            sys.exit(1)
    print(obj)


def _cmd_config_set(config: DreamerConfig, key: str, value: str, config_path: str | None) -> None:
    """Write a dotted config key to the config file."""
    import yaml

    resolved_path = resolve_config_path(config_path)
    if resolved_path is None:
        # No existing config file; create at the default location
        resolved_path = str(Path("~/.config/dreamer/config.yaml").expanduser())
        Path(resolved_path).parent.mkdir(parents=True, exist_ok=True)

    # Load raw YAML (preserve structure)
    raw: dict = {}
    p = Path(resolved_path)
    if p.exists():
        with open(p) as fh:
            raw = yaml.safe_load(fh) or {}

    # Navigate/create nested dicts and set value
    parts = key.split(".")
    target = raw
    for part in parts[:-1]:
        if part not in target or not isinstance(target[part], dict):
            target[part] = {}
        target = target[part]

    # Type coerce
    final_key = parts[-1]
    if value.lower() in ("true", "false"):
        target[final_key] = value.lower() == "true"
    elif value.isdigit():
        target[final_key] = int(value)
    else:
        target[final_key] = value

    save_config(raw, resolved_path)
    console.print(f"[green]{key} = {target[final_key]}[/]  (saved to {resolved_path})")

    # If daemon is running, signal it needs restart for config changes
    if _is_launchd_loaded():
        console.print("[yellow]Daemon is running. Restart it to apply changes: dreamer stop && dreamer start[/]")


# ---------------------------------------------------------------------------
# CLI — subcommand-based
# ---------------------------------------------------------------------------


def cli() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        prog="dreamer",
        description="Dreaming self-evolution daemon: consolidates knowledge from agent sessions",
    )
    parser.add_argument("--config", type=str, default=None, help="Path to config.yaml")

    sub = parser.add_subparsers(dest="command")

    # --- once ---
    p_once = sub.add_parser("once", help="Run a single dream sweep and exit")
    p_once.add_argument("--verbose", "-v", action="store_true")

    # --- daemon ---
    p_daemon = sub.add_parser("daemon", help="Start the cron daemon (foreground)")
    p_daemon.add_argument("--verbose", "-v", action="store_true")

    # --- status ---
    sub.add_parser("status", help="Show current dreamer status")

    # --- install / uninstall ---
    sub.add_parser("install", help="Install macOS launchd service")
    sub.add_parser("uninstall", help="Remove macOS launchd service")

    # --- start / stop ---
    sub.add_parser("start", help="Start the launchd service")
    sub.add_parser("stop", help="Stop the launchd service")

    # --- config ---
    p_config = sub.add_parser("config", help="View or modify configuration")
    cfg_sub = p_config.add_subparsers(dest="config_action")
    cfg_sub.add_parser("show", help="Dump full config as JSON")
    p_get = cfg_sub.add_parser("get", help="Read a config value")
    p_get.add_argument("key", help="Dotted key path, e.g. schedule.cron")
    p_set = cfg_sub.add_parser("set", help="Write a config value")
    p_set.add_argument("key", help="Dotted key path, e.g. schedule.cron")
    p_set.add_argument("value", help="New value")

    # --- backward compat: --once / --daemon / --status ---
    parser.add_argument("--once", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--daemon", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--status", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--verbose", "-v", action="store_true", help=argparse.SUPPRESS)

    args = parser.parse_args()
    config = load_config(args.config)

    # Map legacy flags to subcommands
    cmd = args.command
    if not cmd:
        if getattr(args, "once", False):
            cmd = "once"
        elif getattr(args, "daemon", False):
            cmd = "daemon"
        elif getattr(args, "status", False):
            cmd = "status"

    verbose = getattr(args, "verbose", False)

    if cmd == "once":
        _cmd_once(config, verbose=verbose)
    elif cmd == "daemon":
        _cmd_daemon(config, verbose=verbose)
    elif cmd == "status":
        _cmd_status(config)
    elif cmd == "install":
        _cmd_install(config)
    elif cmd == "uninstall":
        _cmd_uninstall(config)
    elif cmd == "start":
        _cmd_start(config)
    elif cmd == "stop":
        _cmd_stop(config)
    elif cmd == "config":
        action = getattr(args, "config_action", None)
        if action == "show":
            _cmd_config_show(config)
        elif action == "get":
            _cmd_config_get(config, args.key)
        elif action == "set":
            _cmd_config_set(config, args.key, args.value, args.config)
        else:
            _cmd_config_show(config)
    else:
        parser.print_help()


if __name__ == "__main__":
    cli()
