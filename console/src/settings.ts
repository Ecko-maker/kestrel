// The Settings panel's logic (docs/one-app-design.md), kept apart from the page so `npm test` can check it.
// Settings hold switch positions only; the server reports each .env line as set / not set, never a value.

export type ModelName = "demo" | "gemini" | "groq" | "ollama" | "routed";
export type ToolSet = "google" | "data";

export interface AppSettings {
  version: number;
  model: ModelName;
  tools: ToolSet[];
  web_fetch: boolean;
  telegram: boolean;
  reminders: boolean;
  wake: boolean;
}

export interface AppState {
  settings: AppSettings;
  version: number;
  busy: boolean;
  problem: string | null;
  profile: {
    fingerprint: string;
    measured: string | null;
    tool_count: number;
    web_fetch_tools: string[];
    models: { provider: string; model: string }[];
    warnings: string[];
  } | null;
  env: Record<string, Record<string, boolean>>;
  groq_paused: string | null;
  telegram_running: boolean;
  wake_problem: string | null;
}

export const MODELS: { id: ModelName; note: string }[] = [
  { id: "demo", note: "no key needed, scripted replies" },
  { id: "gemini", note: "20 requests/day on the free tier" },
  { id: "groq", note: "paused while a measurement runs" },
  { id: "ollama", note: "local model" },
  { id: "routed", note: "local student, groq teacher" },
];

// The one line shown under a switch when it's turned on (design section 2).
export const EXPLAIN: Record<string, string> = {
  google: "Kestrel can read your mail and calendar; every call shows a card first, and nothing is sent.",
  data: "Kestrel can run read-only queries on the datasets in KESTREL_DATA_DIR; nothing leaves this computer.",
  web_fetch: "Starts the servers in kestrel.mcp.json; fetch can read web pages you or Kestrel name. Not part of the measured agent.",
  telegram: "Your bot answers only TELEGRAM_ALLOWED_USER_ID; Telegram's servers see the text (not end-to-end).",
  reminders: "Reminders arrive in Telegram only while this laptop is awake.",
  wake: "The microphone listens for 'Kestrel'; audio stays in memory, never on disk.",
  groq: "Uses the same daily quota as measurements; paused while a measurement queue runs.",
  routed: "Easy turns go to the local student, others to groq; memory is off.",
};

/** The switches turned on in `draft` that were off in `saved`: each gets its one-line explanation. */
export function newlyOn(saved: AppSettings, draft: AppSettings): string[] {
  const on: string[] = [];
  if (draft.model !== saved.model && EXPLAIN[draft.model]) on.push(draft.model);
  for (const t of draft.tools) if (!saved.tools.includes(t)) on.push(t);
  for (const k of ["web_fetch", "telegram", "reminders", "wake"] as const) if (draft[k] && !saved[k]) on.push(k);
  return on;
}

/** Only what changed: the server applies a partial update. */
export function changes(saved: AppSettings, draft: AppSettings): Partial<AppSettings> {
  const out: Partial<AppSettings> = {};
  if (draft.model !== saved.model) out.model = draft.model;
  if (draft.tools.toSorted().join() !== saved.tools.toSorted().join()) out.tools = [...draft.tools];
  for (const k of ["web_fetch", "telegram", "reminders", "wake"] as const) if (draft[k] !== saved[k]) out[k] = draft[k];
  return out;
}

/** Why Apply is disabled, or null. Settings change only between turns (owner decision Q4). */
export function applyBlocked(state: AppState, draft: AppSettings, chatRunning: boolean): string | null {
  if (Object.keys(changes(state.settings, draft)).length === 0) return "Nothing to apply";
  if (chatRunning || state.busy) return "Finish or answer the current request first";
  if (draft.reminders && !draft.telegram) return "Reminders need Telegram on";
  return null;
}

/** A switch's .env lines as "NAME: set" / "NAME: not set"; values are never sent to the browser. */
export function envLines(state: AppState, key: string): { name: string; set: boolean }[] {
  return Object.entries(state.env[key] ?? {}).map(([name, set]) => ({ name, set }));
}
