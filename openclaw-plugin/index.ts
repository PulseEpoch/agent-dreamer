/**
 * Dreamer Self-Evolution — OpenClaw Plugin
 *
 * Bundles the standalone Python dreamer daemon and exposes it as OpenClaw
 * agent tools.  The plugin manages the full lifecycle: install/uninstall the
 * macOS launchd service, start/stop the daemon, trigger immediate sweeps,
 * and modify configuration — all through tool calls.
 *
 * Tools:
 *   dreamer_status   — Daemon & last-run status
 *   dreamer_run      — Trigger a one-shot dream sweep now
 *   dreamer_start    — Start the launchd daemon
 *   dreamer_stop     — Stop the launchd daemon
 *   dreamer_install  — Install the launchd service (also starts it)
 *   dreamer_uninstall— Remove the launchd service
 *   dreamer_schedule — View or change cron schedule / timezone
 *   dreamer_config   — Get, set, or show full config
 *   dreamer_history  — Recent run history
 */

import { definePluginEntry } from "openclaw/plugin-sdk/plugin-entry";
import { execFile } from "node:child_process";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);

interface DreamerPluginConfig {
  enabled?: boolean;
  dreamerPath?: string;
  configPath?: string;
}

function findUv(): string {
  return process.env.UV_PATH ?? "uv";
}

async function dreamer(
  dreamerPath: string,
  args: string[],
  configPath?: string,
  timeoutMs = 300_000,
): Promise<string> {
  const fullArgs = ["run", "--project", dreamerPath, "dreamer", ...args];
  if (configPath) {
    fullArgs.splice(fullArgs.indexOf("dreamer") + 1, 0, "--config", configPath);
  }

  try {
    const { stdout, stderr } = await execFileAsync(findUv(), fullArgs, {
      cwd: dreamerPath,
      timeout: timeoutMs,
      env: { ...process.env, PYTHONUNBUFFERED: "1" },
    });
    return (stdout + (stderr ? `\n${stderr}` : "")).trim();
  } catch (err: unknown) {
    const msg = err instanceof Error ? err.message : String(err);
    throw new Error(`Dreamer command failed: ${msg}`);
  }
}

function text(s: string) {
  return { content: [{ type: "text" as const, text: s }] };
}

// Plain JSON Schema objects (no typebox dependency needed for external plugins)
const EMPTY_PARAMS = { type: "object", properties: {} } as const;

export default definePluginEntry({
  id: "dreamer",
  name: "Dreamer Self-Evolution",
  description:
    "Background session analysis and knowledge consolidation across OpenClaw, Claude Code, and Devin sessions.  " +
    "Manages a standalone Python daemon via macOS launchd.",

  register(api) {
    const cfg: DreamerPluginConfig =
      (api.getPluginConfig?.() as DreamerPluginConfig) ?? {};
    const dp = cfg.dreamerPath ?? "/Volumes/data/project/dreamer";
    const cp = cfg.configPath;

    // ── status ──────────────────────────────────────────────────
    api.registerTool({
      name: "dreamer_status",
      description:
        "Show Dreamer daemon status: installed/running, schedule, last run stats, enabled sources",
      parameters: EMPTY_PARAMS,
      async execute() {
        return text(await dreamer(dp, ["status"], cp, 15_000));
      },
    });

    // ── run (one-shot) ──────────────────────────────────────────
    api.registerTool({
      name: "dreamer_run",
      description:
        "Trigger a one-shot dream sweep right now: collect sessions, analyze with LLM, write knowledge files",
      parameters: {
        type: "object",
        properties: {
          verbose: { type: "boolean", description: "Enable debug logging" },
        },
      },
      async execute(_id: string, params: Record<string, unknown>) {
        const args = ["once"];
        if (params.verbose) args.push("--verbose");
        return text(await dreamer(dp, args, cp));
      },
    });

    // ── start / stop ────────────────────────────────────────────
    api.registerTool({
      name: "dreamer_start",
      description: "Start (load) the Dreamer launchd daemon",
      parameters: EMPTY_PARAMS,
      async execute() {
        return text(await dreamer(dp, ["start"], cp, 15_000));
      },
    });

    api.registerTool({
      name: "dreamer_stop",
      description: "Stop (unload) the Dreamer launchd daemon",
      parameters: EMPTY_PARAMS,
      async execute() {
        return text(await dreamer(dp, ["stop"], cp, 15_000));
      },
    });

    // ── install / uninstall ─────────────────────────────────────
    api.registerTool({
      name: "dreamer_install",
      description:
        "Install the Dreamer macOS launchd service (writes plist, loads service, starts daemon)",
      parameters: EMPTY_PARAMS,
      async execute() {
        return text(await dreamer(dp, ["install"], cp, 30_000));
      },
    });

    api.registerTool({
      name: "dreamer_uninstall",
      description:
        "Remove the Dreamer launchd service (stops daemon, deletes plist)",
      parameters: EMPTY_PARAMS,
      async execute() {
        return text(await dreamer(dp, ["uninstall"], cp, 15_000));
      },
    });

    // ── schedule ────────────────────────────────────────────────
    api.registerTool({
      name: "dreamer_schedule",
      description:
        "View or change the dream sweep schedule.  " +
        "Call with no args to see current schedule.  " +
        "Provide cron and/or timezone to update.",
      parameters: {
        type: "object",
        properties: {
          cron: { type: "string", description: 'New cron expression, e.g. "0 3 * * *"' },
          timezone: { type: "string", description: 'Timezone, e.g. "Asia/Shanghai"' },
        },
      },
      async execute(_id: string, params: Record<string, unknown>) {
        const cron = params.cron as string | undefined;
        const tz = params.timezone as string | undefined;
        if (!cron && !tz) {
          const currentCron = await dreamer(dp, ["config", "get", "schedule.cron"], cp, 10_000);
          const currentTz = await dreamer(dp, ["config", "get", "schedule.timezone"], cp, 10_000);
          return text(`Schedule: ${currentCron} (${currentTz})`);
        }
        const lines: string[] = [];
        if (cron) {
          lines.push(await dreamer(dp, ["config", "set", "schedule.cron", cron], cp, 10_000));
        }
        if (tz) {
          lines.push(await dreamer(dp, ["config", "set", "schedule.timezone", tz], cp, 10_000));
        }
        lines.push("Restart the daemon to apply: dreamer stop && dreamer start");
        return text(lines.join("\n"));
      },
    });

    // ── config ──────────────────────────────────────────────────
    api.registerTool({
      name: "dreamer_config",
      description:
        "View or modify Dreamer configuration.  " +
        "action=show dumps full config.  " +
        "action=get reads a dotted key (e.g. sources.openclaw.enabled).  " +
        "action=set writes a dotted key.",
      parameters: {
        type: "object",
        properties: {
          action: { type: "string", enum: ["show", "get", "set"], description: "show | get | set" },
          key: { type: "string", description: "Dotted config key" },
          value: { type: "string", description: "New value (for set)" },
        },
        required: ["action"],
      },
      async execute(_id: string, params: Record<string, unknown>) {
        const action = params.action as string;
        const key = params.key as string | undefined;
        const value = params.value as string | undefined;

        if (action === "show") {
          return text(await dreamer(dp, ["config", "show"], cp, 10_000));
        }
        if (action === "get") {
          if (!key) return text("key is required for get");
          return text(await dreamer(dp, ["config", "get", key], cp, 10_000));
        }
        if (action === "set") {
          if (!key || value === undefined) return text("key and value are required for set");
          return text(await dreamer(dp, ["config", "set", key, value], cp, 10_000));
        }
        return text("Unknown action");
      },
    });

    // ── history ─────────────────────────────────────────────────
    api.registerTool({
      name: "dreamer_history",
      description: "Show recent dream sweep run history and statistics",
      parameters: EMPTY_PARAMS,
      async execute() {
        const fs = await import("node:fs/promises");
        const path = await import("node:path");
        const stateFile = path.join(
          process.env.HOME ?? "~",
          ".openclaw",
          "dreamer-state.json",
        );
        try {
          const raw = await fs.readFile(stateFile, "utf-8");
          const state = JSON.parse(raw);
          const history = (state.run_history ?? []) as Record<string, unknown>[];
          if (history.length === 0) return text("No dream runs recorded yet.");
          const lines = history.slice(-10).map(
            (r) =>
              `${r.timestamp}: ${r.sessions_processed} sessions, ` +
              `${r.facts_found} facts, ${r.skills_created} skills, ` +
              `${r.duration_seconds}s` +
              ((r.errors as string[])?.length
                ? ` (${(r.errors as string[]).length} errors)`
                : ""),
          );
          return text(
            `Recent dream runs (last ${lines.length}):\n\n${lines.join("\n")}`,
          );
        } catch {
          return text(
            "No dreamer state file found. Run dreamer_run or `dreamer once` first.",
          );
        }
      },
    });
  },
});
