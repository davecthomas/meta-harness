import { setVoice } from "../../said";
import { GitHubSection } from "../github/GitHubConnect";
import { ModelKeysSection } from "../keys/ModelKeys";
import { AccountChoice, TrackerChoice, useTrackerDefaults } from "./TrackerDefaults";
import { RepoSettings } from "./RepoSettings";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Paper, Text, Title, useMantineColorScheme } from "@mantine/core";
import { api, type SettingDefaults, type UserSettings } from "../../api";
import { InlineField } from "../../components/InlineField";
import { AutonomyPicker, autonomyOf, mergesItself } from "../goals/autonomy";
import { errorText } from "../../components/ReadFailed";
import { ErrorAlert, Facts, PageHeader, usePageTitle } from "../../components/ui";
import { notMoved } from "../../client";
import { notMovedSend } from "../../action";

const APPEARANCES = [
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
  { value: "system", label: "System" },
];

// The line under a section's title, only where the title alone leaves a question open. "New goal defaults"
// has none: a line there said again what the title says.
const SAYS = { overrides: "These apply to your goals only. Clear one to use the default again." };

const NO_OVERRIDES: UserSettings["overrides"] = {
  voice: { tone: null, detail: null },
  budgets: { small: null, medium: null, large: null },
  planning: { max_usd: null, max_unasked_usd: null },
  models: {},
  repos: {},
};

// A candidate as a person reads it: harness:pi-lean/claude:claude-sonnet-5-5 is "claude-sonnet-5-5 on pi-lean".
export function modelName(candidate: string): string {
  const [profile, rest] = candidate.replace(/^harness:/, "").split("/", 2);
  const model = (rest ?? "").split(":").slice(1).join(":");
  return model && profile ? `${model} on ${profile}` : candidate;
}

// The signed-in user's own settings: what New goal starts from, their own values for the sysadmin's defaults,
// appearance and notifications.
// Each field edits in place and saves when it is committed.
export function SettingsPage() {
  usePageTitle("Settings");
  const [settings, setSettings] = useState<UserSettings | null>(null);
  // The settings as last stored, so two quick commits each build on the other.
  const latest = useRef<UserSettings | null>(null);
  // Saves run one at a time, each after the one before it has stored, so a second commit made while the
  // first is in flight builds on the first's result instead of the settings both started from.
  const queue = useRef<Promise<unknown>>(Promise.resolve());
  const [repos, setRepos] = useState<string[]>([]);
  // The sysadmin's defaults, shown where the user has set no value of their own.
  const [defaults, setDefaults] = useState<SettingDefaults | null>(null);
  const [error, setError] = useState<string | null>(null);
  const { setColorScheme } = useMantineColorScheme();

  useEffect(() => {
    notMoved(api.settings()).then(
      (s) => {
        latest.current = s;
        setSettings(s);
      },
      (err) => setError(errorText(err)),
    );
    notMoved(api.repos()).then((r) => setRepos(r.map((x) => x.name)), () => setRepos([]));
    notMoved(api.settingDefaults()).then((d) => { defaultsNow.current = d; setDefaults(d); }, () => setDefaults(null));
  }, []);

  const defaultsNow = useRef<SettingDefaults | null>(null);
  // Saves one field. A failure is the field's refusal: it stays open with the reason.
  function save(change: (s: UserSettings) => UserSettings): Promise<string | null> {
    const run = async (): Promise<string | null> => {
      if (!latest.current) return "Your settings have not loaded. Reload the page and try again.";
      try {
        // From the settings as they are now, not as this page loaded them: a page left open saved its old copy
        // over a choice made since, and a user's YOLO went back to Standard (2026-11-29).
        const now = await notMoved(api.settings());
        const stored = await notMovedSend(api.saveSettings(change(now)));
        latest.current = stored;
        setSettings(stored);
        // What Muxxy says on every page follows the voice just saved, without a reload.
        setVoice({ tone: stored.overrides?.voice?.tone ?? defaultsNow.current?.voice?.tone, detail: stored.overrides?.voice?.detail ?? defaultsNow.current?.voice?.detail });
        return null;
      } catch (err) {
        return errorText(err);
      }
    };
    const next = queue.current.then(run, run);
    queue.current = next;
    return next;
  }
  const savePlanner = (fields: Partial<UserSettings["planner"]>) => save((s) => ({ ...s, planner: { ...s.planner, ...fields } }));

  const trackerDefaults = useTrackerDefaults();
  // A link to one section (#github, #model-keys) shows that section once the page has drawn.
  const shown = settings !== null;
  useEffect(() => {
    const id = window.location.hash.slice(1);
    if (!shown || !id) return;
    const timer = setTimeout(() => document.getElementById(id)?.scrollIntoView({ block: "start" }), 300);
    return () => clearTimeout(timer);
  }, [shown]);
  if (!settings) return <ErrorAlert error={error} />;
  const planner = settings.planner;
  // A service from before overrides answers without them, as during a deploy: the page then shows the defaults.
  const mine = settings.overrides ?? NO_OVERRIDES;
  const saveOverride = <K extends keyof UserSettings["overrides"]>(part: K, fields: Partial<UserSettings["overrides"][K]>) =>
    save((s) => {
      const now = s.overrides ?? NO_OVERRIDES;
      return { ...s, overrides: { ...now, [part]: { ...now[part], ...fields } } };
    });
  const usd = (value: string | undefined) => (value === undefined ? "the default" : `$${Number(value).toFixed(2)}, the default`);
  // A choice with the sysadmin's default as its first option, which stores no value of the user's own.
  const choice = (values: string[], fallback: string | undefined) => [
    { value: "", label: fallback ? `${fallback[0].toUpperCase()}${fallback.slice(1)}, the default` : "The default" },
    ...values.map((v) => ({ value: v, label: `${v[0].toUpperCase()}${v.slice(1)}` })),
  ];
  const limit = (label: string, value: string | null, fallback: string | undefined, onSave: (v: string | null) => Promise<string | null>) => (
    <InlineField kind="number" label={label} value={value === null ? null : Number(value)} min={0} decimalScale={2} prefix="$" allowEmpty empty={usd(fallback)} showSaved onCommit={(v) => onSave(v === null ? null : String(v))} />
  );

  return (
    <>
      <PageHeader title="Settings" />
      <ErrorAlert error={error} />
      <GitHubSection />
      <ModelKeysSection />
      <Paper p="md" withBorder maw={720} mb="lg">
        <Title order={2} size="h4" mb="sm">New goal defaults</Title>
        <Facts
          items={[
            ...trackerDefaults.map((t): [string, ReactNode, string] => [
              `${t.title} project`,
              <TrackerChoice
                scheme={t.scheme}
                setting={t.setting}
                label={`${t.title} project`}
                value={planner.tracker_settings?.[t.scheme]?.[t.setting] ?? null}
                fallback={t.fallback}
                onCommit={(v) => {
                  const { [t.setting]: _dropped, ...rest } = planner.tracker_settings?.[t.scheme] ?? {};
                  return savePlanner({ tracker_settings: { ...(planner.tracker_settings ?? {}), [t.scheme]: v ? { ...rest, [t.setting]: v } : rest } });
                }}
              />,
              `The ${t.title} project your new goals use.`,
            ]),
            ...trackerDefaults.map((t): [string, ReactNode, string] => [
              `${t.title} account`,
              <AccountChoice
                scheme={t.scheme}
                title={t.title}
                project={planner.tracker_settings?.[t.scheme]?.[t.setting] || t.fallback}
                value={planner.tracker_settings?.[t.scheme]?.assignee ?? null}
                onCommit={(v) =>
                  save((now) => {
                    const { assignee: _dropped, ...rest } = now.planner.tracker_settings?.[t.scheme] ?? {};
                    return { ...now, planner: { ...now.planner, tracker_settings: { ...(now.planner.tracker_settings ?? {}), [t.scheme]: v ? { ...rest, assignee: v } : rest } } };
                  })
                }
              />,
              `The ${t.title} account that owns your goals' issues.`,
            ]),
            ["Repositories", <InlineField kind="checkboxes" label="Repositories" value={planner.repos} data={repos} empty="No repositories yet. An admin adds one on the Repos page." showSaved onCommit={(v) => savePlanner({ repos: v })} />, "The repositories a new goal works in."],
            [
              "Budget for a goal",
              <InlineField kind="number" label="Budget" value={planner.max_usd === null ? null : Number(planner.max_usd)} min={0} decimalScale={2} prefix="$" allowEmpty empty="Not set" showSaved onCommit={(v) => savePlanner({ max_usd: v === null ? null : String(v) })} />,
              "The most a new goal may spend in total.",
            ],
            [
              "Without asking",
              <AutonomyPicker
                size="xs"
                label="How much a new goal does without asking"
                value={autonomyOf(planner)}
                onChange={(v) => void savePlanner({ autonomy: v, auto_merge: mergesItself(v) })}
              />,
              "How far a new goal goes before it stops to ask you.",
            ],
          ]}
        />
      </Paper>
      <Paper p="md" withBorder maw={720} mb="lg" data-testid="my-overrides">
        <Title order={2} size="h4">Planner, spend limits and models</Title>
        <Text size="sm" c="dimmed" mb="sm">{SAYS.overrides}</Text>
        <Facts
          items={[
            ["Muxxy's tone", <InlineField kind="select" label="Muxxy's tone" value={mine.voice.tone ?? ""} data={choice(["casual", "balanced", "formal"], defaults?.voice?.tone)} showSaved onCommit={(v) => saveOverride("voice", { tone: (v || null) as UserSettings["overrides"]["voice"]["tone"] })} />, "How casual or formal the planner sounds when it writes to you."],
            ["Muxxy's level of detail", <InlineField kind="select" label="Muxxy's detail" value={mine.voice.detail ?? ""} data={choice(["low", "medium", "high"], defaults?.voice?.detail)} showSaved onCommit={(v) => saveOverride("voice", { detail: (v || null) as UserSettings["overrides"]["voice"]["detail"] })} />, "How much the planner says in each plan."],
            ["Spend limit, small task", limit("Spend limit of a small task", mine.budgets.small, defaults?.budgets?.small, (v) => saveOverride("budgets", { small: v })), "The most a small task may spend."],
            ["Spend limit, medium task", limit("Spend limit of a medium task", mine.budgets.medium, defaults?.budgets?.medium, (v) => saveOverride("budgets", { medium: v })), "The most a medium task may spend."],
            ["Spend limit, large task", limit("Spend limit of a large task", mine.budgets.large, defaults?.budgets?.large, (v) => saveOverride("budgets", { large: v })), "The most a large task may spend."],
            ...(defaults?.tiers ?? []).map((tier): [string, ReactNode, string] => [
              `Coding models for ${tier.name} tasks`,
              <InlineField
                kind="checkboxes"
                label={`Coding models for ${tier.name} tasks`}
                // With none of the user's own, the sysadmin's models run: those are the ones shown picked. Picking
                // exactly those again stores nothing, so the user keeps following the sysadmin's list.
                value={mine.models?.[tier.name]?.length ? mine.models[tier.name] : tier.models}
                data={(defaults?.models ?? []).map((m) => ({ value: m, label: tier.models.includes(m) ? `${modelName(m)}, the default` : modelName(m) }))}
                showSaved
                onCommit={(v) => {
                  const same = v.length === tier.models.length && v.every((m) => tier.models.includes(m));
                  return save((s) => ({ ...s, overrides: { ...(s.overrides ?? NO_OVERRIDES), models: { ...(s.overrides?.models ?? {}), [tier.name]: same ? [] : v } } }));
                }}
              />,
              `The models that may code a ${tier.name} task.`,
            ]),
            ["Spend limit, one planning run", limit("Spend limit of one planning run", mine.planning.max_usd, defaults?.planning?.max_usd, (v) => saveOverride("planning", { max_usd: v })), "The most one planning run may spend."],
            ["Planner spending without asking", limit("Spend limit of planning the planner starts by itself", mine.planning.max_unasked_usd, defaults?.planning?.max_unasked_usd, (v) => saveOverride("planning", { max_unasked_usd: v })), "The most the planner may spend on planning it starts by itself."],
            ["Most tasks from one issue", <Text size="sm">{defaults?.max_split_parts ?? ""}</Text>, "Muxxy splits an issue only when one run can't finish it or one review can't check it. The same edit across many files stays one task. When an issue says how to divide its work, Muxxy follows it."],
          ]}
        />
      </Paper>
      <RepoSettings settings={{ ...settings, overrides: mine }} repos={repos} defaults={defaults?.repos ?? {}} save={save} />
      <Paper p="md" withBorder maw={720} mb="lg">
        <Title order={2} size="h4" mb="sm">Appearance and notifications</Title>
        <Facts
          items={[
            [
              "Appearance",
              <InlineField
                kind="select"
                label="Appearance"
                value={settings.appearance}
                data={APPEARANCES}
                showSaved
                onCommit={async (v) => {
                  const appearance = (v ?? "system") as UserSettings["appearance"];
                  const refused = await save((s) => ({ ...s, appearance }));
                  if (!refused) setColorScheme(appearance === "system" ? "auto" : appearance);
                  return refused;
                }}
              />,
              "Whether the console looks light, dark or follows your system.",
            ],
            [
              "Notifications",
              <InlineField
                kind="switch"
                label="Notifications"
                switchLabel="Browser notifications when something needs me"
                value={settings.notifications}
                showSaved
                onCommit={(on) => {
                  if (on && typeof Notification !== "undefined" && Notification.permission === "default") void Notification.requestPermission();
                  return save((s) => ({ ...s, notifications: on }));
                }}
              />,
              "Whether your browser alerts you when a goal needs you or is met.",
            ],
          ]}
        />
      </Paper>
    </>
  );
}
