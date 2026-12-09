import { useEffect, useState, type ReactNode } from "react";
import { Said } from "../../components/Said";
import { Anchor, Badge, Group, Stack, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { api } from "../../api";
import { InlineField } from "../../components/InlineField";
import { PickedName, Unreadable } from "../../components/PickedName";
import { errorText } from "../../components/ReadFailed";
import { Facts } from "../../components/ui";
import { adminApi } from "../admin/api";
import { AUTONOMY, AutonomyPicker, type Autonomy } from "../goals/autonomy";
import { changed, type Staging } from "./ConfigViews";
import { setIn } from "./staging";
import { notMoved, type Answer } from "../../client";

// The label each System health issue gets unless the sysadmin picks another (config/system_health.json).
export const SHIPPED_LABEL = "muxxy-sysadmin-system-health";

// Settings the kind no longer has (health/settings.py's REMOVED). The planner ignores them in a stored document;
// the next save here drops them.
export const REMOVED = ["repo", "autonomy", "auto_merge", "goal_budget", "goal_budget_mode"];

// The staging with every change also dropping the removed settings, so the next save leaves them out.
function droppingRemoved(s: Staging): Staging {
  if (!REMOVED.some((key) => key in s.document)) return s;
  const without = (doc: Record<string, any>) => Object.fromEntries(Object.entries(doc).filter(([key]) => !REMOVED.includes(key)));
  return { ...s, stage: (path, value) => s.stage([], without(setIn(s.document, path, value))) };
}

type Choice = { value: string; label: string };
// A list a service gives: null while it loads; error says why it could not be read. none: there is no list to
// read, as for a tracker with no projects, so the value is typed.
type List = { choices: Choice[] | null; error: string | null; none?: boolean };

// Reads a list when what it depends on changes; key "" reads nothing: there is no list.
// The schedule as shipped (config/system_health.json), which a document that names none uses.
const SCHEDULE = { timezone: "America/Chicago", off_hours: { from: 19, to: 5 }, quiet: { from: 0, to: 4 } };
type Schedule = typeof SCHEDULE;
// Each hour of the day as people say it, as health/schedule.py's `clock` does.
const hourName = (hour: number) => (hour === 0 ? "midnight" : hour === 12 ? "noon" : `${hour % 12} ${hour < 12 ? "AM" : "PM"}`);
const HOURS = Array.from({ length: 24 }, (_, hour) => ({ value: String(hour), label: hourName(hour) }));
// Every time zone the browser knows, with the shipped one first for a browser that lists none.
const ZONES: string[] = Array.from(new Set([SCHEDULE.timezone, ...((Intl as any).supportedValuesOf?.("timeZone") ?? [])]));

// What the lines being edited would make high among this week's defects, before they are saved.
function HighPreview({ high }: { high?: Record<string, unknown> }) {
  const [per_day, spread, hours] = ["per_day", "spread", "hours"].map((line) => Number(high?.[line]));
  const valid = [per_day, spread, hours].every((n) => Number.isInteger(n) && n >= 1);
  const [found, setFound] = useState<Answer<ReturnType<typeof adminApi.healthPreview>> | null>(null);
  useEffect(() => {
    if (!valid) {
      setFound(null);
      return;
    }
    let stale = false;
    notMoved(adminApi.healthPreview({ per_day, spread, hours })).then((r) => !stale && setFound(r), () => !stale && setFound(null));
    return () => {
      stale = true;
    };
  }, [valid, per_day, spread, hours]);
  if (!found) return null;
  const n = found.high.length;
  return (
    <Stack gap={2} data-testid="high-preview">
      <Text size="sm" c="dimmed">
        {found.defects === 0
          ? "No defects this week to try these values on."
          : `With these values, ${n} of this week's ${found.defects} ${found.defects === 1 ? "defect is" : "defects are"} high${n ? ":" : "."}`}
      </Text>
      {!!found.earlier && (
        <Text size="sm" c="dimmed" data-testid="high-earlier">
          {found.earlier === 1 ? "1 more is" : `${found.earlier} more are`} high now from earlier. A defect stays high for a day after it goes quiet.
        </Text>
      )}
      {found.high.slice(0, 5).map((p) => (
        <Anchor key={p.signature} component={Link} to="/sysadmin/health" size="sm" lineClamp={1}>
          {p.service}: <Said raw={p.says} inline />
        </Anchor>
      ))}
      {n > 5 && <Text size="sm" c="dimmed">and {n - 5} more</Text>}
    </Stack>
  );
}

function useList(key: string, read: () => Promise<Choice[]>): List {
  const [list, setList] = useState<List>({ choices: null, error: null });
  useEffect(() => {
    if (!key) {
      setList({ choices: null, error: null, none: true });
      return;
    }
    let stale = false;
    setList({ choices: null, error: null });
    read().then(
      (choices) => !stale && setList({ choices, error: null }),
      (err) => !stale && setList({ choices: null, error: errorText(err) }),
    );
    return () => {
      stale = true;
    };
    // read is rebuilt each render; key says when what it reads changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return list;
}

// A value picked from a service's list. A saved value the list lacks is marked. When the list cannot be read,
// the field says why and takes a typed value. With no list, or an empty one, the value is typed.
function ListField(props: {
  label: string;
  what: string;
  where: string;
  path: string[];
  staging: Staging;
  list: List;
  empty: string;
  // An empty value is allowed: it can be cleared.
  optional?: boolean;
  onCommit?: (value: string) => void;
}) {
  const { staging: s, list, path } = props;
  const value: string = s.document[path[0]] ?? "";
  const commit = props.onCommit ?? ((v: string) => s.stage(path, v));
  const reasons = s.reasons(path[0]);
  if (list.error || list.none || list.choices?.length === 0) {
    return (
      <Stack gap={4}>
        <PickedName
          label={props.label}
          what={props.what}
          where={props.where}
          value={value}
          empty={props.empty}
          known={list.error ? null : (list.choices?.map((c) => c.value) ?? null)}
          unreadable={list.error}
          testId={`unlisted-${path[0]}`}
          changed={changed(s, path)}
          readOnly={s.readOnly}
          onCommit={commit}
        />
        <Unreadable what={`${props.what}s`} error={list.error} />
        {reasons.map((r) => <Text key={r} size="xs" c="red">{r}</Text>)}
      </Stack>
    );
  }
  const choices = list.choices ?? [];
  const named = choices.find((c) => c.value === value);
  return (
    <Stack gap={4}>
      <InlineField
        kind="select"
        label={props.label}
        value={value || null}
        data={choices}
        searchable
        clearable={props.optional}
        placeholder={list.choices === null ? "Loading…" : choices.length ? `Pick ${/^[aeiou]/i.test(props.what) ? "an" : "a"} ${props.what}` : `No ${props.what} to pick`}
        display={value ? <Text size="sm">{named?.label ?? value}</Text> : <Text size="sm" c="dimmed">{props.empty}</Text>}
        changed={changed(s, path)}
        reasons={reasons}
        readOnly={s.readOnly}
        onCommit={(v) => commit(v ?? "")}
      />
      {list.choices !== null && value && !named ? (
        <Text size="xs" c="orange" data-testid={`unlisted-${path[0]}`}>{props.where} has no {props.what} {value}</Text>
      ) : null}
    </Stack>
  );
}

const FILE_ISSUES = [
  { value: "ask", label: "Ask me first" },
  { value: "automatic", label: "File it on its own" },
];
const AUTO_START = [
  { value: "off", label: "Wait for me" },
  { value: "high", label: "Start a fix for each high defect" },
];

// An amount as the document keeps it: dollars and cents, as text.
const dollars = (v: number | null) => (v === null ? undefined : v.toFixed(2));

// The sysadmin's System health settings: whether Muxxy files and fixes its own defects, where their issues go,
// when a defect is high, and what a fix may spend and do. Each value that must match a list is picked from it.
// A fix goes to Muxxy's own repo, and its budget is the task policy's max_goal_usd: neither is set here.
export function SystemHealthView({ staging }: { staging: Staging }) {
  const s = droppingRemoved(staging);
  const doc = s.document;
  const tracker: string = doc.tracker ?? "";
  const project: string = doc.project ?? "";
  // A saved level the scale lacks shows as Standard, with the refusal that names it beside the picker.
  const level: Autonomy = doc.level in AUTONOMY ? doc.level : "standard";

  // The repo Muxxy runs from, as the planner reads it; empty while the registry lacks it.
  const ownRepo = useList("own_repo", () => notMoved(adminApi.health()).then((r) => (r.repo ? [{ value: r.repo, label: r.repo }] : [])));
  const repo = ownRepo.choices?.[0]?.value ?? "";

  // The trackers set up, each with whether a goal on it names a project (Jira does).
  const [projectTrackers, setProjectTrackers] = useState<string[] | null>(null);
  const trackers = useList("trackers", () =>
    notMoved(api.trackers()).then((r) => {
      const offered = r.trackers.filter((t) => t.configured || t.built_in);
      setProjectTrackers(offered.filter((t) => t.goal_settings.some((g) => g.name === "project")).map((t) => t.scheme));
      return offered.map((t) => ({ value: t.scheme, label: t.title }));
    }),
  );
  // While the trackers cannot be read, a saved project is still shown.
  const takesProject = projectTrackers ? projectTrackers.includes(tracker) : !!project;
  const projects = useList(takesProject ? `project:${tracker}` : "", () => notMoved(api.trackerChoiceList(tracker, "project")).then((r) => r.choices));
  const issueTypes = useList(takesProject && project ? `issue_type:${tracker}:${project}` : "", () => notMoved(api.trackerChoiceList(tracker, "issue_type", { project })).then((r) => r.choices));
  const scope: Record<string, string> = project ? { project } : repo ? { repo } : {};
  const people = useList(Object.keys(scope).length ? `assignee:${tracker}:${project}:${repo}` : "", () => notMoved(api.trackerChoiceList(tracker, "assignee", scope)).then((r) => r.choices));
  const labels = useList(`labels:${tracker}:${project}`, () =>
    notMoved(api.labels(undefined, { tracker, settings: project ? { project } : undefined })).then((r) =>
      [...new Set([SHIPPED_LABEL, ...r.labels.map((l) => l.label)])].map((label) => ({ value: label, label })),
    ),
  );
  const where = project || tracker;
  // While no one is picked: the sysadmin's own account, which the planner matches by email.
  const [matched, setMatched] = useState<{ account: string; matched: boolean } | null>(null);
  useEffect(() => {
    let stale = false;
    notMoved(adminApi.healthAssignee()).then((found) => !stale && setMatched(found), () => !stale && setMatched(null));
    return () => {
      stale = true;
    };
  }, [tracker, project]);
  // Another tracker or project has its own issue types and people: the old ones are cleared with the change.
  const elsewhere = { project: "", issue_type: "", assignee: "" };
  const suggesting = doc.suggestions !== false;
  const schedule: Schedule = { ...SCHEDULE, ...(doc.schedule ?? {}), off_hours: { ...SCHEDULE.off_hours, ...(doc.schedule?.off_hours ?? {}) }, quiet: { ...SCHEDULE.quiet, ...(doc.schedule?.quiet ?? {}) } };

  return (
    <Facts
      items={[
        [
          "Suggestions",
          <InlineField
            kind="switch"
            label="Suggest fixes for Muxxy's own defects"
            nameByLabel
            value={suggesting}
            switchLabel={suggesting ? "On" : "Off: Muxxy lists problems, and files or starts nothing"}
            changed={changed(s, ["suggestions"])}
            reasons={s.reasons("suggestions")}
            readOnly={s.readOnly}
            onCommit={(on) => s.stage(["suggestions"], on)}
          />,
          "On: Muxxy offers to file and fix the defects its own services log.",
        ],
        [
          "Filing an issue",
          <InlineField
            kind="select"
            label="Filing an issue"
            value={doc.file_issues ?? "ask"}
            data={FILE_ISSUES}
            changed={changed(s, ["file_issues"])}
            reasons={s.reasons("file_issues")}
            readOnly={s.readOnly}
            onCommit={(v) => v && s.stage(["file_issues"], v)}
          />,
          "Applies to high defects.",
        ],
        [
          "Starting a fix",
          <InlineField
            kind="select"
            label="Starting a fix"
            value={doc.auto_start ?? "off"}
            data={AUTO_START}
            changed={changed(s, ["auto_start"])}
            reasons={s.reasons("auto_start")}
            readOnly={s.readOnly}
            onCommit={(v) => v && s.stage(["auto_start"], v)}
          />,
          "Applies to a high defect once its issue is filed.",
        ],
        [
          "Issue tracker",
          <Group gap="lg" align="flex-start">
            <ListField
              label="Issue tracker"
              what="tracker"
              where="Muxxy"
              path={["tracker"]}
              staging={s}
              list={trackers}
              empty="Not set"
              onCommit={(v) => v !== tracker && s.stage([], { ...doc, ...elsewhere, tracker: v })}
            />
            {takesProject && (
              <ListField
                label="Project"
                what="project"
                where={tracker}
                path={["project"]}
                staging={s}
                list={projects}
                empty="Not set"
                onCommit={(v) => v !== project && s.stage([], { ...doc, ...elsewhere, project: v })}
              />
            )}
          </Group>,
          "Muxxy files each System health issue here.",
        ],
        // A tracker with no projects has no issue types either.
        ...(takesProject
          ? [
              [
                "Issue type",
                <ListField label="Issue type" what="issue type" where={where} path={["issue_type"]} staging={s} list={issueTypes} empty="Not set" />,
                "Muxxy files each System health issue as this type.",
              ] as [string, ReactNode, string],
            ]
          : []),
        [
          "Label",
          <ListField label="Label" what="label" where={where} path={["label"]} staging={s} list={labels} empty="Not set" />,
          `Each System health issue gets this one label. Muxxy creates ${SHIPPED_LABEL} when the tracker lacks it.`,
        ],
        [
          "Assignee",
          <Stack gap={4}>
            <ListField label="Assignee" what="person" where={where} path={["assignee"]} staging={s} list={people} empty="No one yet" optional />
            {!doc.assignee && matched?.account && (
              <Text size="sm" c="dimmed" data-testid="assignee-matched">
                Goes to {people.choices?.find((p) => p.value === matched.account)?.label ?? "your account"}, matched by your email.
              </Text>
            )}
            {!doc.assignee && matched && !matched.account && (
              <Text size="sm" c="orange" data-testid="assignee-unmatched">
                No account on {where} matches your email. Filing and starting fixes wait until you pick someone.
              </Text>
            )}
          </Stack>,
          "Muxxy assigns each System health issue to this person.",
        ],
        [
          "Repo",
          <Text size="sm" c={repo ? undefined : "dimmed"} data-testid="own-repo">
            {repo || (ownRepo.error ? "Not known: the Muxxy Health page could not be read" : ownRepo.choices === null ? "Loading…" : "Not registered yet")}
          </Text>,
          "A System health goal changes the repo Muxxy runs from. Until you register it under Repos, System health is off.",
        ],
        [
          "When a defect is high",
          // One sentence the lines finish, each with its unit and its time span, as health/rules.py checks them.
          <Stack gap={4} data-testid="high-lines">
            <Text size="sm">A System health defect becomes high priority when any of these is true:</Text>
            {(
              [
                ["per_day", "It happened at least", "times in the last 24 hours"],
                ["spread", "It hit at least", "different tasks or goals in the last 24 hours"],
                ["hours", "It has gone on for", "hours straight (a break under 2 hours still counts)"],
              ] as const
            ).map(([line, before, after]) => (
              <Group key={line} gap={6} wrap="nowrap" align="center">
                <Text size="sm">•</Text>
                <InlineField
                  kind="number"
                  label={`${before} … ${after}`}
                  value={doc.high?.[line] ?? null}
                  min={1}
                  decimalScale={0}
                  display={<Text size="sm">{before} <b>{doc.high?.[line] ?? "not set"}</b> {after}</Text>}
                  changed={changed(s, ["high", line])}
                  reasons={s.reasons(`high.${line}`)}
                  readOnly={s.readOnly}
                  onCommit={(v) => s.stage(["high", line], v ?? undefined)}
                />
              </Group>
            ))}
            <Group gap={6} wrap="nowrap">
              <Text size="sm">•</Text>
              <Text size="sm">The scheduler or run service logged it as an error in the last 24 hours</Text>
            </Group>
            <HighPreview high={doc.high} />
          </Stack>,
        ],
        [
          "Monthly budget",
          <InlineField
            kind="number"
            label="Each month"
            value={doc.monthly_budget === undefined ? null : Number(doc.monthly_budget)}
            min={0.01}
            decimalScale={2}
            prefix="$"
            display={<Text size="sm">Each month: ${doc.monthly_budget ?? "not set"}</Text>}
            changed={changed(s, ["monthly_budget"])}
            reasons={s.reasons("monthly_budget")}
            readOnly={s.readOnly}
            onCommit={(v) => s.stage(["monthly_budget"], dollars(v))}
          />,
          "The most System health may spend in a month on its summaries and on fixes it starts by itself. Each fix goal also has the task policy's limit for one goal.",
        ],
        [
          "Time zone",
          <InlineField
            kind="select"
            label="Time zone"
            value={schedule.timezone}
            data={ZONES.map((zone) => ({ value: zone, label: zone }))}
            searchable
            changed={changed(s, ["schedule", "timezone"])}
            reasons={s.reasons("schedule.timezone")}
            readOnly={s.readOnly}
            onCommit={(v) => s.stage(["schedule"], { ...schedule, timezone: v ?? SCHEDULE.timezone })}
          />,
          "Off hours and Quiet hours are in this time zone.",
        ],
        ...(
          [
            ["off_hours", "Off hours", "Every day in these hours, fix goals may also use task slots no user is using, and their pull requests merge. At other times they use only the slots kept for System health, and nothing merges."],
            ["quiet", "Quiet hours", "Every day in these hours, fix goals may use every task slot, as long as no user's task is running."],
          ] as const
        ).map(([name, label, help]): [string, ReactNode, string] => [
          label,
          <Group gap={6} wrap="nowrap" align="center" data-testid={`schedule-${name}`}>
            {(["from", "to"] as const).map((end) => (
              <Group key={end} gap={6} wrap="nowrap" align="center">
                <Text size="sm">{end === "from" ? "From" : "to"}</Text>
                <InlineField
                  kind="select"
                  label={`${label} ${end}`}
                  value={String(schedule[name][end])}
                  data={HOURS}
                  changed={changed(s, ["schedule", name, end])}
                  reasons={end === "from" ? s.reasons(`schedule.${name}`) : []}
                  readOnly={s.readOnly}
                  onCommit={(v) => s.stage(["schedule"], { ...schedule, [name]: { ...schedule[name], [end]: Number(v ?? schedule[name][end]) } })}
                />
              </Group>
            ))}
          </Group>,
          help,
        ]),
        [
          "Level",
          <Stack gap={4}>
            <AutonomyPicker label="Level" value={level} disabled={s.readOnly} onChange={(v) => s.stage(["level"], v)} />
            {changed(s, ["level"]) && <Badge size="xs" color="yellow" variant="light" tt="none" w="fit-content">not saved</Badge>}
            {s.reasons("level").map((r) => <Text key={r} size="xs" c="red">{r}</Text>)}
          </Stack>,
          "How much a fix goal does without asking. At Assertive and YOLO its pull requests merge on their own.",
        ],
      ]}
    />
  );
}
