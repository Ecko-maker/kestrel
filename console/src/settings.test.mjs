// `npm test`: the Settings panel's logic (docs/one-app-design.md): explanations for switches turned on, partial
// updates, and Apply refused mid-turn (owner decision Q4). Web fetch / time is off unless switched on.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { applyBlocked, changes, EXPLAIN, newlyOn } from "./settings.ts";

const saved = { version: 1, model: "gemini", tools: [], web_fetch: false, telegram: false, reminders: false, wake: false };
const state = (extra = {}) => ({
  settings: saved,
  version: 0,
  busy: false,
  problem: null,
  profile: null,
  env: {},
  groq_paused: null,
  telegram_running: false,
  wake_problem: null,
  ...extra,
});

test("switches turned on get their one-line explanation", () => {
  const draft = { ...saved, model: "groq", tools: ["google"], web_fetch: true };
  assert.deepEqual(newlyOn(saved, draft), ["groq", "google", "web_fetch"]);
  assert.match(EXPLAIN.web_fetch, /Not part of the measured agent/);
  assert.deepEqual(newlyOn(saved, saved), []);
});

test("the data tools have no switch (measured, failed, not shipped: 2026-12-15)", () => {
  assert.equal(EXPLAIN.data, undefined);
  const page = readFileSync(new URL("./pages/SettingsPage.tsx", import.meta.url), "utf8");
  assert.doesNotMatch(page, /k="data"|toggleTool\("data"/);
});

test("only what changed is sent", () => {
  assert.deepEqual(changes(saved, { ...saved, wake: true }), { wake: true });
  assert.deepEqual(changes(saved, { ...saved, tools: ["google"] }), { tools: ["google"] });
  assert.deepEqual(changes(saved, saved), {});
});

test("apply waits for the current turn and needs a change", () => {
  const draft = { ...saved, model: "demo" };
  assert.equal(applyBlocked(state(), saved, false), "Nothing to apply");
  assert.equal(applyBlocked(state(), draft, true), "Finish or answer the current request first");
  assert.equal(applyBlocked(state({ busy: true }), draft, false), "Finish or answer the current request first");
  assert.equal(applyBlocked(state(), { ...saved, reminders: true }, false), "Reminders need Telegram on");
  assert.equal(applyBlocked(state(), draft, false), null);
});
