import { useCallback, useEffect, useState } from "react";
import { Anchor, Button, Code, Group, Loader, Select, Stack, Table, Text, Textarea, Title } from "@mantine/core";
import { IconFileText } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api } from "../../api";
import { ActionButton } from "../../components/ActionButton";
import { ConfirmButton } from "../../components/ConfirmButton";
import { errorText } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { StateLabel } from "../../components/StateLabel";
import { TaskName } from "../../components/TaskName";
import { DataTable, Empty, ErrorAlert, PageHeader, when } from "../../components/ui";
import { reloadNeeds } from "../overview/needsYou";
import type { HealthList, HealthProblem } from "./api";

// The sysadmin's Health page (docs/specs/system-health.md): each problem the services logged in the last week,
// by kind, defects first and high before normal. A log line is a fact about the deployment, so it is listed
// here and never asked of anyone in Needs you. The planner decides each row's order and buttons.

const KINDS: Record<string, { title: string; label: string }> = {
  defect: { title: "Defects", label: "Defect" },
  setup: { title: "Setup", label: "Setup" },
  outage: { title: "Outages", label: "Outage" },
  work: { title: "Work", label: "Work" },
};
const STATES: Record<string, string> = {
  seen: "Seen",
  suggested: "Suggested for a fix",
  filed: "Issue filed",
  fixing: "Being fixed",
  fix_merged: "Fix merged",
  verified: "Fix verified",
  regressed: "Came back after its fix",
  dismissed: "Dismissed",
};
const HOW_LONG: Record<string, string> = { day: "For a day", week: "For a week", good: "For good" };

// The line that logged it, on GitHub at the deployed commit, when both are known.
function Location({ problem, repo, commit }: { problem: HealthProblem; repo: string; commit: string | null }) {
  if (!problem.path) return null;
  const at = problem.line ? `${problem.path}:${problem.line}` : problem.path;
  if (!repo || !commit) return <Code>{at}</Code>;
  const href = `https://github.com/${repo}/blob/${commit}/${problem.path}${problem.line ? `#L${problem.line}` : ""}`;
  return <Anchor href={href} target="_blank" rel="noreferrer" size="xs" ff="monospace">{at}</Anchor>;
}

// A task or a goal a problem names, by a link to its page.
function Named({ id }: { id: string }) {
  if (id.startsWith("t-")) return <TaskName id={id} size="xs" />;
  return <Anchor component={Link} to={`/goals/${id}`} size="xs">Goal {id}</Anchor>;
}

// A merged fix: its pull request and goal, its deploy or what that waits for, and its verification or return.
function Fix({ fix, goal }: { fix: NonNullable<HealthProblem["fix"]>; goal: string }) {
  const at = (iso: string | null) => (iso ? ` ${when(iso)}` : "");
  return (
    <Stack gap={2} data-testid="health-fix">
      <Text size="xs" component="div">
        {fix.pr_url ? <Anchor href={fix.pr_url} target="_blank" rel="noreferrer" size="xs">Fix</Anchor> : "Fix"} merged{at(fix.merged_at)}
        {goal && <> by <Anchor component={Link} to={`/goals/${goal}`} size="xs">goal {goal}</Anchor></>}
      </Text>
      {fix.deployed_at ? (
        <Text size="xs">Deployed{at(fix.deployed_at)}{fix.deploy_check ? `, when ${fix.deploy_check} passed` : ""}</Text>
      ) : (
        <StateLabel state="info">Waits for its deploy</StateLabel>
      )}
      {fix.deploy_note && <Text size="xs" c="dimmed" component="div"><Said raw={fix.deploy_note} inline /></Text>}
      {fix.verified_at && <StateLabel state="good">{`Verified${at(fix.verified_at)}`}</StateLabel>}
    </Stack>
  );
}

// Why a problem was filed again after a merged fix: it came back after the deploy, or the deploy never passed.
function Refiled({ problem }: { problem: HealthProblem }) {
  if (problem.refiled === "regressed") {
    const times = problem.regressed.seen === 1 ? "once" : `${problem.regressed.seen} times`;
    const first = problem.regressed.at ? `, first ${when(problem.regressed.at)}` : "";
    return <StateLabel state="attention">{`Came back ${times} after its fix was deployed${first}`}</StateLabel>;
  }
  if (problem.refiled === "stale") return <StateLabel state="attention">Its fix merged and never deployed</StateLabel>;
  return null;
}

function Dismiss({ problem, choices, onDone }: { problem: HealthProblem; choices: string[]; onDone: () => Promise<void> }) {
  const [holdFor, setHoldFor] = useState<string | null>(choices.includes("week") ? "week" : choices[0] ?? null);
  const [reason, setReason] = useState("");
  return (
    <ConfirmButton
      size="xs"
      variant="default"
      label="Dismiss"
      title="Dismiss this problem?"
      says={
        <Stack gap="sm">
          <Text size="sm">Muxxy stops suggesting a fix for it. It comes back when the time you pick ends, or when it turns high priority before then. One dismissed for good stays dismissed.</Text>
          <Select label="How long" data={choices.map((value) => ({ value, label: HOW_LONG[value] ?? value }))} value={holdFor} onChange={setHoldFor} allowDeselect={false} />
          <Textarea label="Why" value={reason} onChange={(e) => setReason(e.currentTarget.value)} autosize minRows={2} />
        </Stack>
      }
      confirm="Dismiss"
      onConfirm={async () => {
        await api.dismissProblem(problem.signature, holdFor ?? "", reason);
        await onDone();
      }}
    />
  );
}

// The value that gives a problem's kind back to the rules, offered once a sysadmin chose one.
const RULES = "rules";

// A kind a sysadmin has not chosen shows as the rules' kind, unpicked, so picking that same kind pins it.
function KindPicker({ problem, kinds, onDone, onError }: { problem: HealthProblem; kinds: string[]; onDone: () => Promise<void>; onError: (text: string) => void }) {
  const [busy, setBusy] = useState(false);
  const label = (kind: string) => KINDS[kind]?.label ?? kind;
  const data = kinds.map((value) => ({ value, label: label(value) }));
  return (
    <Select
      size="xs"
      w={150}
      aria-label="Kind"
      data={problem.kind_chosen ? [...data, { value: RULES, label: "As the rules decide" }] : data}
      value={problem.kind_chosen ? problem.kind : null}
      placeholder={`${label(problem.kind)}, by the rules`}
      allowDeselect={false}
      disabled={busy}
      rightSection={busy ? <Loader size={12} /> : undefined}
      onChange={async (kind) => {
        if (!kind || (problem.kind_chosen && kind === problem.kind)) return;
        setBusy(true);
        try {
          await api.setProblemKind(problem.signature, kind === RULES ? null : kind);
          await onDone();
        } catch (err) {
          onError(errorText(err));
        } finally {
          setBusy(false);
        }
      }}
    />
  );
}

function Row({ problem, list, commit, onDone, onError }: { problem: HealthProblem; list: HealthList; commit: string | null; onDone: () => Promise<void>; onError: (text: string) => void }) {
  const named = [...problem.tasks, ...problem.goals];
  return (
    <Table.Tr data-testid="health-problem" data-signature={problem.signature}>
      <Table.Td>
        <Stack gap={2}>
          <Text size="xs" c="dimmed">{problem.service}, {problem.level.toLowerCase()}</Text>
          <Text size="sm" component="div"><Said raw={problem.message} /></Text>
          <Location problem={problem} repo={list.repo} commit={commit} />
        </Stack>
      </Table.Td>
      <Table.Td>
        <Text size="xs" style={{ whiteSpace: "nowrap" }}>{problem.counts.hour} in the last hour</Text>
        <Text size="xs" style={{ whiteSpace: "nowrap" }}>{problem.counts.day} in the last day</Text>
        <Text size="xs" style={{ whiteSpace: "nowrap" }}>{problem.counts.week} in the last week</Text>
      </Table.Td>
      <Table.Td>
        <Text size="xs">First {when(problem.first_seen)}</Text>
        <Text size="xs">Last {when(problem.last_seen)}</Text>
      </Table.Td>
      <Table.Td>
        <Stack gap={2}>{named.map((id) => <Named key={id} id={id} />)}</Stack>
      </Table.Td>
      <Table.Td>
        <Stack gap={4}>
          <KindPicker problem={problem} kinds={list.kinds} onDone={onDone} onError={onError} />
          {problem.kind === "defect" && (
            <StateLabel state={problem.priority === "high" ? "attention" : "info"}>{problem.priority === "high" ? "High priority" : "Normal priority"}</StateLabel>
          )}
          <Text size="xs">{STATES[problem.state] ?? problem.state}</Text>
          {problem.issue && (
            <Group gap={4} wrap="nowrap">
              {problem.issue.url ? (
                <Anchor href={problem.issue.url} target="_blank" rel="noreferrer" size="xs">{problem.issue.ref.split(":").slice(1).join(":")}</Anchor>
              ) : (
                <Text size="xs">{problem.issue.ref}</Text>
              )}
              {problem.issue.missing && <Text size="xs" c="dimmed">not found in the tracker</Text>}
              {!problem.issue.missing && problem.issue.closed_as && <Text size="xs" c="dimmed">closed</Text>}
            </Group>
          )}
          {problem.issue?.held_by && (
            <Text size="xs" c="dimmed" component="div">
              Held by <Anchor component={Link} to={`/goals/${problem.issue.held_by}`} size="xs">goal {problem.issue.held_by}</Anchor>. Remove it there to fix it here.
            </Text>
          )}
          {problem.goal_ended && !problem.goal_id && !problem.fix && (
            <Text size="xs" c="dimmed" component="div">
              <Anchor component={Link} to={`/goals/${problem.goal_ended.id}`} size="xs">Goal {problem.goal_ended.id}</Anchor>{" "}
              {problem.refiled ? "merged a fix that did not hold." : `ended ${problem.goal_ended.status} without a fix.`}
            </Text>
          )}
          {problem.fix && <Fix fix={problem.fix} goal={problem.goal_id || problem.goal_ended?.id || ""} />}
          <Refiled problem={problem} />
          {problem.fix_error && <Text size="xs" c="dimmed" component="div"><Said raw={problem.fix_error} inline /></Text>}
          {problem.goal_id && !problem.fix && (
            <Anchor component={Link} to={`/goals/${problem.goal_id}`} size="xs">Goal {problem.goal_id}</Anchor>
          )}
          {list.auto_start === "high" && problem.buttons.includes("fix_it") && problem.kind === "defect" && problem.priority === "high" && !(problem.fix && problem.fix.regressed > 0) && (
            problem.auto_held ? (
              <Text size="xs" c="dimmed" component="div" data-testid="health-auto-held">Not starting on its own: <Said raw={problem.auto_held} inline /></Text>
            ) : (
              <Text size="xs" c="dimmed" data-testid="health-auto-start">Starts its fix on its own</Text>
            )
          )}
          {problem.filing_error && (
            <Text size="xs" c="red" component="div">Not filed: <Said raw={problem.filing_error} inline /></Text>
          )}
          {problem.dismissed && (
            <Text size="xs" c="dimmed" component="div">
              {problem.dismissed.until ? `Until ${when(problem.dismissed.until)}` : "For good"}: <Said raw={problem.dismissed.reason} inline />
            </Text>
          )}
        </Stack>
      </Table.Td>
      <Table.Td>
        <Group gap="xs" wrap="nowrap">
          {problem.buttons.includes("file_issue") && (
            <ActionButton
              size="xs"
              doing="Filing…"
              run={async () => {
                try {
                  await api.fileProblem(problem.signature);
                  await onDone();
                } catch (err) {
                  onError(errorText(err));
                }
              }}
            >
              File issue
            </ActionButton>
          )}
          {problem.buttons.includes("fix_it") && (
            <ActionButton
              size="xs"
              doing="Starting…"
              run={async () => {
                try {
                  await api.fixProblem(problem.signature);
                  await onDone();
                } catch (err) {
                  onError(errorText(err));
                }
              }}
            >
              Fix it
            </ActionButton>
          )}
          {problem.buttons.includes("dismiss") && <Dismiss problem={problem} choices={list.dismiss_for} onDone={onDone} />}
          {problem.buttons.includes("undismiss") && (
            <ActionButton
              size="xs"
              variant="default"
              doing="Undoing…"
              run={async () => {
                try {
                  await api.undismissProblem(problem.signature);
                  await onDone();
                } catch (err) {
                  onError(errorText(err));
                }
              }}
            >
              Undo dismissal
            </ActionButton>
          )}
          {problem.buttons.includes("open_logs") && (
            <Button size="xs" variant="default" leftSection={<IconFileText size={14} />} component={Link} to={`/sysadmin/logs?minutes=10080&q=${encodeURIComponent(problem.search)}`}>
              Open logs
            </Button>
          )}
        </Group>
      </Table.Td>
    </Table.Tr>
  );
}

const HEAD = ["Problem", "How often", "Seen", "Names", "Kind and state", ""];

export function HealthPage() {
  const [list, setList] = useState<HealthList | null>(null);
  const [commit, setCommit] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showQuiet, setShowQuiet] = useState(false);

  const load = useCallback(async () => {
    try {
      setList(await api.health());
      setError(null);
    } catch (err) {
      setError(errorText(err));
    }
  }, []);
  // What changed a problem can change what needs the sysadmin, so every page showing that list reads it again.
  const changed = useCallback(async () => {
    await load();
    void reloadNeeds();
  }, [load]);

  useEffect(() => {
    void load();
    api.version().then((v) => setCommit(v.commit), () => setCommit(null));
  }, [load]);

  const groups = list ? Object.keys(KINDS).map((kind) => ({ kind, rows: list.problems.filter((p) => p.kind === kind) })).filter((g) => g.rows.length) : [];
  const row = (problem: HealthProblem) => <Row key={problem.signature} problem={problem} list={list!} commit={commit} onDone={changed} onError={setError} />;

  return (
    <>
      <PageHeader title="Health" />
      <ErrorAlert error={error} />
      {list && !list.suggestions && (
        <Group gap="sm" mb="sm" data-testid="health-suggestions-off">
          <Text size="sm">Suggestions are off, so Muxxy suggests no fixes.</Text>
          <Button size="xs" variant="default" component={Link} to="/config?kind=system_health">Turn them on</Button>
        </Group>
      )}
      {list && list.suggestions && list.filing?.mode === "off" && (
        <Group gap="sm" mb="sm" data-testid="health-filing-off">
          <Text size="sm" component="div">Muxxy files no issues: <Said raw={list.filing.off_because} inline /></Text>
          <Button size="xs" variant="default" component={Link} to="/config?kind=system_health">Fix the settings</Button>
        </Group>
      )}
      {list && list.problems.length === 0 && <Empty>No service logged a warning or an error in the last week.</Empty>}
      {groups.map(({ kind, rows }) => (
        <Stack key={kind} gap="xs" mb="lg" data-testid={`health-${kind}`}>
          <Title order={3} size="h4">{KINDS[kind].title}</Title>
          {kind === "work" ? (
            // A work problem belongs to the task or goal it names, so it is listed under that.
            [...new Set(rows.map((p) => p.under))].map((under) => (
              <Stack key={under || "none"} gap={4}>
                {under && <Group gap={4}><Text size="sm">Under</Text><Named id={under} /></Group>}
                <DataTable head={HEAD}>{rows.filter((p) => p.under === under).map(row)}</DataTable>
              </Stack>
            ))
          ) : (
            <DataTable head={HEAD}>{rows.map(row)}</DataTable>
          )}
        </Stack>
      ))}
      {list && list.quiet.length > 0 && (
        // Problems quiet for over a week are kept only for a choice a sysadmin made, which stays undoable here.
        <Stack gap="xs" mb="lg" data-testid="health-quiet">
          <Group>
            <Button size="xs" variant="subtle" onClick={() => setShowQuiet((open) => !open)}>
              {showQuiet ? "Hide" : "Show"} {list.quiet.length} quiet {list.quiet.length === 1 ? "problem" : "problems"} with a choice kept
            </Button>
          </Group>
          {showQuiet && <DataTable head={HEAD}>{list.quiet.map(row)}</DataTable>}
        </Stack>
      )}
    </>
  );
}
