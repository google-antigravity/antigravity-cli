#!/usr/bin/env node
// Hermetic offline smoke test for statusline.js.
// Runs with AGY_STATUSLINE_NO_WRITE=1 so it never touches ~/.gemini/antigravity-cli/.
// Usage: node examples/statusline-setup/verify.js [path/to/statusline.js]
"use strict";

const path = require("node:path");
const { execFileSync } = require("node:child_process");

const scriptPath = path.resolve(process.argv[2] || path.join(__dirname, "statusline.js"));
const stripAnsi = (s) => s.replace(/\x1b\[[0-9;]*m/g, "");

const cases = [
  {
    name: "typical-gemini",
    env: { AGY_STATUSLINE_EMOJI: "0" },
    input: JSON.stringify({
      model: { id: "Gemini Neon (XHigh)", display_name: "Gemini Neon (XHigh)", effort: "xhigh" },
      context_window: { used_percentage: 42 },
      quota: {
        "gemini-5h": { remaining_fraction: 0.62, reset_in_seconds: 12240 },
        "gemini-weekly": { remaining_fraction: 0.85, reset_in_seconds: 432000 },
        "3p-weekly": { remaining_fraction: 0.5, reset_in_seconds: 100000 },
      },
      vcs: { type: "git", branch: "main", dirty: false },
      cycle_mode: "auto",
      terminal_width: 160,
    }),
    assert(_raw, plain) {
      if (!plain.includes("Gemini Neon (xhigh)")) throw new Error("expected normalized model/effort");
      if (!plain.includes("ctx: [####------] 42%")) throw new Error("expected bracketed ctx bar");
      if (!plain.includes("5hr [####------] 38.0% (3h24m)")) throw new Error("expected bracketed 5hr bar");
      if (!plain.includes("week [##--------] 15.0% (5d)")) throw new Error("expected bracketed week bar");
      if (!plain.includes("main")) throw new Error("expected git branch");
      if (plain.includes("3p")) throw new Error("expected 3p pool hidden by default");
      if (plain.includes("\n")) throw new Error("expected single line at width 160");
    },
  },
  {
    name: "emoji-mode",
    env: { AGY_STATUSLINE_EMOJI: "1" },
    input: JSON.stringify({
      model: { id: "Gemini Neon (XHigh)", display_name: "Gemini Neon (XHigh)", effort: "xhigh" },
      context_window: { used_percentage: 11 },
      quota: {
        "gemini-5h": { remaining_fraction: 0.693, reset_in_seconds: 11040 },
        "gemini-weekly": { remaining_fraction: 0.908, reset_in_seconds: 598000 },
      },
      vcs: { type: "git", branch: "main", dirty: false },
      cycle_mode: "auto",
      terminal_width: 160,
    }),
    assert(_raw, plain) {
      if (!plain.includes("\u2728 Gemini Neon (xhigh)")) throw new Error("expected Gemini emoji");
      if (!plain.includes("[\u26A1 auto]")) throw new Error("expected auto mode emoji");
      if (!plain.includes("\u{1F9E0} ctx:")) throw new Error("expected ctx emoji");
      if (!plain.includes("\u{1F33F} main")) throw new Error("expected git emoji");
      if (!plain.includes("\u23F3 5hr [")) throw new Error("expected 5hr emoji");
      if (!plain.includes("\u{1F4C5} week [")) throw new Error("expected weekly emoji");
      if (plain.includes("\uFE0F")) throw new Error("unexpected FE0F variation selector");
    },
  },
  {
    name: "third-party-model",
    env: { AGY_STATUSLINE_EMOJI: "0" },
    input: JSON.stringify({
      model: { id: "claude-sonnet-4", display_name: "Claude Sonnet 4", effort: "high" },
      context_window: { used_percentage: 55 },
      quota: {
        "3p-5h": { remaining_fraction: 0.4, reset_in_seconds: 7200 },
        "3p-weekly": { remaining_fraction: 0.75, reset_in_seconds: 259200 },
        "gemini-weekly": { remaining_fraction: 0.95 },
      },
      vcs: { type: "git", branch: "feat/demo", dirty: true },
      terminal_width: 160,
    }),
    assert(raw, plain) {
      if (!plain.includes("5hr [######----] 60.0% (2h)")) throw new Error("expected 3p-5h bucket on 3p model");
      if (!plain.includes("week [###-------] 25.0% (3d)")) throw new Error("expected 3p-weekly bucket on 3p model");
      if (!plain.includes("feat/demo*")) throw new Error("expected dirty git marker");
      if (!raw.includes("\x1b[33m")) throw new Error("expected yellow color for 50-89% usage");
    },
  },
  {
    name: "startup-empty",
    env: { AGY_STATUSLINE_EMOJI: "0" },
    input: "{}",
    assert(_raw, plain) {
      if (!plain.includes("ctx: [----------] --")) throw new Error("expected empty ctx placeholder");
      if (!plain.includes("5hr [----------] --")) throw new Error("expected empty 5hr placeholder");
      if (!plain.includes("week [----------] --")) throw new Error("expected empty week placeholder");
    },
  },
  {
    name: "narrow-high-usage-emoji",
    env: { AGY_STATUSLINE_EMOJI: "1" },
    input: JSON.stringify({
      model: { id: "Gemini Neon (XHigh)", display_name: "Gemini Neon (XHigh)", effort: "xhigh" },
      context_window: { used_percentage: 93 },
      quota: {
        "gemini-5h": { remaining_fraction: 0.05, reset_in_seconds: 1800 },
        "gemini-weekly": { remaining_fraction: 0.08, reset_in_seconds: 172800 },
      },
      cycle_mode: "accept-edits",
      vcs: { type: "git", branch: "main", dirty: false },
      tool_confirmation_pending: true,
      terminal_width: 80,
    }),
    assert(raw, plain) {
      if (!plain.includes("\u{1F6A8} APPROVAL")) throw new Error("expected emoji approval badge");
      if (!plain.includes("[\u2705 accept-edits]")) throw new Error("expected accept-edits emoji");
      if (!plain.includes("\n")) throw new Error("expected 2-line wrap at terminal_width 80");
      if (!raw.includes("\x1b[31m")) throw new Error("expected red color for >=90% usage");
    },
  },
  {
    name: "disabled-quota",
    env: { AGY_STATUSLINE_EMOJI: "0" },
    input: JSON.stringify({
      model: { display_name: "Gemini Carbon", effort: "medium" },
      context_window: { used_percentage: 12 },
      quota: {
        "gemini-5h": { disabled: true },
        "gemini-weekly": { disabled: true },
      },
      terminal_width: 140,
    }),
    assert(_raw, plain) {
      if (!plain.includes("5hr [----------] --")) throw new Error("expected disabled 5hr placeholder");
      if (!plain.includes("week [----------] --")) throw new Error("expected disabled week placeholder");
    },
  },
  {
    name: "malformed-json",
    env: { AGY_STATUSLINE_EMOJI: "0" },
    input: "{not valid json\r\n",
    assert(_raw, plain) {
      if (!plain.includes("ctx: [----------] --")) throw new Error("expected graceful fallback on invalid JSON");
    },
  },
];

let failed = 0;
for (const tc of cases) {
  const t0 = performance.now();
  try {
    const raw = execFileSync(process.execPath, [scriptPath], {
      input: tc.input,
      encoding: "utf8",
      env: { ...process.env, AGY_STATUSLINE_NO_WRITE: "1", ...(tc.env || {}) },
      timeout: 5000,
    });
    const ms = (performance.now() - t0).toFixed(1);
    const plain = stripAnsi(raw);
    tc.assert(raw, plain);
    console.log(`PASS  ${tc.name} (${ms} ms)`);
    for (const line of raw.split("\n")) {
      console.log(`      ${line}`);
    }
  } catch (err) {
    failed++;
    console.error(`FAIL  ${tc.name}: ${err.message}`);
  }
}

console.log(`\n${cases.length - failed}/${cases.length} passed`);
process.exit(failed > 0 ? 1 : 0);
