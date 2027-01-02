import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { StateLabel } from "../../components/StateLabel";
import { Anchor, Autocomplete, Badge, Button, Group, Paper, Stack, Text, Tooltip } from "@mantine/core";
import { getIn } from "../config/staging";
import { useAccess } from "../../access";
import { api, type Tracker, type TrackerSetting } from "../../api";
import { InlineField } from "../../components/InlineField";
import { PickedName, Unreadable } from "../../components/PickedName";
import { ErrorAlert, LabelTip } from "../../components/ui";
import { openText } from "../../components/ReadFailed";
import { useData } from "../../data";
import { changed, Reasons, stageOptional, type Staging } from "../config/ConfigViews";
import { OWN } from "./refs";
import { everyWords } from "../../display";
import { Notice } from "../../components/Notice";
import { secretManager } from "../admin/secretManager";

// The Issue trackers configuration: every tracker the meta-harness supports, as its adapter describes it. One
// is set up by filling in its settings, and one of those set up is the default, which a new goal uses unless it
// names another. A goal keeps the tracker it was created with. A sign-in is never here: it is the deployment's
// secrets, and each tracker says whether its sign-in is there.

const STATUSES: [string, string][] = [
  ["todo", "To do"],
  ["in_progress", "In progress"],
  ["in_review", "In review"],
  ["done", "Done"],
];

export function TrackersView({ staging: s }: { staging: Staging }) {
  const { data, error } = useData(api.trackers());
  const supported = data?.trackers ?? null;

  if (error && !supported) return <ErrorAlert error={`The issue trackers could not be loaded: ${openText(error)}.`} />;
  if (!supported) return null;
  const setUp: Record<string, any> = s.document.trackers ?? {};
  // With no tracker set up, new goals use none.
  const chosen: string = Object.keys(setUp).length ? (s.document.default ?? "github") : OWN;
  return (
    <Stack gap="md">
      <Reasons reasons={s.reasons("default")} />
      <Text size="sm">
        <Anchor component={Link} to="/trackers/stuck-follow-ups">Stuck follow-ups</Anchor>: follow-up issues Muxxy filed that wait before their pick-up status. You move or close each one.
      </Text>
      <Paper p="md" data-testid="tracker-label">
        <Stack gap={4}>
          <Text fw={600} component="div"><LabelTip label="Label on Muxxy's issues" info="The label Muxxy puts on every issue it creates or changes." /></Text>
          <InlineField
            kind="text"
            label="Label on Muxxy's issues"
            value={s.document.label ?? ""}
            monospace
            empty={<Text size="sm" ff="monospace">ai:muxxy</Text>}
            placeholder="ai:muxxy"
            changed={changed(s, ["label"])}
            reasons={s.reasons("label")}
            readOnly={s.readOnly}
            onCommit={(v) => stageOptional(s, ["label"], v.trim())}
          />
          <Text size="sm" c="dimmed">
            Muxxy puts this label on every issue it creates or changes. No spaces. If you leave it empty, the label is ai:muxxy.
          </Text>
        </Stack>
      </Paper>
      {supported.map((tracker) => {
        // The choice of no tracker has nothing to set up or remove: it is only ever the default, or not.
        const builtIn = !!tracker.built_in;
        const settings = setUp[tracker.scheme];
        const isSetUp = builtIn || settings !== undefined;
        const isDefault = chosen === tracker.scheme;
        return (
          <Paper key={tracker.scheme} p="md" data-testid={`tracker-${tracker.scheme}`}>
            <Group justify="space-between" align="flex-start" wrap="wrap" gap="sm">
              <Stack gap={4} style={{ flex: "1 1 360px" }}>
                <Group gap="md">
                  <Text fw={600}>{tracker.title}</Text>
                  {isDefault && <StateLabel state="info">Default for new goals</StateLabel>}
                  {!builtIn && <StateLabel state={isSetUp ? "good" : "info"}>{isSetUp ? "Set up" : "Not set up"}</StateLabel>}
                  {isSetUp && tracker.credentials.length > 0 && (
                    <StateLabel state={tracker.signed_in ? "good" : "warn"}>{tracker.signed_in ? "Signed in" : "Sign-in missing"}</StateLabel>
                  )}
                </Group>
                <Text size="sm" c="dimmed">{tracker.description}</Text>
              </Stack>
              {!s.readOnly && (
                <Group gap="xs">
                  {!isSetUp && (
                    <Button size="xs" variant="light" onClick={() => s.stage(["trackers", tracker.scheme], blank(tracker))}>
                      Set up {tracker.title}
                    </Button>
                  )}
                  {isSetUp && !isDefault && (
                    <Button size="xs" variant="light" onClick={() => s.stage(["default"], tracker.scheme)}>Make default</Button>
                  )}
                  {isSetUp && !isDefault && !builtIn && (
                    <Tooltip label="Goals that use it keep their issues, and stop reading new ones from it" multiline w={260}>
                      <Button size="xs" variant="subtle" color="red" onClick={() => s.stage(["trackers", tracker.scheme], undefined)}>
                        Remove
                      </Button>
                    </Tooltip>
                  )}
                </Group>
              )}
            </Group>
            {isSetUp && tracker.credentials.length > 0 && !tracker.signed_in && (
              <NoSignIn tracker={tracker} />
            )}
            {isSetUp && tracker.signed_in && tracker.login && <SignIn tracker={tracker} />}
            <Reasons reasons={s.reasons(`tracker:${tracker.scheme}`)} />
            {isSetUp && tracker.goal_settings.length > 0 && (
              <Text size="sm" c="dimmed" mt="sm">
                You choose these for each goal when you create it: {tracker.goal_settings.map((g) => g.label).join("; ")}.
              </Text>
            )}
            {isSetUp && tracker.settings.length > 0 && (
              <Stack gap="sm" mt="md">
                {tracker.settings.map((setting) => (
                  <div key={setting.name}>
                    <Text size="sm" fw={500}>
                      <LabelTip label={setting.label} info={tipOf(setting, tracker)} />
                      {setting.required && <Text span c="red"> *</Text>}
                    </Text>
                    <Text size="sm" c="dimmed" mb={4}>{setting.help}</Text>
                    <SettingField staging={s} tracker={tracker} setting={setting} path={["trackers", tracker.scheme, setting.name]} value={settings?.[setting.name]} />
                  </div>
                ))}
              </Stack>
            )}
          </Paper>
        );
      })}
    </Stack>
  );
}

// A tracker set up with no sign-in: what is missing, and where it goes. Only whoever reads the Google Cloud page is
// told which project the deployment runs in, which the link needs.
function NoSignIn({ tracker }: { tracker: Tracker }) {
  const reads = useAccess().reads("cloud");
  const project = useData(reads ? api.cloud() : null).data?.project;
  return (
    <Notice
      tone="ask"
      mt="sm"
      p="xs"
      title={`${tracker.title} has no sign-in yet`}
      action={project ? <Button size="xs" variant="default" component="a" href={secretManager(project)} target="_blank" rel="noopener noreferrer">Open Secret Manager</Button> : { none: "elsewhere" }}
    >
      <Text size="sm">
        Missing: <Text span ff="monospace">{tracker.missing_credentials.join(", ")}</Text>. A sign-in is a secret, so you set it
        outside this page: add each as a secret of the deployment (Secret Manager), then deploy. Until then a goal that
        uses {tracker.title} can't read its issues.
      </Text>
    </Notice>
  );
}

// Who Muxxy signs in to the tracker as, and what that account can't do there, from the planner's last check. A
// tracker with no sign-in of Muxxy's own shows nothing. Only what the account lacks is something to grant: a place
// that could not be checked says why, apart from it.
function SignIn({ tracker }: { tracker: Tracker }) {
  const login = tracker.login;
  if (!login || (!login.account && !login.failed && login.missing.length === 0 && login.unchecked.length === 0)) return null;
  return (
    <Stack gap={4} mt="sm" data-testid="tracker-login">
      {login.account && (
        <Text size="sm">
          Muxxy signs in as {login.account.name}
          {login.account.person ? `, a person's own account, so what Muxxy writes in ${tracker.title} shows under their name.` : "."}
        </Text>
      )}
      {login.failed && <Text size="sm" c="dimmed">Muxxy couldn't check its sign-in: {login.failed}</Text>}
      {login.missing.length > 0 && (
        <Notice tone="ask" p="xs" title={`Muxxy's ${tracker.title} account can't do everything Muxxy needs`} action={{ none: "elsewhere" }}>
          <Stack gap={4}>
            {login.missing.map((line) => (
              <Text key={line} size="sm">{line}</Text>
            ))}
            <Text size="sm">A {tracker.title} admin grants these.</Text>
          </Stack>
        </Notice>
      )}
      {login.unchecked.map((line) => (
        <Text key={line} size="sm" c="dimmed">{line}</Text>
      ))}
      <Text size="sm" c="dimmed">
        Muxxy checks its sign-in {everyWords(login.every_seconds * 1000)}, and when you save this page.
      </Text>
    </Stack>
  );
}

// What a setting decides, in a phrase: the tracker's own help, or a plain line when it has none.
function tipOf(setting: TrackerSetting, tracker: Tracker): string {
  return setting.help?.trim() || `The ${setting.label.toLowerCase()} Muxxy uses in ${tracker.title}.`;
}

// A tracker's settings as they start: each required one empty, for the operator to fill in.
function blank(tracker: Tracker): Record<string, unknown> {
  const start: Record<string, unknown> = {};
  for (const setting of tracker.settings) {
    if (setting.required) start[setting.name] = setting.kind === "entries" ? {} : "";
  }
  return start;
}

// One setting, at its place in the document. scope: what it belongs to, such as the project whose setting it
// is, which the tracker's list of choices for it is asked by.
function SettingField(props: { staging: Staging; tracker: Tracker; setting: TrackerSetting; path: string[]; value: any; scope?: Record<string, string> }) {
  const { staging: s, tracker, setting, value, path } = props;
  if (setting.kind === "entries") return <EntriesSetting staging={s} tracker={tracker} setting={setting} path={path} value={value} />;
  if (setting.kind === "entry_of") return <EntryOfSetting staging={s} tracker={tracker} setting={setting} path={path} value={value} />;
  if (setting.kind === "statuses") return <StatusNames staging={s} tracker={tracker} path={path} value={value} scope={props.scope} />;
  if (setting.kind === "choice") return <ChoiceSetting staging={s} tracker={tracker} setting={setting} path={path} value={value} scope={props.scope} />;
  return (
    <InlineField
      kind="text"
      label={`${tracker.title}: ${setting.label}`}
      value={typeof value === "string" ? value : ""}
      empty={<Text size="sm" c="dimmed">{setting.required ? "Not set yet" : "The default"}</Text>}
      changed={changed(s, path)}
      readOnly={s.readOnly}
      onCommit={(v) => (setting.required ? s.stage(path, v.trim()) : stageOptional(s, path, v.trim()))}
    />
  );
}

// What the tracker's site has for a setting (GET /v1/trackers/{scheme}/choices/{setting}), read when the page
// opens: null until it arrives. labels: each one's name, for a choice shown by more than its value (a project's
// name beside its key). The list needs the tracker's saved settings and its sign-in, so it can fail.
function useChoices(scheme: string, setting: string, scope?: Record<string, string>): { known: string[] | null; labels: Record<string, string>; error: string | null } {
  const { data, error } = useData(api.trackerChoiceList(scheme, setting, scope));
  const choices = data ? (data.choices ?? []) : null;
  const known = useMemo(() => choices?.map((c) => c.value) ?? null, [choices]);
  const labels = useMemo(() => Object.fromEntries((choices ?? []).map((c) => [c.value, c.label])), [choices]);
  return { known, labels, error: data ? null : error };
}

// The list's own spelling of a name, whatever capitals it was typed in; undefined when the list has none.
function onSite(known: string[] | null, name: string): string | undefined {
  return (known ?? []).find((k) => k.toLowerCase() === name.trim().toLowerCase());
}

// Whose list a scoped setting's choices are: the project it belongs to, else the tracker.
function whose(tracker: Tracker, scope?: Record<string, string>): string {
  return Object.values(scope ?? {})[0] ?? tracker.title;
}

// One setting the tracker lists the choices for, such as a project's issue type.
function ChoiceSetting(props: { staging: Staging; tracker: Tracker; setting: TrackerSetting; path: string[]; value: any; scope?: Record<string, string> }) {
  const { staging: s, tracker, setting } = props;
  const { known, error } = useChoices(tracker.scheme, setting.name, props.scope);
  const what = setting.label.toLowerCase();
  const where = whose(tracker, props.scope);
  return (
    <Stack gap={6}>
      <PickedName
        label={`${where}: ${setting.label}`}
        what={what}
        where={where}
        value={typeof props.value === "string" ? props.value : ""}
        empty={setting.required ? "Not set yet" : setting.empty || "The default"}
        changed={changed(s, props.path)}
        readOnly={s.readOnly}
        known={known}
        unreadable={error}
        testId={`choice-unknown-${setting.name}`}
        onCommit={(name) => (setting.required ? s.stage(props.path, name) : stageOptional(s, props.path, name || undefined))}
      />
      <Unreadable what={`${what}s`} error={error} />
    </Stack>
  );
}

// A project's own name for each status of ours, each picked from the statuses of that project's workflows.
function StatusNames(props: { staging: Staging; tracker: Tracker; path: string[]; value: any; scope?: Record<string, string> }) {
  const { staging: s, tracker, path } = props;
  const names: Record<string, string> = props.value && typeof props.value === "object" ? props.value : {};
  const { known, error } = useChoices(tracker.scheme, "statuses", props.scope);
  const where = whose(tracker, props.scope);
  return (
    <Stack gap={6}>
      <Group gap="lg" align="flex-start">
        {STATUSES.map(([status, label]) => (
          <div key={status}>
            <Text size="xs" c="dimmed">{label}</Text>
            <PickedName
              label={`${where}'s status for ${label.toLowerCase()}`}
              what="status"
              where={where}
              value={names[status] ?? ""}
              empty="The default"
              changed={changed(s, [...path, status])}
              readOnly={s.readOnly}
              known={known}
              unreadable={error}
              testId={`status-unknown-${status}`}
              onCommit={(name) => {
                const next = { ...names, [status]: name };
                if (!name) delete next[status];
                stageOptional(s, path, Object.keys(next).length ? next : undefined);
              }}
            />
          </div>
        ))}
      </Group>
      <Unreadable what="status names" error={error} />
    </Stack>
  );
}

// A list the operator adds to, each entry picked from what the tracker lists and holding settings of its own:
// the Jira projects the meta-harness works in, each with its issue type and status names. An entry is added by
// picking it, never by typing a key the tracker does not have. The first added becomes the default, since one
// is required; the default cannot be removed until another is.
function EntriesSetting(props: { staging: Staging; tracker: Tracker; setting: TrackerSetting; path: string[]; value: any }) {
  const { staging: s, tracker, setting, path } = props;
  const entries: Record<string, any> = props.value && typeof props.value === "object" ? props.value : {};
  const { known, labels, error } = useChoices(tracker.scheme, setting.name);
  const [adding, setAdding] = useState("");
  const [refused, setRefused] = useState<string | null>(null);
  const one = setting.entry || "entry";
  // The setting that names one of these entries as the default, and what it holds now.
  const picks = tracker.settings.find((other) => other.kind === "entry_of" && other.of === setting.name);
  const base = path.slice(0, -1);
  const chosen = picks ? getIn(s.document, [...base, picks.name]) : undefined;
  // Settings for the whole tracker from before entries were listed, which a first entry takes over.
  const before = Object.fromEntries((setting.settings ?? []).map((sub) => [sub.name, getIn(s.document, [...base, sub.name])]).filter(([, v]) => v !== undefined));

  function add() {
    const typed = adding.trim();
    const key = known?.find((k) => labels[k] === typed) ?? onSite(known, typed) ?? typed.toUpperCase();
    if (!key) return;
    if (entries[key] !== undefined) return setRefused(`${key} is already listed`);
    if (known?.length && !known.includes(key)) return setRefused(`${tracker.title} has no ${one} ${key} that its sign-in can see: pick one from the list`);
    const first = Object.keys(entries).length === 0;
    s.stage([...path, key], first ? before : {});
    if (first) for (const name of Object.keys(before)) s.stage([...base, name], undefined);
    if (picks && !chosen) s.stage([...base, picks.name], key);
    setAdding("");
    setRefused(null);
  }

  return (
    <Stack gap="sm">
      {Object.keys(before).length > 0 && (
        <Text size="xs" c="orange" data-testid={`entries-before-${setting.name}`}>
          This setup is from before {setting.label.toLowerCase()} were listed: its {(setting.settings ?? []).filter((sub) => before[sub.name] !== undefined).map((sub) => sub.label.toLowerCase()).join(" and ")} apply to every {one}. The first {one} you add gets these settings.
        </Text>
      )}
      {Object.keys(entries).length === 0 && <Text size="sm" c="dimmed">None yet. Add the first below.</Text>}
      {Object.entries(entries).map(([key, entry]) => (
        <Paper key={key} p="sm" withBorder data-testid={`entry-${key}`}>
          <Group justify="space-between" align="center" mb="xs">
            <Group gap="xs">
              <Text fw={600} size="sm">{labels[key] ?? key}</Text>
              {chosen === key && <Badge size="sm" variant="light" tt="none">Default</Badge>}
              {known?.length && !known.includes(key) ? <Text size="xs" c="orange">{tracker.title} has no {one} {key} that its sign-in can see</Text> : null}
            </Group>
            {!s.readOnly && (
              <Tooltip label={chosen === key ? `You can't remove the default ${one}. Make another the default first.` : `Stop working in ${key}. Close every goal that uses it first.`}>
                <Button size="xs" variant="subtle" color="red" disabled={chosen === key} onClick={() => s.stage([...path, key], undefined)} aria-label={`Remove ${key}`}>
                  Remove
                </Button>
              </Tooltip>
            )}
          </Group>
          <Stack gap="sm">
            {(setting.settings ?? []).map((sub) => (
              <div key={sub.name}>
                <Text size="sm" fw={500} component="div"><LabelTip label={sub.label} info={tipOf(sub, tracker)} /></Text>
                <Text size="sm" c="dimmed" mb={4}>{sub.help}</Text>
                <SettingField staging={s} tracker={tracker} setting={sub} path={[...path, key, sub.name]} value={entry?.[sub.name]} scope={{ [one]: key }} />
              </div>
            ))}
          </Stack>
        </Paper>
      ))}
      {!s.readOnly && (
        <Stack gap={4}>
          <Group gap="xs" align="flex-end">
            <Autocomplete
              aria-label={`Add a ${one}`}
              size="xs"
              w={320}
              placeholder={known === null && !error ? "Loading…" : known?.length ? `Pick a ${one} to add` : `Type the ${one}'s key`}
              value={adding}
              onChange={(v) => {
                setAdding(v);
                setRefused(null);
              }}
              data={(known ?? []).filter((k) => entries[k] === undefined).map((k) => labels[k] ?? k)}
              error={!!refused}
              maxDropdownHeight={260}
              onKeyDown={(e) => {
                if (e.key === "Enter") add();
              }}
            />
            <Button size="xs" variant="light" onClick={add} disabled={!adding.trim()}>Add {one}</Button>
          </Group>
          {refused && <Text size="xs" c="red" role="alert">{refused}</Text>}
          <Unreadable what={`${one}s`} error={error} />
        </Stack>
      )}
    </Stack>
  );
}

// One of the entries of another setting, such as the default project among the projects listed. It is chosen
// from them, so it cannot name one that is not there, and it is never cleared: one is required.
function EntryOfSetting(props: { staging: Staging; tracker: Tracker; setting: TrackerSetting; path: string[]; value: any }) {
  const { staging: s, tracker, setting, path } = props;
  const listed = Object.keys(getIn(s.document, [...path.slice(0, -1), setting.of ?? ""]) ?? {});
  const value = typeof props.value === "string" && props.value ? props.value : null;
  const data = value && !listed.includes(value) ? [...listed, value] : listed;
  return (
    <Stack gap={4}>
      <InlineField
        kind="select"
        label={`${tracker.title}: ${setting.label}`}
        value={value}
        data={data}
        empty={<Text size="sm" c={setting.required ? "red" : "dimmed"}>{listed.length ? "Not chosen yet" : "Add one above first"}</Text>}
        changed={changed(s, path)}
        readOnly={s.readOnly}
        onCommit={(v) => (v ? s.stage(path, v) : undefined)}
      />
      {value && !listed.includes(value) && <Text size="xs" c="orange">{value} is not one of those listed: choose one that is</Text>}
    </Stack>
  );
}
