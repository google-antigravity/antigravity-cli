#!/usr/bin/env node
// Antigravity CLI (`agy`) status line:
//   model (effort) · [mode] · ctx bar · git branch · 5hr / week quota bars (+ reset countdown).
// Color thresholds (by used %): green < 50%, yellow 50%–<90%, red >= 90%.
// Set AGY_STATUSLINE_NO_WRITE=1 for hermetic / dry-run testing without touching ~/.gemini/antigravity-cli/.
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const { execFileSync, spawn } = require("node:child_process");

const CONFIG = {
  barWidth: 10,
  percentMode: "used", // "used" (higher = more used) | "remaining"
  showEmoji: false, // Single-codepoint emojis (no FE0F) for each section
  showEffort: true,
  showContext: true,
  showFiveHour: true,
  showWeekly: true,
  showOtherPool: false, // Show 3p weekly on Gemini models, or gem weekly on Claude/GPT models
  showResetTime: true, // Show compact reset countdown e.g. (3h24m)
  showGit: true, // Show git branch + dirty marker (uses git --no-optional-locks)
  showCost: false, // Show estimated session spend ($0.42) when reported
  showMode: true, // Show cycle_mode badge ([plan], [auto], [accept-edits]) when non-default
  showVim: true, // Show Vim mode ([NORMAL], [INSERT], ...) when Vim mode is enabled
  showApprovalBadge: true, // Highlight when tool_confirmation_pending is true
  showCounts: false, // Show subagents / tasks / artifacts counts when > 0
  showSandbox: false, // Show sandbox ON badge
};

const HOME = os.homedir();
const AGY_DIR = process.env.AGY_STATUSLINE_CACHE_DIR || path.join(HOME, ".gemini", "antigravity-cli");
const LAST_PAYLOAD_PATH = path.join(AGY_DIR, "statusline-last.json");
const USAGE_CACHE_PATH = path.join(AGY_DIR, "statusline-usage.json");
const NO_WRITE = process.env.AGY_STATUSLINE_NO_WRITE === "1";
const EMOJI =
  process.env.AGY_STATUSLINE_EMOJI === "1"
    ? true
    : process.env.AGY_STATUSLINE_EMOJI === "0"
      ? false
      : CONFIG.showEmoji;
const USAGE_TTL_MS = 120_000;
const MAX_STDIN_BYTES = 1_048_576; // 1 MiB guard against unbounded stdin

const RESET = "\x1b[0m";
const BOLD = "\x1b[1m";
const DIM = "\x1b[2m";
const RED = "\x1b[31m";
const GREEN = "\x1b[32m";
const YELLOW = "\x1b[33m";
const BLUE = "\x1b[34m";
const MAGENTA = "\x1b[35m";
const CYAN = "\x1b[36m";
const BRIGHT_RED = "\x1b[91m";
const BRIGHT_YELLOW = "\x1b[93m";

// Single-codepoint emojis only (no FE0F variation selectors) to keep terminal alignment predictable.
const ICONS = {
  gemini: "\u2728", // ✨
  thirdParty: "\u{1F916}", // 🤖
  approval: "\u{1F6A8}", // 🚨
  ctx: "\u{1F9E0}", // 🧠
  git: "\u{1F33F}", // 🌿
  cost: "\u{1F4B0}", // 💰
  sandbox: "\u{1F512}", // 🔒
  fiveHour: "\u23F3", // ⏳
  weekly: "\u{1F4C5}", // 📅
  other3p: "\u{1F310}", // 🌐
  subagents: "\u{1F916}", // 🤖
  tasks: "\u{1F4CB}", // 📋
  artifacts: "\u{1F4E6}", // 📦
  modes: {
    auto: "\u26A1", // ⚡
    plan: "\u{1F4DD}", // 📝
    "accept-edits": "\u2705", // ✅
  },
  vim: {
    NORMAL: "\u{1F535}", // 🔵
    INSERT: "\u{1F7E2}", // 🟢
    VISUAL: "\u{1F7E3}", // 🟣
    "VISUAL LINE": "\u{1F7E3}", // 🟣
  },
};

const withIcon = (icon, text) => (EMOJI && icon ? `${icon} ${text}` : text);
const usageColor = (usedPct) => (usedPct >= 90 ? RED : usedPct >= 50 ? YELLOW : GREEN);
const stripAnsi = (s) => s.replace(/\x1b\[[0-9;]*m/g, "");

function displayWidth(s) {
  const plain = stripAnsi(s);
  let width = 0;
  for (const ch of plain) {
    const cp = ch.codePointAt(0);
    if (
      cp >= 0x1100 &&
      (cp <= 0x115f ||
        cp === 0x2329 ||
        cp === 0x232a ||
        (cp >= 0x23e9 && cp <= 0x23f3) ||
        (cp >= 0x2600 && cp <= 0x27bf) ||
        (cp >= 0x2e80 && cp <= 0xa4cf) ||
        (cp >= 0xac00 && cp <= 0xd7a3) ||
        (cp >= 0xf900 && cp <= 0xfaff) ||
        (cp >= 0xfe10 && cp <= 0xfe6f) ||
        (cp >= 0xff00 && cp <= 0xff60) ||
        (cp >= 0xffe0 && cp <= 0xffe6) ||
        cp >= 0x1f000)
    ) {
      width += 2;
    } else {
      width += 1;
    }
  }
  return width;
}

function formatDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return "";
  const totalMins = Math.floor(seconds / 60);
  if (totalMins < 1) return "<1m";
  const days = Math.floor(totalMins / 1440);
  const hours = Math.floor((totalMins % 1440) / 60);
  const mins = totalMins % 60;
  if (days > 0) return hours > 0 ? `${days}d${hours}h` : `${days}d`;
  if (hours > 0) return mins > 0 ? `${hours}h${mins}m` : `${hours}h`;
  return `${mins}m`;
}

function resetSecondsOf(bucket) {
  if (!bucket || typeof bucket !== "object") return NaN;
  if (Number.isFinite(bucket.reset_in_seconds) && bucket.reset_in_seconds > 0) {
    return bucket.reset_in_seconds;
  }
  if (typeof bucket.reset_time === "string" && bucket.reset_time) {
    const ms = Date.parse(bucket.reset_time);
    if (Number.isFinite(ms)) return Math.floor((ms - Date.now()) / 1000);
  }
  return NaN;
}

function quotaBar(label, bucket, icon) {
  const width = CONFIG.barWidth;
  const prefix = withIcon(icon, label);
  if (!bucket || bucket.disabled === true || !Number.isFinite(bucket.remaining_fraction)) {
    return `${DIM}${prefix} [${"-".repeat(width)}] --${RESET}`;
  }
  const remPct = Math.max(0, Math.min(100, bucket.remaining_fraction * 100));
  const usedPct = Math.max(0, Math.min(100, 100 - remPct));
  const displayPct = CONFIG.percentMode === "remaining" ? remPct : usedPct;
  const filled = Math.round((displayPct / 100) * width);
  const c = usageColor(usedPct);
  let suffix = "";
  if (CONFIG.showResetTime && usedPct > 0.05) {
    const dur = formatDuration(resetSecondsOf(bucket));
    if (dur) suffix = ` ${DIM}(${dur})${RESET}`;
  }
  return `${prefix} [${c}${"#".repeat(filled)}${DIM}${"-".repeat(width - filled)}${RESET}] ${c}${displayPct.toFixed(1)}%${RESET}${suffix}`;
}

function ctxBar(pct) {
  const width = CONFIG.barWidth;
  const prefix = withIcon(ICONS.ctx, "ctx:");
  if (!Number.isFinite(pct)) {
    return `${DIM}${prefix} [${"-".repeat(width)}] --${RESET}`;
  }
  const p = Math.max(0, Math.min(100, pct));
  const filled = Math.round((p / 100) * width);
  const c = usageColor(p);
  return `${prefix} [${c}${"#".repeat(filled)}${DIM}${"-".repeat(width - filled)}${RESET}] ${c}${Math.round(p)}%${RESET}`;
}

function parseModelAndEffort(payload) {
  let name = payload.model?.display_name || payload.model?.id || "?";
  let effort = typeof payload.model?.effort === "string" ? payload.model.effort : "";
  const m = name.match(/\s*\((low|medium|high|xhigh|extra|max)\)\s*$/i);
  if (m) {
    if (!effort) effort = m[1].toLowerCase();
    name = name.slice(0, m.index).trim();
  }
  return { name, effort };
}

function isThirdPartyModel(payload) {
  const text = `${payload.model?.id || ""} ${payload.model?.display_name || ""}`.toLowerCase();
  return /\b(claude|gpt|opus|sonnet|haiku|o[134]|codex)\b/.test(text);
}

function readUsageCache() {
  if (NO_WRITE) return {};
  try {
    return JSON.parse(fs.readFileSync(USAGE_CACHE_PATH, "utf8")) || {};
  } catch {
    return {};
  }
}

function maybeTriggerUsageRefresh(cache) {
  if (NO_WRITE) return;
  if (Date.now() - (cache.fetchedAt || 0) <= USAGE_TTL_MS) return;
  try {
    fs.mkdirSync(AGY_DIR, { recursive: true });
    fs.writeFileSync(USAGE_CACHE_PATH, JSON.stringify({ ...cache, fetchedAt: Date.now() }));
    spawn(process.execPath, [__filename, "--refresh-usage"], {
      detached: true,
      stdio: "ignore",
    }).unref();
  } catch {}
}

function refreshUsage() {
  const candidates = ["agy", path.join(HOME, ".local", "bin", "agy")];
  let out = "";
  for (const bin of candidates) {
    try {
      out = execFileSync(bin, ["usage", "--json"], {
        encoding: "utf8",
        timeout: 12_000,
        stdio: ["ignore", "pipe", "ignore"],
      });
      if (out) break;
    } catch {}
  }
  if (!out) return;
  let parsed;
  try {
    parsed = JSON.parse(out);
  } catch {
    return;
  }
  const groups = parsed?.command?.data?.groups;
  if (!Array.isArray(groups)) return;
  const buckets = {};
  for (const group of groups) {
    if (!Array.isArray(group?.buckets)) continue;
    for (const b of group.buckets) {
      if (!b?.id || !Number.isFinite(b.remaining_fraction)) continue;
      buckets[b.id] = {
        remaining_fraction: b.remaining_fraction,
        reset_time: b.reset_time || "",
      };
    }
  }
  try {
    fs.mkdirSync(AGY_DIR, { recursive: true });
    fs.writeFileSync(
      USAGE_CACHE_PATH,
      JSON.stringify({ fetchedAt: Date.now(), buckets }),
    );
  } catch {}
}

function resolveGitInfo(payload) {
  if (payload.vcs?.branch) {
    return { branch: payload.vcs.branch, dirty: Boolean(payload.vcs.dirty) };
  }
  const dir = payload.workspace?.current_dir || payload.cwd;
  if (!dir) return null;
  try {
    let branch = "";
    try {
      branch = execFileSync("git", ["-C", dir, "--no-optional-locks", "symbolic-ref", "--short", "-q", "HEAD"], {
        encoding: "utf8",
        timeout: 500,
        stdio: ["ignore", "pipe", "ignore"],
      }).trim();
    } catch {
      branch = execFileSync("git", ["-C", dir, "--no-optional-locks", "rev-parse", "--short", "HEAD"], {
        encoding: "utf8",
        timeout: 500,
        stdio: ["ignore", "pipe", "ignore"],
      }).trim();
    }
    if (!branch) return null;
    const porcelain = execFileSync("git", ["-C", dir, "--no-optional-locks", "status", "--porcelain", "-uno"], {
      encoding: "utf8",
      timeout: 500,
      stdio: ["ignore", "pipe", "ignore"],
    });
    return { branch, dirty: porcelain.trim().length > 0 };
  } catch {
    return null;
  }
}

if (process.argv.includes("--refresh-usage")) {
  try {
    refreshUsage();
  } catch {}
  process.exit(0);
}

let raw = "";
let truncated = false;
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => {
  if (truncated) return;
  if (raw.length + chunk.length > MAX_STDIN_BYTES) {
    raw += chunk.slice(0, MAX_STDIN_BYTES - raw.length);
    truncated = true;
    return;
  }
  raw += chunk;
});
process.stdin.on("end", () => {
  let payload = {};
  try {
    const parsed = JSON.parse(raw.trim() || "{}");
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      payload = parsed;
      if (!NO_WRITE) {
        fs.mkdirSync(AGY_DIR, { recursive: true });
        fs.writeFileSync(LAST_PAYLOAD_PATH, JSON.stringify(payload, null, 2));
      }
    }
  } catch {}

  const liveQuota = payload.quota && typeof payload.quota === "object" ? payload.quota : {};
  const thirdParty = isThirdPartyModel(payload);
  const fiveKey = thirdParty ? "3p-5h" : "gemini-5h";
  const weekKey = thirdParty ? "3p-weekly" : "gemini-weekly";
  const otherKey = thirdParty ? "gemini-weekly" : "3p-weekly";
  const otherLabel = thirdParty ? "gem" : "3p";
  const otherIcon = thirdParty ? ICONS.gemini : ICONS.other3p;

  const neededKeys = [
    ...(CONFIG.showFiveHour ? [fiveKey] : []),
    ...(CONFIG.showWeekly ? [weekKey] : []),
    ...(CONFIG.showOtherPool ? [otherKey] : []),
  ];
  const missingAny = neededKeys.some((k) => !Number.isFinite(liveQuota[k]?.remaining_fraction));
  const cache = missingAny ? readUsageCache() : {};
  if (missingAny) maybeTriggerUsageRefresh(cache);

  const pickBucket = (id) => {
    if (liveQuota[id] && (Number.isFinite(liveQuota[id].remaining_fraction) || liveQuota[id].disabled)) {
      return liveQuota[id];
    }
    return cache.buckets?.[id] || null;
  };

  const { name: modelName, effort } = parseModelAndEffort(payload);
  const headParts = [];

  if (CONFIG.showApprovalBadge && payload.tool_confirmation_pending === true) {
    const approvalText = EMOJI ? `${ICONS.approval} APPROVAL` : "! APPROVAL";
    headParts.push(`${BRIGHT_YELLOW}${BOLD}${approvalText}${RESET}`);
  }
  const modelIcon = thirdParty ? ICONS.thirdParty : ICONS.gemini;
  headParts.push(
    `${EMOJI ? `${modelIcon} ` : ""}${BOLD}${modelName}${RESET}${CONFIG.showEffort && effort ? ` ${DIM}(${effort})${RESET}` : ""}`,
  );
  if (CONFIG.showMode && payload.cycle_mode) {
    const modeIcon = ICONS.modes[payload.cycle_mode];
    headParts.push(`${CYAN}[${withIcon(modeIcon, payload.cycle_mode)}]${RESET}`);
  }
  if (CONFIG.showVim && payload.vim?.mode) {
    const vimIcon = ICONS.vim[payload.vim.mode];
    headParts.push(`${MAGENTA}[${withIcon(vimIcon, payload.vim.mode)}]${RESET}`);
  }
  if (CONFIG.showSandbox && payload.sandbox?.enabled) {
    headParts.push(`${GREEN}${withIcon(ICONS.sandbox, "sandbox")}${RESET}`);
  }
  if (CONFIG.showContext) {
    const pct = payload.context_window?.used_percentage;
    headParts.push(ctxBar(typeof pct === "number" ? pct : NaN));
  }
  if (CONFIG.showGit) {
    const git = resolveGitInfo(payload);
    if (git) {
      const gitPrefix = EMOJI ? `${ICONS.git} ` : "";
      headParts.push(
        git.dirty
          ? `${gitPrefix}${BRIGHT_RED}${git.branch}${BRIGHT_YELLOW}*${RESET}`
          : `${gitPrefix}${BLUE}${git.branch}${RESET}`,
      );
    }
  }
  if (CONFIG.showCost && Number.isFinite(payload.cost?.total_usd) && payload.cost.total_usd > 0) {
    const est = payload.cost.estimated ? "~" : "";
    headParts.push(`${DIM}${withIcon(ICONS.cost, `${est}$${payload.cost.total_usd.toFixed(2)}`)}${RESET}`);
  }

  const quotaParts = [];
  if (CONFIG.showFiveHour) quotaParts.push(quotaBar("5hr", pickBucket(fiveKey), ICONS.fiveHour));
  if (CONFIG.showWeekly) quotaParts.push(quotaBar("week", pickBucket(weekKey), ICONS.weekly));
  if (CONFIG.showOtherPool) quotaParts.push(quotaBar(otherLabel, pickBucket(otherKey), otherIcon));

  if (CONFIG.showCounts) {
    const subCount = Array.isArray(payload.subagents) ? payload.subagents.length : 0;
    const taskCount = Number(payload.task_count) || 0;
    const artCount = Number(payload.artifact_count) || 0;
    const counts = [];
    if (subCount > 0) counts.push(withIcon(ICONS.subagents, `sub:${subCount}`));
    if (taskCount > 0) counts.push(withIcon(ICONS.tasks, `task:${taskCount}`));
    if (artCount > 0) counts.push(withIcon(ICONS.artifacts, `art:${artCount}`));
    if (counts.length > 0) quotaParts.push(`${DIM}${counts.join(" ")}${RESET}`);
  }

  const sep = "  ";
  const allParts = [...headParts, ...quotaParts];
  const singleLine = allParts.join(sep);
  const cols = Number(payload.terminal_width) || 0;

  if (cols > 0 && quotaParts.length > 0 && displayWidth(singleLine) > cols - 2) {
    process.stdout.write(`${headParts.join(sep)}\n${quotaParts.join(sep)}`);
  } else {
    process.stdout.write(singleLine);
  }
});
