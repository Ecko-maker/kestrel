// The one app's Settings (docs/one-app-design.md): model, tools, channels, voice. Apply starts a new conversation;
// it's refused while a request or a card is open. Keys stay in .env: each line shows only "set" or "not set".
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Settings as SettingsIcon } from "lucide-react";
import { applySettings, getSettings } from "../api";
import { Card } from "../components/ui";
import {
  applyBlocked,
  changes,
  envLines,
  EXPLAIN,
  MODELS,
  newlyOn,
  type AppSettings,
  type AppState,
  type ToolSet,
} from "../settings";

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Card className="p-4">
      <h2 className="mb-3 font-medium">{title}</h2>
      <div className="space-y-3">{children}</div>
    </Card>
  );
}

function EnvLines({ state, k }: { state: AppState; k: string }) {
  const lines = envLines(state, k);
  if (lines.length === 0) return null;
  return (
    <span className="text-xs text-stone-500">
      {lines.map(({ name, set }) => (
        <span key={name} className="mr-3">
          {name}: <span className={set ? "text-emerald-600 dark:text-emerald-400" : "text-red-600 dark:text-red-400"}>{set ? "set" : "not set"}</span>
        </span>
      ))}
    </span>
  );
}

function Switch(p: { label: string; checked: boolean; onChange: (v: boolean) => void; state: AppState; k: string; note?: string; disabled?: boolean }) {
  return (
    <label className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <input type="checkbox" checked={p.checked} disabled={p.disabled} onChange={(e) => p.onChange(e.target.checked)} className="translate-y-0.5" />
      <span className="text-sm font-medium">{p.label}</span>
      {p.note && <span className="text-xs text-stone-500">{p.note}</span>}
      <EnvLines state={p.state} k={p.k} />
    </label>
  );
}

export function SettingsPage({ chatRunning, onApplied }: { chatRunning: boolean; onApplied: () => void }) {
  const [state, setState] = useState<AppState | null>(null);
  const [draft, setDraft] = useState<AppSettings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [applying, setApplying] = useState(false);

  const load = useCallback(() => {
    getSettings()
      .then((s) => {
        setState(s);
        setDraft(s.settings);
      })
      .catch((e: Error) => setError(e.message));
  }, []);
  useEffect(load, [load]);

  if (!state || !draft) {
    return <div className="mx-auto max-w-3xl px-4 py-8 text-sm text-stone-500 sm:px-6">{error ?? "Loading settings…"}</div>;
  }
  const set = (patch: Partial<AppSettings>) => setDraft({ ...draft, ...patch });
  const toggleTool = (tool: ToolSet, on: boolean) =>
    set({ tools: on ? [...draft.tools.filter((t) => t !== tool), tool] : draft.tools.filter((t) => t !== tool) });
  const blocked = applyBlocked(state, draft, chatRunning) ?? (applying ? "Applying…" : null);
  const explain = newlyOn(state.settings, draft);
  const profile = state.profile;

  const apply = async () => {
    setApplying(true);
    setError(null);
    try {
      const result = await applySettings(changes(state.settings, draft));
      if (!result.ok) return setError(result.error);
      setState(result);
      setDraft(result.settings);
      onApplied();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setApplying(false);
    }
  };

  return (
    <div className="mx-auto max-w-3xl space-y-6 px-4 py-8 sm:px-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight">
          <SettingsIcon className="size-5" /> Settings
        </h1>
        <p className="mt-1 text-sm text-stone-500 dark:text-stone-400">Saved in .kestrel/settings.json on this computer. Keys stay in .env.</p>
        {profile && (
          <p className="mt-3 text-sm">
            Agent <code className="rounded bg-stone-200 px-1 dark:bg-stone-800">{profile.fingerprint}</code>{" "}
            <span className={profile.measured ? "text-emerald-700 dark:text-emerald-400" : "text-stone-500"}>
              {profile.measured ? `measured: ${profile.measured}` : "not measured"}
            </span>
            {profile.web_fetch_tools.length > 0 && (
              <span className="block text-xs text-amber-700 dark:text-amber-400">
                + Web fetch / time: not part of the measured agent ({profile.web_fetch_tools.join(", ")})
              </span>
            )}
          </p>
        )}
        {state.problem && <p className="mt-2 text-sm text-red-600 dark:text-red-400">Chat is off: {state.problem}</p>}
        {profile?.warnings.map((w) => (
          <p key={w} className="mt-1 text-xs text-amber-700 dark:text-amber-400">{w}</p>
        ))}
      </div>

      <Section title="Model">
        {MODELS.map(({ id, note }) => (
          <label key={id} className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            <input type="radio" name="model" checked={draft.model === id} onChange={() => set({ model: id })} className="translate-y-0.5" />
            <span className="w-16 text-sm font-medium">{id}</span>
            <span className="text-xs text-stone-500">{note}</span>
            <EnvLines state={state} k={id} />
            {(id === "groq" || id === "routed") && state.groq_paused && <span className="text-xs text-amber-700 dark:text-amber-400">{state.groq_paused}</span>}
          </label>
        ))}
      </Section>

      <Section title="Tools">
        <Switch label="Gmail and Calendar (read only)" k="google" state={state} checked={draft.tools.includes("google")} onChange={(v) => toggleTool("google", v)} />
        <Switch label="Data tools (read only)" k="data" state={state} checked={draft.tools.includes("data")} onChange={(v) => toggleTool("data", v)} />
        <Switch label="Web fetch / time: not part of the measured agent" k="web_fetch" state={state} note="kestrel.mcp.json" checked={draft.web_fetch} onChange={(v) => set({ web_fetch: v })} />
      </Section>

      <Section title="Channels and alerts">
        <Switch label="Telegram" k="telegram" state={state} note={state.telegram_running ? "running" : undefined} checked={draft.telegram} onChange={(v) => set({ telegram: v, reminders: v && draft.reminders })} />
        <Switch label="Reminders (/remind in Telegram)" k="reminders" state={state} note="needs Telegram on" disabled={!draft.telegram} checked={draft.reminders} onChange={(v) => set({ reminders: v })} />
        <p className="text-xs text-stone-500">Calendar and email alerts: not on main yet.</p>
      </Section>

      <Section title="Voice">
        <Switch label="Wake word “Kestrel”" k="wake" state={state} note={state.wake_problem ?? undefined} checked={draft.wake} onChange={(v) => set({ wake: v })} />
      </Section>

      <Section title="Presentation mode">
        <p className="text-sm text-stone-500">Later: for now, run <code>uv run kestrel present live --sheet …</code> in a terminal.</p>
      </Section>

      {explain.length > 0 && (
        <ul className="space-y-1 text-sm text-stone-600 dark:text-stone-300">
          {explain.map((k) => (
            <li key={k}>{EXPLAIN[k]}</li>
          ))}
        </ul>
      )}
      <div className="flex items-center gap-3">
        <button
          type="button"
          onClick={() => void apply()}
          disabled={blocked !== null}
          title={blocked ?? undefined}
          className="rounded-lg bg-stone-900 px-4 py-2 text-sm font-medium text-white disabled:cursor-not-allowed disabled:opacity-50 dark:bg-stone-100 dark:text-stone-900"
        >
          Apply: starts a new conversation
        </button>
        {blocked && blocked !== "Nothing to apply" && <span className="text-xs text-stone-500">{blocked}</span>}
        {error && <span className="text-sm text-red-600 dark:text-red-400">{error}</span>}
      </div>
    </div>
  );
}
