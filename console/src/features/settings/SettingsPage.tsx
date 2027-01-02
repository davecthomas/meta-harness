import { GitHubSection } from "../github/GitHubConnect";
import { MyTrust } from "./MyTrust";
import { ModelKeysSection } from "../keys/ModelKeys";
import { ConnectedApps } from "../connect/ConnectedApps";
import { UnderstoodSection } from "../speech/UnderstoodSection";
import { AccountChoice, TrackerChoice, useTrackerDefaults } from "./TrackerDefaults";
import { RepoSettings } from "./RepoSettings";
import { CodingModels, type PickPlace } from "./CodingModels";
import { useSaveSettings } from "./saveSettings";
import { useEffect, type ReactNode } from "react";
import { Paper, Stack, Text, Title, useMantineColorScheme } from "@mantine/core";
import { api, type UserSettings } from "../../api";
import { InlineField } from "../../components/InlineField";
import { AutonomyPicker, autonomyOf, mergesItself } from "../goals/autonomy";
import { ErrorAlert, Facts, PageHeader, usePageTitle } from "../../components/ui";
import { Failed } from "../../components/Failed";
import { Refreshing } from "../../components/Refreshing";
import { useData } from "../../data";
import { useAction, type Run } from "../../action";
import { money } from "../../display";
import { SettingLink } from "../../components/SettingLink";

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
  job_models: {},
  repos: {},
};

// What a row that shows the sysadmin's value says: the value, and that a sysadmin set it.
const bySysadmin = (value: string | undefined) => (value === undefined || value === "" ? "Set by a sysadmin" : `${value}, set by a sysadmin`);

// The signed-in user's own settings: the models for their work, what New goal starts from, their own values for the
// sysadmin's defaults, appearance and notifications.
// Each field edits in place and saves when it is committed.
export function SettingsPage() {
  usePageTitle("Settings");
  const { data: settings, error, refreshing } = useData(api.settings());
  const repos = useData(api.repos()).data?.map((r) => r.name) ?? [];
  // The sysadmin's defaults, shown where the user has set no value of their own.
  const defaults = useData(api.settingDefaults()).data;
  const save = useSaveSettings();
  const autonomy = useAction();
  const { setColorScheme } = useMantineColorScheme();

  const savePlanner = (fields: Partial<UserSettings["planner"]>, run: Run) => save((s) => ({ ...s, planner: { ...s.planner, ...fields } }), run);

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
  const saveOverride = <K extends keyof UserSettings["overrides"]>(part: K, fields: Partial<UserSettings["overrides"][K]>, run: Run) =>
    save((s) => {
      const now = s.overrides ?? NO_OVERRIDES;
      return { ...s, overrides: { ...now, [part]: { ...now[part], ...fields } } };
    }, run);
  // One model for a kind of task, for planning or for reviews, as a list of one. Muxxy's choice ("") keeps no pick.
  const pickModel = (place: PickPlace, key: string, model: string, run: Run) =>
    save((s) => {
      const now = s.overrides ?? NO_OVERRIDES;
      const { [key]: _dropped, ...others } = now[place] ?? {};
      return { ...s, overrides: { ...now, [place]: model ? { ...others, [key]: [model] } : others } };
    }, run);
  const asDefault = (value: string | undefined) => (value === undefined ? "the default" : `${money(value)}, the default`);
  // A choice with the sysadmin's default as its first option, which stores no value of the user's own.
  const choice = (values: string[], fallback: string | undefined) => [
    { value: "", label: fallback ? `${fallback[0].toUpperCase()}${fallback.slice(1)}, the default` : "The default" },
    ...values.map((v) => ({ value: v, label: `${v[0].toUpperCase()}${v.slice(1)}` })),
  ];
  const limit = (label: string, value: string | null, fallback: string | undefined, onSave: (v: string | null, run: Run) => Promise<void>) => (
    <InlineField kind="number" label={label} value={value === null ? null : Number(value)} min={0} decimalScale={2} unit="dollars" allowEmpty empty={asDefault(fallback)} showSaved onCommit={(v, run) => onSave(v === null ? null : String(v), run)} />
  );
  // A task's spend limit by size: the user's own, else the sysadmin's, from Task spend limit by size on Advanced, which
  // the row says and a sysadmin's row links to.
  const sizeLimit = (label: string, value: string | null, fallback: string | undefined, onSave: (v: string | null, run: Run) => Promise<void>) => (
    <Stack gap={2}>
      <InlineField kind="number" label={label} value={value === null ? null : Number(value)} min={0} decimalScale={2} unit="dollars" allowEmpty empty={bySysadmin(fallback === undefined ? undefined : money(fallback))} showSaved onCommit={(v, run) => onSave(v === null ? null : String(v), run)} />
      <SettingLink field="max_usd_by_size" />
    </Stack>
  );

  return (
    <>
      <PageHeader title="Settings" actions={<Refreshing on={refreshing} />} />
      <ErrorAlert error={error} />
      <CodingModels picked={mine} coding={defaults?.coding} jobs={defaults?.job_models} onPick={pickModel} />
      <MyTrust />
      <GitHubSection />
      <ModelKeysSection />
      <ConnectedApps />
      <Paper p="md" withBorder maw={720} mb="lg" id="new-goal-defaults">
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
                onCommit={(v, run) => {
                  const { [t.setting]: _dropped, ...rest } = planner.tracker_settings?.[t.scheme] ?? {};
                  return savePlanner({ tracker_settings: { ...(planner.tracker_settings ?? {}), [t.scheme]: v ? { ...rest, [t.setting]: v } : rest } }, run);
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
                onCommit={(v, run) =>
                  save((now) => {
                    const { assignee: _dropped, ...rest } = now.planner.tracker_settings?.[t.scheme] ?? {};
                    return { ...now, planner: { ...now.planner, tracker_settings: { ...(now.planner.tracker_settings ?? {}), [t.scheme]: v ? { ...rest, assignee: v } : rest } } };
                  }, run)
                }
              />,
              `The ${t.title} account that owns your goals' issues.`,
            ]),
            ["Repositories", <InlineField kind="checkboxes" label="Repositories" value={planner.repos} data={repos} empty="No repositories yet. An admin adds one on the Repos page." showSaved onCommit={(v, run) => savePlanner({ repos: v }, run)} />, "The repositories a new goal works in."],
            [
              "Budget for a goal",
              <InlineField kind="number" label="Budget" value={planner.max_usd === null ? null : Number(planner.max_usd)} min={0} decimalScale={2} unit="dollars" allowEmpty empty="Not set" showSaved onCommit={(v, run) => savePlanner({ max_usd: v === null ? null : String(v) }, run)} />,
              "The most a new goal may spend in total.",
            ],
            [
              "Without asking",
              <Stack gap={4}>
                <AutonomyPicker
                  size="xs"
                  label="How much a new goal does without asking"
                  value={autonomyOf(planner)}
                  disabled={autonomy.busy}
                  onChange={(v) => void autonomy.act((run) => savePlanner({ autonomy: v, auto_merge: mergesItself(v) }, run))}
                />
                {autonomy.failed && <Failed failure={autonomy.failed} />}
              </Stack>,
              "How far a new goal goes before it stops to ask you.",
            ],
          ]}
        />
      </Paper>
      <Paper p="md" withBorder maw={720} mb="lg" data-testid="my-overrides">
        <Title order={2} size="h4">Planner and spend limits</Title>
        <Text size="sm" c="dimmed" mb="sm">{SAYS.overrides}</Text>
        <Facts
          items={[
            ["Muxxy's tone", <InlineField kind="select" label="Muxxy's tone" value={mine.voice.tone ?? ""} data={choice(["casual", "balanced", "formal"], defaults?.voice?.tone)} showSaved onCommit={(v, run) => saveOverride("voice", { tone: (v || null) as UserSettings["overrides"]["voice"]["tone"] }, run)} />, "How casual or formal the planner sounds when it writes to you."],
            ["Muxxy's level of detail", <InlineField kind="select" label="Muxxy's detail" value={mine.voice.detail ?? ""} data={choice(["low", "medium", "high"], defaults?.voice?.detail)} showSaved onCommit={(v, run) => saveOverride("voice", { detail: (v || null) as UserSettings["overrides"]["voice"]["detail"] }, run)} />, "How much the planner says in each plan."],
            ["Spend limit, small task", sizeLimit("Spend limit of a small task", mine.budgets.small, defaults?.budgets?.small, (v, run) => saveOverride("budgets", { small: v }, run)), "The most a small task may spend."],
            ["Spend limit, medium task", sizeLimit("Spend limit of a medium task", mine.budgets.medium, defaults?.budgets?.medium, (v, run) => saveOverride("budgets", { medium: v }, run)), "The most a medium task may spend."],
            ["Spend limit, large task", sizeLimit("Spend limit of a large task", mine.budgets.large, defaults?.budgets?.large, (v, run) => saveOverride("budgets", { large: v }, run)), "The most a large task may spend."],
            ["Spend limit, one planning run", limit("Spend limit of one planning run", mine.planning.max_usd, defaults?.planning?.max_usd, (v, run) => saveOverride("planning", { max_usd: v }, run)), "The most one planning run may spend."],
            ["Planner spending without asking", limit("Spend limit of planning the planner starts by itself", mine.planning.max_unasked_usd, defaults?.planning?.max_unasked_usd, (v, run) => saveOverride("planning", { max_unasked_usd: v }, run)), "The most the planner may spend on planning it starts by itself."],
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
                onCommit={async (v, run) => {
                  const appearance = (v ?? "system") as UserSettings["appearance"];
                  await save((s) => ({ ...s, appearance }), run);
                  setColorScheme(appearance === "system" ? "auto" : appearance);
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
                onCommit={(on, run) => {
                  if (on && typeof Notification !== "undefined" && Notification.permission === "default") void Notification.requestPermission();
                  return save((s) => ({ ...s, notifications: on }), run);
                }}
              />,
              "Whether your browser alerts you when a goal needs you or is met.",
            ],
          ]}
        />
      </Paper>
      <UnderstoodSection />
    </>
  );
}
