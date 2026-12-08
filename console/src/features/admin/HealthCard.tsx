import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ActionIcon, Anchor, Box, Button, Code, Group, Loader, Menu, Paper, Select, Stack, Text, Textarea } from "@mantine/core";
import { IconCheck, IconDots } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api } from "../../api";
import { afterFailedChange } from "../../client";
import { ActionButton } from "../../components/ActionButton";
import { ConfirmButton } from "../../components/ConfirmButton";
import { errorText } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { StateLabel, type State } from "../../components/StateLabel";
import { TaskName } from "../../components/TaskName";
import { when } from "../../components/ui";
import type { HealthList, HealthProblem } from "./api";
import { covered, sentences } from "../../covered";
import { shortWhen } from "./healthTime";
import { HealthTrend } from "./HealthTrend";

// One problem on the Health page, as a card: where it stands and its buttons on top, what was logged, how often
// and when, and what it names.

export const KINDS: Record<string, { title: string; label: string }> = {
  defect: { title: "Defects", label: "Defect" },
  setup: { title: "Setup", label: "Setup" },
  outage: { title: "Outages", label: "Outage" },
  work: { title: "Work", label: "Work" },
  deploy: { title: "During a deploy", label: "Deploy" },
};
const STATES: Record<string, [State, string]> = {
  seen: ["info", "Seen"],
  suggested: ["warn", "Suggested for a fix"],
  filed: ["info", "Issue filed"],
  fixing: ["info", "Being fixed"],
  fix_merged: ["good", "Fix merged"],
  verified: ["good", "Fix verified"],
  regressed: ["attention", "Came back after its fix"],
  dismissed: ["info", "Dismissed"],
};
const HOW_LONG: Record<string, string> = { day: "For a day", week: "For a week", good: "For good" };
// The value that gives a problem's kind back to the rules, offered once a sysadmin chose one.
const RULES = "rules";
// Names shown before "+N more".
const NAMES_SHOWN = 3;
// Long text breaks anywhere, so a path or an id never pushes the card wider than the page.
const BREAKS = { overflowWrap: "anywhere" } as const;

const kindLabel = (kind: string) => KINDS[kind]?.label ?? kind;

// The line that logged it, on GitHub at the deployed commit, when both are known.
function Location({ problem, repo, commit }: { problem: HealthProblem; repo: string; commit: string | null }) {
  if (!problem.path) return null;
  const at = problem.line ? `${problem.path}:${problem.line}` : problem.path;
  if (!repo || !commit) return <Code fz="xs" style={BREAKS}>{at}</Code>;
  const href = `https://github.com/${repo}/blob/${commit}/${problem.path}${problem.line ? `#L${problem.line}` : ""}`;
  return <Anchor href={href} target="_blank" rel="noreferrer" size="xs" ff="monospace" style={BREAKS}>{at}</Anchor>;
}

// A task or a goal a problem names, by a link to its page.
export function Named({ id }: { id: string }) {
  if (id.startsWith("t-")) return <TaskName id={id} size="xs" />;
  return <Anchor component={Link} to={`/goals/${id}`} size="xs">Goal {id}</Anchor>;
}

// Where the problem stands, then the issue it is filed as and the goal fixing it, each a link. A dismissal says
// until when, with the full time in its tooltip.
function Standing({ problem }: { problem: HealthProblem }) {
  const issue = problem.issue;
  const until = problem.dismissed?.until;
  const [stateTone, words] = STATES[problem.state] ?? ["info", problem.state];
  // The planner's badge for a suggested problem: Fix first is the loudest, Watching the quietest.
  const state: State = problem.standing === "Fix first" ? "attention" : problem.standing === "Watching" ? "info" : stateTone;
  const label = problem.dismissed
    ? <span title={until ? when(until) : undefined}><StateLabel state="info">{until ? `Dismissed until ${shortWhen(until)}` : "Dismissed for good"}</StateLabel></span>
    : <StateLabel state={state}>{issue && problem.state === "filed" ? "Filed as" : problem.standing || words}</StateLabel>;
  const name = issue ? issue.ref.split(":").slice(1).join(":") || issue.ref : "";
  return (
    <Group gap={6} wrap="wrap" component="span" display="inline-flex">
      {label}
      {issue && (issue.url ? <Anchor href={issue.url} target="_blank" rel="noreferrer" size="sm">{name}</Anchor> : <Text span size="sm">{name}</Text>)}
      {issue?.missing && <Text span size="xs" c="dimmed">not found in the tracker</Text>}
      {issue && !issue.missing && issue.closed_as && <Text span size="xs" c="dimmed">closed</Text>}
      {/* The goal fixing it, until a merged fix names it on its own line. */}
      {problem.goal_id && !problem.fix && <Anchor component={Link} to={`/goals/${problem.goal_id}`} size="sm">Goal {problem.goal_id}</Anchor>}
      {problem.merges_at && <Text span size="xs" c="dimmed" data-testid="health-merges-at">Its fix merges from {problem.merges_at}.</Text>}
    </Group>
  );
}

// A week when the planner offers it, else its first choice.
const firstHold = (choices: string[]) => (choices.includes("week") ? "week" : choices[0] ?? null);

function Dismiss({ problem, choices, onDone, first }: { problem: HealthProblem; choices: string[]; onDone: () => Promise<void>; first: boolean }) {
  const [holdFor, setHoldFor] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  // The default follows the planner's choices as they are now, and a pick they no longer offer falls back to it.
  const picked = holdFor && choices.includes(holdFor) ? holdFor : firstHold(choices);
  return (
    <ConfirmButton
      size="xs"
      variant={first ? "filled" : "default"}
      label="Dismiss"
      title="Dismiss this problem?"
      says={
        <Stack gap="sm">
          <Text size="sm">Muxxy stops suggesting a fix for it. It comes back when the time you pick ends, or when it turns high priority before then. One dismissed for good stays dismissed.</Text>
          <Select label="How long" data={choices.map((value) => ({ value, label: HOW_LONG[value] ?? value }))} value={picked} onChange={setHoldFor} allowDeselect={false} />
          <Textarea label="Why" value={reason} onChange={(e) => setReason(e.currentTarget.value)} autosize minRows={2} />
        </Stack>
      }
      confirm="Dismiss"
      onConfirm={async () => {
        await api.dismissProblem(problem.signature, picked ?? "", reason);
        await onDone();
      }}
    />
  );
}

// The card's "..." menu: the kind, picked from the planner's kinds. A kind a sysadmin has not chosen is the rules'
// own, so picking that same kind pins it; a chosen one can be given back to the rules.
function More({ problem, kinds, onDone, onError }: { problem: HealthProblem; kinds: string[]; onDone: () => Promise<void>; onError: (err: unknown) => void }) {
  const [busy, setBusy] = useState(false);
  async function pick(kind: string) {
    if (problem.kind_chosen && kind === problem.kind) return;
    setBusy(true);
    try {
      await api.setProblemKind(problem.signature, kind === RULES ? null : kind);
      await onDone();
    } catch (err) {
      onError(err);
    } finally {
      setBusy(false);
    }
  }
  const mark = (on: boolean) => (on ? <IconCheck size={14} /> : <Box w={14} />);
  return (
    <Menu position="bottom-end" withinPortal>
      <Menu.Target>
        <ActionIcon variant="default" size={30} aria-label={`More for the ${problem.service} problem`} title="More" disabled={busy} aria-busy={busy || undefined}>
          {busy ? <Loader size={14} /> : <IconDots size={16} />}
        </ActionIcon>
      </Menu.Target>
      <Menu.Dropdown>
        <Menu.Label>Change kind</Menu.Label>
        {kinds.map((kind) => (
          <Menu.Item key={kind} leftSection={mark(problem.kind_chosen && problem.kind === kind)} onClick={() => void pick(kind)}>
            {kindLabel(kind)}
          </Menu.Item>
        ))}
        {problem.kind_chosen && (
          <Menu.Item leftSection={mark(false)} onClick={() => void pick(RULES)}>As the rules decide</Menu.Item>
        )}
      </Menu.Dropdown>
    </Menu>
  );
}

function Actions({ problem, list, onDone, onError }: { problem: HealthProblem; list: HealthList; onDone: () => Promise<void>; onError: (err: unknown) => void }) {
  const run = (send: () => Promise<unknown>) => async () => {
    try {
      await send();
      await onDone();
    } catch (err) {
      onError(err);
    }
  };
  // The planner's fixed order (health/moves.py), the same on every card: the one it recommends is the filled button.
  // Reading the logs is no move: it sits with the technical details.
  const look = (move: string) => (problem.recommended ? (problem.recommended === move ? "filled" : "default") : undefined);
  // File and fix it while the problem has no issue: the planner names it (health/store.py, fix_label).
  const fixLabel = problem.fix_label || "Fix it";
  const where = problem.open_fix;
  const drawn: Record<string, () => ReactNode> = {
    // The setup problem's whole fix is a press away: the page that fixes it, the recommended move.
    open_fix: () =>
      where ? (
        where.to ? (
          <Button key="open_fix" size="xs" variant={look("open_fix")} component={Link} to={where.to} data-testid="health-open-fix">{where.label}</Button>
        ) : (
          <Button key="open_fix" size="xs" variant={look("open_fix")} component="a" href={where.href} target="_blank" rel="noreferrer" data-testid="health-open-fix">{where.label}</Button>
        )
      ) : null,
    file_issue: () => (
      <ActionButton key="file_issue" size="xs" variant={look("file_issue")} doing="Filing…" run={run(() => api.fileProblem(problem.signature))}>File issue</ActionButton>
    ),
    fix_it: () => (
      <ActionButton key="fix_it" size="xs" variant={look("fix_it")} doing="Starting…" run={run(() => api.fixProblem(problem.signature))}>{fixLabel}</ActionButton>
    ),
    dismiss: () => <Dismiss key="dismiss" problem={problem} choices={list.dismiss_for} onDone={onDone} first={problem.recommended === "dismiss"} />,
    undismiss: () => (
      <ActionButton key="undismiss" size="xs" variant="default" doing="Undoing…" run={run(() => api.undismissProblem(problem.signature))}>Undo dismissal</ActionButton>
    ),
  };
  return (
    <Group gap="xs" wrap="wrap" justify="flex-end">
      {problem.buttons.map((move) => drawn[move]?.())}
      {problem.fix_off && (
        <Button size="xs" disabled title={problem.fix_off} data-testid="health-fix-off">{fixLabel}</Button>
      )}
      <More problem={problem} kinds={list.kinds} onDone={onDone} onError={onError} />
    </Group>
  );
}

// What was logged, folded to two lines with a Show all when it runs past them. It is shown as it was logged, ids
// and all, for a sysadmin finding the task, goal or run it names: never cleaned into a sentence, which drops the
// ids, and never cut, since the card folds it (saidRules.test.ts PERMANENT).
function Message({ problem, dimmed }: { problem: HealthProblem; dimmed: boolean }) {
  const [open, setOpen] = useState(false);
  const [folds, setFolds] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  // Below a summary, the log line is the detail, so it is dimmed.
  const tone = dimmed ? "dimmed" : undefined;
  useLayoutEffect(() => {
    const el = box.current;
    // Before layout (a test's page) nothing has a height: a message that cannot fit two lines folds all the same.
    if (el && !open) setFolds(el.clientHeight ? el.scrollHeight > el.clientHeight + 1 : problem.message.length > 160 || problem.message.includes("\n"));
  }, [problem.message, open]);
  return (
    <Box>
      {open ? (
        <Text size="sm" c={tone} component="div" style={{ ...BREAKS, whiteSpace: "pre-wrap" }}>{problem.message}</Text>
      ) : (
        <Text ref={box} size="sm" c={tone} component="div" lineClamp={2} style={BREAKS}>{problem.message}</Text>
      )}
      {(folds || open) && (
        <Anchor component="button" type="button" size="xs" onClick={() => setOpen((o) => !o)}>{open ? "Show less" : "Show all"}</Anchor>
      )}
    </Box>
  );
}

// How often and when, on one line; each date's full time is in its tooltip.
function Seen({ problem }: { problem: HealthProblem }) {
  const { counts } = problem;
  return (
    <Text size="xs" c="dimmed" data-testid="health-seen">
      {`${counts.week} in the last week · ${counts.day} in the last day · ${counts.hour} in the last hour · first seen `}
      <span title={when(problem.first_seen)}>{shortWhen(problem.first_seen)}</span>
      {" · last seen "}
      <span title={when(problem.last_seen)}>{shortWhen(problem.last_seen)}</span>
    </Text>
  );
}

// A time on one line, with its full date in the tooltip.
function At({ iso }: { iso: string | null }) {
  return iso ? <> <span title={when(iso)}>{shortWhen(iso)}</span></> : null;
}

// A merged fix on one line: its pull request and goal, its deploy or what that waits for, and its verification.
function Fix({ fix, goal, error }: { fix: NonNullable<HealthProblem["fix"]>; goal: string; error: string }) {
  // The deploy note is left out when the error below says the same.
  const repeated = !!fix.deploy_note && covered(fix.deploy_note, [error]);
  return (
    <Text size="xs" c="dimmed" component="div" data-testid="health-fix" style={BREAKS}>
      {fix.pr_url ? <Anchor href={fix.pr_url} target="_blank" rel="noreferrer" size="xs">Fix</Anchor> : "Fix"} merged<At iso={fix.merged_at} />
      {goal && <> by <Anchor component={Link} to={`/goals/${goal}`} size="xs">goal {goal}</Anchor></>}
      {" · "}
      {fix.deployed_at ? <>Deployed<At iso={fix.deployed_at} />{fix.deploy_check ? `, when ${fix.deploy_check} passed` : ""}</> : "Waits for its deploy"}
      {fix.verified_at && <>{" · "}Verified<At iso={fix.verified_at} /></>}
      {fix.deploy_note && !repeated && <>{". "}<Said raw={fix.deploy_note} inline /></>}
    </Text>
  );
}

// The fix's own line tells that it merged and deployed, so a summary sentence that only says either is dropped there.
const FIX_FACT = /\b(merge[sd]?|deploy(?:s|ed|ment)?)\b/i;

// The summary without the sentences the Fix line already says, and the next step without what the summary says.
export function told(problem: HealthProblem): { summary: string; next: string } {
  const fix = problem.fix;
  // What the Fix line says, in words; a sentence is dropped only when these words cover it.
  const fixLine = fix ? `Fix merged ${fix.deployed_at ? "Deployed" : "Waits for its deploy"} ${fix.deploy_check} ${fix.deploy_note} ${problem.fix_error}` : "";
  const kept = fix ? sentences(problem.summary).filter((s) => !(FIX_FACT.test(s) && covered(s, [fixLine]))) : sentences(problem.summary);
  const summary = kept.join(" ");
  const next = problem.next_step && !covered(problem.next_step, [problem.summary]) ? problem.next_step : "";
  return { summary, next };
}

// Why a problem was filed again after a merged fix: it came back after the deploy, or the deploy never passed.
function Refiled({ problem }: { problem: HealthProblem }) {
  if (problem.refiled === "regressed") {
    const times = problem.regressed.seen === 1 ? "once" : `${problem.regressed.seen} times`;
    const at = problem.regressed.at;
    const first = at ? `, first ${shortWhen(at)}` : "";
    return <span title={at ? when(at) : undefined}><StateLabel state="attention">{`Came back ${times} after its fix was deployed${first}`}</StateLabel></span>;
  }
  if (problem.refiled === "stale") return <StateLabel state="attention">Its fix merged and never deployed</StateLabel>;
  return null;
}

// What else stands in the way of its fix, or what starts it, a short dimmed line each.
function Notes({ problem }: { problem: HealthProblem }) {
  const ended = problem.goal_ended;
  return (
    <>
      <Refiled problem={problem} />
      {problem.issue?.held_by && (
        <Text size="xs" c="dimmed" component="div">
          Its issue belongs to <Anchor component={Link} to={`/goals/${problem.issue.held_by}`} size="xs">goal {problem.issue.held_by}</Anchor>. Remove the issue from that goal to fix it here.
        </Text>
      )}
      {ended && !problem.goal_id && !problem.fix && (
        <Text size="xs" c="dimmed" component="div">
          <Anchor component={Link} to={`/goals/${ended.id}`} size="xs">Goal {ended.id}</Anchor>{" "}
          {problem.refiled ? "merged a fix that did not hold." : `ended ${ended.status} without a fix.`}
        </Text>
      )}
      {problem.fix_error && <Text size="xs" c="dimmed" component="div" style={BREAKS}><Said raw={problem.fix_error} inline /></Text>}
      {problem.auto_start?.state === "starts" && (
        <Text size="xs" c="dimmed" data-testid="health-auto-start">Starts its fix on its own</Text>
      )}
      {problem.auto_start?.state === "held" && (
        <Text size="xs" c="dimmed" component="div" data-testid="health-auto-held" style={BREAKS}>Not starting on its own: <Said raw={problem.auto_start.why} inline /></Text>
      )}
    </>
  );
}

// The tasks and goals it names: the first few inline, the rest one press away.
function Names({ ids }: { ids: string[] }) {
  const [all, setAll] = useState(false);
  if (!ids.length) return null;
  const shown = all ? ids : ids.slice(0, NAMES_SHOWN);
  return (
    <Text size="xs" component="div">
      <Text span size="xs" c="dimmed">Mentions </Text>
      {shown.map((id, i) => (
        <span key={id}>{i > 0 && ", "}<Named id={id} /></span>
      ))}
      {ids.length > NAMES_SHOWN && (
        <>
          {" "}
          <Anchor component="button" type="button" size="xs" onClick={() => setAll((a) => !a)}>
            {all ? "Show fewer" : `+${ids.length - NAMES_SHOWN} more`}
          </Anchor>
        </>
      )}
    </Text>
  );
}

export function HealthCard(props: { problem: HealthProblem; list: HealthList; commit: string | null; onDone: () => Promise<void> }) {
  const { problem, list, commit } = props;
  // What the last press of one of this card's buttons was refused with, shown beside them.
  const [failed, setFailed] = useState<{ text: string; after: string } | null>(null);
  const [detail, setDetail] = useState(false);
  const onError = (err: unknown) => setFailed({ text: errorText(err), after: afterFailedChange(err) });
  const onDone = async () => {
    setFailed(null);
    await props.onDone();
  };
  const { summary, next } = told(problem);
  return (
    <Paper
      withBorder
      p="sm"
      radius="md"
      data-testid="health-problem"
      data-signature={problem.signature}
      data-dismissed={problem.dismissed ? true : undefined}
      style={problem.dismissed ? { borderStyle: "dashed" } : undefined}
    >
      <Stack gap={6}>
        <Group justify="space-between" align="flex-start" gap="xs" wrap="wrap">
          <Group gap="md" wrap="wrap" style={{ minWidth: 0 }}>
            {problem.priority === "high" && <StateLabel state="attention">High priority</StateLabel>}
            <Text size="sm" fw={500}>{problem.kind_chosen ? `${kindLabel(problem.kind)}, chosen` : kindLabel(problem.kind)}</Text>
            <Standing problem={problem} />
          </Group>
          <Stack gap={4} align="flex-end">
            {/* Why the first button is first, as the planner says it, above the buttons it explains. */}
            {problem.why_first && <Text size="xs" ta="right" data-testid="health-why-first" style={BREAKS}>{problem.why_first}</Text>}
            <Actions problem={problem} list={list} onDone={onDone} onError={onError} />
            {/* Said once, in the page's banner, when the settings turn filing and fixing off for every card. */}
            {problem.fix_off && !(list.suggestions && list.filing?.mode === "off" && !/task polic/i.test(problem.fix_off)) && (
              <Group gap={6} justify="flex-end" wrap="wrap" data-testid="health-fix-off-why">
                <Text size="xs" c="dimmed" component="div" style={BREAKS}><Said raw={problem.fix_off} inline /></Text>
                <Anchor component={Link} to={`/config?kind=${/task polic/i.test(problem.fix_off) ? "task_policy" : "system_health"}`} size="xs">Open the settings</Anchor>
              </Group>
            )}
            {failed && (
              <Text size="xs" c="red" role="alert" ta="right" component="div" data-testid="health-card-failed" style={BREAKS}>
                {failed.text} {failed.after === "Nothing changed." ? "Nothing changed. Fix what it names, then try again." : failed.after}
              </Text>
            )}
          </Stack>
        </Group>
        {/* The planner's few plain sentences on it, first, when it wrote them: model text, drawn through Said. */}
        {problem.summary && (
          <Box data-testid="health-summary">
            {summary && <Text size="sm" component="div" style={BREAKS}><Said raw={summary} inline /></Text>}
            {next && <Text size="sm" component="div" data-testid="health-next-step" style={BREAKS}>{next}</Text>}
          </Box>
        )}
        {problem.pattern && !problem.summary && (
          <Text size="sm" data-testid="health-pattern">Many tasks ended this way, so it needs a person to fix it. Press File issue to file an issue for them.</Text>
        )}
        {/* With a summary, what a service logged is the technical detail: closed until asked for. */}
        {problem.summary && (
          <Anchor component="button" type="button" size="xs" aria-expanded={detail} onClick={() => setDetail((o) => !o)} data-testid="health-detail-toggle" style={{ alignSelf: "flex-start" }}>
            {detail ? "Hide technical details" : "Technical details"}
          </Anchor>
        )}
        {(!problem.summary || detail) && (
          <>
            <Group gap={6} wrap="wrap">
              <Text size="xs" c="dimmed">{`${problem.service} · ${problem.level.toLowerCase()}`}</Text>
              <Location problem={problem} repo={list.repo} commit={commit} />
              {problem.buttons.includes("open_logs") && (
                <Anchor component={Link} to={`/sysadmin/logs?minutes=10080&q=${encodeURIComponent(problem.search)}`} size="xs" data-testid="health-open-logs">Open logs</Anchor>
              )}
            </Group>
            <Message problem={problem} dimmed={!!problem.summary} />
          </>
        )}
        {problem.trend && <HealthTrend trend={problem.trend} />}
        <Seen problem={problem} />
        {problem.fix && <Fix fix={problem.fix} goal={problem.goal_id || problem.goal_ended?.id || ""} error={problem.fix_error} />}
        {problem.tasks.length > 0 && Number(problem.tasks_usd ?? 0) > 0 && (
          <Text size="xs" c="dimmed" data-testid="health-tasks-usd">
            {`${problem.tasks.length} ${problem.tasks.length === 1 ? "task" : "tasks"} named here spent $${Number(problem.tasks_usd).toFixed(2)}`}
          </Text>
        )}
        <Names ids={[...problem.tasks, ...problem.goals]} />
        <Notes problem={problem} />
        {problem.filing_error && (
          <Text size="xs" c="red" component="div" style={BREAKS}>Not filed: <Said raw={problem.filing_error} inline /></Text>
        )}
        {problem.dismissed && (
          <Text size="xs" c="dimmed" component="div" style={BREAKS}>Why dismissed: <Said raw={problem.dismissed.reason} inline /></Text>
        )}
      </Stack>
    </Paper>
  );
}
