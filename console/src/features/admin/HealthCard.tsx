import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ActionIcon, Anchor, Box, Button, Code, Group, Loader, Menu, Paper, Select, Stack, Text, Textarea } from "@mantine/core";
import { IconCheck, IconDots } from "@tabler/icons-react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../../api";
import type { Send } from "../../client";
import { buttonLabel, described } from "../../commands";
import { ActionButton } from "../../components/ActionButton";
import { ConfirmButton } from "../../components/ConfirmButton";
import { Said } from "../../components/Said";
import { StateLabel, type State } from "../../components/StateLabel";
import { TaskName } from "../../components/TaskName";
import type { HealthList, HealthPlace, HealthProblem } from "./api";
import { covered, sentences } from "../../covered";
import { HealthTrend } from "./HealthTrend";
import type { Run } from "../../action";
import { ActionMenu } from "../../components/ActionMenu";
import { dateTimeWithZone, money, number, timeOrDay } from "../../display";
import { fileUrl } from "../../codeHost";
import { HEALTH, healthTarget } from "./healthCommands";
import { active } from "./healthQuery";
import { HealthStatus } from "./HealthStatus";
import { SELF_HEALING_START } from "../goals/steps/sources";
import { useAccess } from "../../access";

// One problem on the Health page, as a card: where it stands and its buttons on top, what was logged, how often
// and when, and what it names.

export const KINDS: Record<string, { title: string; label: string }> = {
  defect: { title: "Defects", label: "Defect" },
  setup: { title: "Setup", label: "Setup" },
  outage: { title: "Outages", label: "Outage" },
  work: { title: "Work", label: "Work" },
  deploy: { title: "During a deploy", label: "Deploy" },
};
export const STATES: Record<string, [State, string]> = {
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
function Location({ place, repo, commit }: { place: { path: string; line: number | null }; repo: string; commit: string | null }) {
  if (!place.path) return null;
  const at = place.line ? `${place.path}:${place.line}` : place.path;
  if (!repo || !commit) return <Code fz="xs" style={BREAKS}>{at}</Code>;
  return <Anchor href={fileUrl(repo, commit, place.path, place.line)} target="_blank" rel="noreferrer" size="xs" ff="monospace" style={BREAKS}>{at}</Anchor>;
}

// A place a check cites, path:line, as Location takes it.
function cited(cite: string): { path: string; line: number | null } {
  const [path, line] = cite.split(":");
  return { path, line: line ? Number(line) : null };
}

// What the check of its code found, when it found no fault or could not tell: why, and each place it cites, a link
// to the line at the deployed commit. A bug's check is the issue itself.
function Checked({ problem, list, commit }: { problem: HealthProblem; list: HealthList; commit: string | null }) {
  const check = problem.check;
  if (!check || check.verdict === "bug") return null;
  const found = check.verdict === "not_a_bug" ? "Muxxy checked its code and found no fault" : "Muxxy checked its code and could not tell whether it is a fault";
  return (
    <Text size="xs" c="dimmed" component="div" data-testid="health-check" style={BREAKS}>
      {found}: <Said raw={check.reason} inline />
      {check.cites.map((cite) => (
        <span key={cite}>{" · "}<Location place={cited(cite)} repo={list.repo} commit={commit} /></span>
      ))}
    </Text>
  );
}

// A task or a goal a problem names, by a link to its page.
export function Named({ id }: { id: string }) {
  if (id.startsWith("t-")) return <TaskName id={id} size="xs" />;
  return <Anchor component={Link} to={`/goals/${id}`} size="xs">Goal {id}</Anchor>;
}

// Where the problem stands, then the issue it is filed as and what works on it, each a link. A dismissal says
// until when, with the full time in its tooltip.
function Standing({ problem }: { problem: HealthProblem }) {
  const issue = problem.issue;
  const until = problem.dismissed?.until;
  const [stateTone, words] = STATES[problem.state] ?? ["info", problem.state];
  // The planner's badge for a suggested problem: Fix first is the loudest, Watching the quietest.
  const state: State = problem.standing === "Fix first" ? "attention" : problem.standing === "Watching" ? "info" : stateTone;
  const label = problem.dismissed
    ? <span title={until ? dateTimeWithZone(until) : undefined}><StateLabel state="info">{until ? `Dismissed until ${timeOrDay(until)}` : "Dismissed for good"}</StateLabel></span>
    : problem.freshness
    ? null
    : problem.applies === false
    ? <StateLabel state="good">No longer applies</StateLabel>
    : <StateLabel state={state}>{issue && problem.state === "filed" ? "Filed as" : problem.standing || words}</StateLabel>;
  const name = issue ? issue.ref.split(":").slice(1).join(":") || issue.ref : "";
  return (
    <Group gap={6} wrap="wrap" component="span" display="inline-flex">
      {label}
      {issue && (issue.url ? <Anchor href={issue.url} target="_blank" rel="noreferrer" size="sm">{name}</Anchor> : <Text span size="sm">{name}</Text>)}
      {issue?.missing && <Text span size="xs" c="dimmed">not found in the tracker</Text>}
      {issue && !issue.missing && issue.closed_as && <Text span size="xs" c="dimmed">closed</Text>}
      {/* What works on it, until a merged fix names it on its own line: its issue's task, or the goal that took in
          its issue while that goal has made no task yet. */}
      {problem.goal_id && !problem.fix && (problem.task_id
        ? <TaskName id={problem.task_id} />
        : <Anchor component={Link} to={`/goals/${problem.goal_id}`} size="sm">Goal {problem.goal_id}</Anchor>)}
    </Group>
  );
}

// A week when the planner offers it, else its first choice.
const firstHold = (choices: string[]) => (choices.includes("week") ? "week" : choices[0] ?? null);

function Dismiss({ problem, choices, first }: { problem: HealthProblem; choices: string[]; first: boolean }) {
  const [holdFor, setHoldFor] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  // A cause's card is no defect, so no fix is suggested for it: dismissing it stops it asking for a sysadmin.
  const says = problem.cause
    ? `Muxxy stops asking a sysadmin about it${(problem.places?.length ?? 1) > 1 ? ", in every place that logged it" : ""}. It comes back when the time you pick ends. One dismissed for good stays dismissed.`
    : "Muxxy stops suggesting a fix for it. It comes back when the time you pick ends, or when it turns high priority before then. One dismissed for good stays dismissed.";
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
          <Text size="sm">{says}</Text>
          <Select label="How long" data={choices.map((value) => ({ value, label: HOW_LONG[value] ?? value }))} value={picked} onChange={setHoldFor} allowDeselect={false} />
          <Textarea label="Why" value={reason} onChange={(e) => setReason(e.currentTarget.value)} autosize minRows={2} />
        </Stack>
      }
      confirm="Dismiss"
      onConfirm={(run) => run(api.dismissProblem(problem.signature, picked ?? "", reason, problem.selection))}
    />
  );
}

// The card's "..." menu: the kind, picked from the planner's kinds. A kind a sysadmin has not chosen is the rules'
// own, so picking that same kind pins it; a chosen one can be given back to the rules.
function More({ problem, kinds }: { problem: HealthProblem; kinds: string[] }) {
  const pick = (kind: string) => async (run: Run) => {
    if (problem.kind_chosen && kind === problem.kind) return;
    await run(api.setProblemKind(problem.signature, kind === RULES ? null : kind, problem.selection));
  };
  const mark = (on: boolean) => (on ? <IconCheck size={14} /> : <Box w={14} />);
  return (
    <ActionMenu
      position="bottom-end"
      withinPortal
      target={(busy) => (
        <ActionIcon variant="default" size={30} aria-label={`More for the ${problem.service} problem`} title="More" disabled={busy} aria-busy={busy || undefined}>
          {busy ? <Loader size={14} /> : <IconDots size={16} />}
        </ActionIcon>
      )}
    >
      {(act) => (
        <>
          <Menu.Label>Change kind</Menu.Label>
          {kinds.map((kind) => (
            <Menu.Item key={kind} leftSection={mark(problem.kind_chosen && problem.kind === kind)} onClick={() => act(pick(kind))}>
              {kindLabel(kind)}
            </Menu.Item>
          ))}
          {problem.kind_chosen && (
            <Menu.Item leftSection={mark(false)} onClick={() => act(pick(RULES))}>As the rules decide</Menu.Item>
          )}
        </>
      )}
    </ActionMenu>
  );
}

function Actions({ problem, list }: { problem: HealthProblem; list: HealthList }) {
  // A press's failure shows beside its button (ActionButton). The send names what it changes (api.ts), so the
  // list and the needs are read again before the button lets go.
  const settle = (send: () => Send<unknown>) => (run: Run) => run(send());
  // The planner's fixed order (health/moves.py), the same on every card: the one it recommends is the filled button.
  // Reading the logs is no move: it sits with the technical details.
  const look = (move: string) => (problem.recommended === move ? "filled" : "default");
  const navigate = useNavigate();
  // Its issue gets System health's label. With no goal watching the label, New goal opens with the Self-healing
  // system card picked, so the goal that starts takes the issue in.
  const sendToGoal = async (run: Run) => {
    const sent = await run(described(HEALTH.send, healthTarget(problem)));
    if (!sent.goal_id) navigate(SELF_HEALING_START);
  };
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
      <ActionButton key="file_issue" size="xs" variant={look("file_issue")} doing="Filing…" run={settle(() => described(HEALTH.file_issue, healthTarget(problem)))}>{buttonLabel(HEALTH.file_issue)}</ActionButton>
    ),
    send: () => (
      <ActionButton key="send" size="xs" variant={look("send")} doing="Sending…" run={sendToGoal}>{buttonLabel(HEALTH.send)}</ActionButton>
    ),
    dismiss: () => <Dismiss key="dismiss" problem={problem} choices={list.dismiss_for} first={problem.recommended === "dismiss"} />,
    undismiss: () => (
      <ActionButton key="undismiss" size="xs" variant="default" doing="Undoing…" run={settle(() => api.undismissProblem(problem.signature, problem.selection))}>Undo dismissal</ActionButton>
    ),
  };
  return (
    <Group gap="xs" wrap="wrap" justify="flex-end">
      {problem.buttons.map((move) => drawn[move]?.())}
      {/* Older planners always offered Change kind without naming it in buttons. */}
      {((!problem.freshness && !problem.selection) || problem.buttons.includes("kind")) && <More problem={problem} kinds={list.kinds} />}
    </Group>
  );
}

// What was logged, folded to two lines with a Show all when it runs past them. It is shown as it was logged, ids
// and all, for a sysadmin finding the task, goal or run it names: never cleaned into a sentence, which drops the
// ids, and never cut, since the card folds it (saidRules.test.ts PERMANENT).
function Message({ message, dimmed }: { message: string; dimmed: boolean }) {
  const [open, setOpen] = useState(false);
  const [folds, setFolds] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  // Below a summary, the log line is the detail, so it is dimmed.
  const tone = dimmed ? "dimmed" : undefined;
  useLayoutEffect(() => {
    const el = box.current;
    // Before layout (a test's page) nothing has a height: a message that cannot fit two lines folds all the same.
    if (el && !open) setFolds(el.clientHeight ? el.scrollHeight > el.clientHeight + 1 : message.length > 160 || message.includes("\n"));
  }, [message, open]);
  return (
    <Box>
      {open ? (
        <Text size="sm" c={tone} component="div" style={{ ...BREAKS, whiteSpace: "pre-wrap" }}>{message}</Text>
      ) : (
        <Text ref={box} size="sm" c={tone} component="div" lineClamp={2} style={BREAKS}>{message}</Text>
      )}
      {(folds || open) && (
        <Anchor component="button" type="button" size="xs" onClick={() => setOpen((o) => !o)}>{open ? "Show less" : "Show all"}</Anchor>
      )}
    </Box>
  );
}

// One line that logged the problem: the service and level, where in the code, its logs, and what it said. A card
// for a cause lists each of its lines this way, with how often that line was logged.
function Place({ place, list, commit, logs, dimmed, counted }: { place: HealthPlace; list: HealthList; commit: string | null; logs: boolean; dimmed: boolean; counted: boolean }) {
  return (
    <Box data-testid="health-place">
      <Group gap={6} wrap="wrap">
        <Text size="xs" c="dimmed">{`${place.service} · ${place.level.toLowerCase()}`}</Text>
        <Location place={place} repo={list.repo} commit={commit} />
        {logs && (
          <Anchor component={Link} to={`/sysadmin/logs?minutes=10080&q=${encodeURIComponent(place.search)}`} size="xs" data-testid="health-open-logs">Open logs</Anchor>
        )}
        {counted && (
          <Text size="xs" c="dimmed">
            {`${place.counts.week} in the last week · last seen `}
            <span title={dateTimeWithZone(place.last_seen)}>{timeOrDay(place.last_seen)}</span>
          </Text>
        )}
      </Group>
      <Message message={place.message} dimmed={dimmed} />
    </Box>
  );
}

// How often and when, on one line; each date's full time is in its tooltip.
function Seen({ problem }: { problem: HealthProblem }) {
  const { counts } = problem;
  return (
    <Text size="xs" c="dimmed" data-testid="health-seen">
      {`${counts.week} in the last week · ${counts.day} in the last day · ${counts.hour} in the last hour · first seen `}
      <span title={dateTimeWithZone(problem.first_seen)}>{timeOrDay(problem.first_seen)}</span>
      {" · last seen "}
      <span title={dateTimeWithZone(problem.last_seen)}>{timeOrDay(problem.last_seen)}</span>
    </Text>
  );
}

// A time on one line, with its full date in the tooltip.
function At({ iso }: { iso: string | null }) {
  return iso ? <> <span title={dateTimeWithZone(iso)}>{timeOrDay(iso)}</span></> : null;
}

// A merged fix on one line: its pull request and the task that merged it, its deploy or what that waits for, and its
// verification.
function Fix({ fix, task, error }: { fix: NonNullable<HealthProblem["fix"]>; task: string; error: string }) {
  // The deploy note is left out when the error below says the same.
  const repeated = !!fix.deploy_note && covered(fix.deploy_note, [error]);
  return (
    <Text size="xs" c="dimmed" component="div" data-testid="health-fix" style={BREAKS}>
      {fix.pr_url ? <Anchor href={fix.pr_url} target="_blank" rel="noreferrer" size="xs">Fix</Anchor> : "Fix"} merged<At iso={fix.merged_at} />
      {task && <> by <TaskName id={task} size="xs" /></>}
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
  const next = problem.next_step && problem.next_step !== problem.freshness_reason && !covered(problem.next_step, [problem.summary]) ? problem.next_step : "";
  return { summary, next };
}

// Why a problem was filed again after a merged fix: it came back after the deploy, or the deploy never passed.
function Refiled({ problem }: { problem: HealthProblem }) {
  const tone = active(problem) ? "attention" : "info";
  if (problem.refiled === "regressed") {
    const times = problem.regressed.seen === 1 ? "once" : `${problem.regressed.seen} times`;
    const at = problem.regressed.at;
    const first = at ? `, first ${timeOrDay(at)}` : "";
    return <span title={at ? dateTimeWithZone(at) : undefined}><StateLabel state={tone}>{`Came back ${times} after its fix was deployed${first}`}</StateLabel></span>;
  }
  if (problem.refiled === "stale") return <StateLabel state={tone}>Its fix merged and never deployed</StateLabel>;
  return null;
}

// What else stands in the way of its fix, or why it waits for a sysadmin, a short dimmed line each.
function Notes({ problem }: { problem: HealthProblem }) {
  const ended = problem.goal_ended;
  return (
    <>
      <Refiled problem={problem} />
      {problem.issue?.held_by && (
        <Text size="xs" c="dimmed" component="div">
          Its issue belongs to <Anchor component={Link} to={`/goals/${problem.issue.held_by}`} size="xs">goal {problem.issue.held_by}</Anchor>, which works on it.
        </Text>
      )}
      {ended && !problem.goal_id && !problem.fix && (
        <Text size="xs" c="dimmed" component="div">
          {/* Its issue's task when one worked on it, else the goal that held the issue, then what the planner says
              of that work. */}
          {problem.task_id
            ? <TaskName id={problem.task_id} size="xs" />
            : <Anchor component={Link} to={`/goals/${ended.id}`} size="xs">Goal {ended.id}</Anchor>}{" "}
          {ended.says}
        </Text>
      )}
      {problem.fix_error && <Text size="xs" c="dimmed" component="div" style={BREAKS}><Said raw={problem.fix_error} inline /></Text>}
      {active(problem) && problem.held && (
        <Text size="xs" c="dimmed" component="div" data-testid="health-held" style={BREAKS}>Its issue has no label: <Said raw={problem.held} inline /></Text>
      )}
      {problem.left_out && (
        <Text size="xs" c="dimmed" component="div" data-testid="health-left-out" style={BREAKS}>
          {problem.left_out.goal_id ? <Anchor component={Link} to={`/goals/${problem.left_out.goal_id}`} size="xs">Goal {problem.left_out.goal_id}</Anchor> : "A plan"}
          {" left its issue out: "}<Said raw={problem.left_out.reason} inline />
        </Text>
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

type CardProps = { problem: HealthProblem; list: HealthList; commit: string | null; stale: boolean };

export function HealthCard(props: CardProps) {
  const { problem } = props;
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
      {problem.routes ? (
        <Stack gap="md">
          <Group gap="xs">
            <Text size="sm" fw={600}>{problem.cause?.title}</Text>
            <HealthStatus problem={problem} />
          </Group>
          {problem.routes.map((route) => (
            <Stack key={JSON.stringify([route.signature, route.selection])} gap={6} role="group" aria-label={route.selection?.[0]?.key}>
              <Text size="sm" fw={500} style={BREAKS}>{route.selection?.[0]?.key}</Text>
              <Problem {...props} problem={route} />
            </Stack>
          ))}
        </Stack>
      ) : <Problem {...props} />}
    </Paper>
  );
}

function Problem(props: CardProps) {
  const { problem, list, commit, stale } = props;
  const [detail, setDetail] = useState(false);
  // The logs are a sysadmin's (the access table's logs area): a Muxxy dev who reads the problem is offered no link
  // to a page they cannot open.
  const readsLogs = useAccess().reads("logs");
  const { summary, next } = told(problem);
  // A cause's card says what is wrong and what to do in words code wrote, as a summary does in a model's.
  const cause = problem.cause;
  const said = !!problem.summary || !!cause;
  // Every line that logged it: one for a problem that is its own cause.
  const places: HealthPlace[] = problem.places?.length ? problem.places : [problem];
  const current = active(problem);
  const last = problem.freshness === "unknown" && problem.last_known;
  return (
      <Stack gap={6}>
        <Group justify="space-between" align="flex-start" gap="xs" wrap="wrap">
          <Group gap="md" wrap="wrap" style={{ minWidth: 0 }}>
            <HealthStatus problem={problem} />
            <Text size="sm" fw={500}>{problem.kind_chosen ? `${kindLabel(problem.kind)}, chosen` : kindLabel(problem.kind)}</Text>
            <Standing problem={problem} />
          </Group>
          {!stale && (problem.freshness || current) && (
            <Stack gap={4} align="flex-end">
              {/* Why the first button is first, as the planner says it, above the buttons it explains. */}
              {problem.why_first && <Text size="xs" ta="right" data-testid="health-why-first" style={BREAKS}>{problem.why_first}</Text>}
              <Actions problem={problem} list={list} />
            </Stack>
          )}
        </Group>
        {/* What it is about and what to do, when its record says: one card for every line that logged the cause. */}
        {cause && (
          <Box data-testid="health-cause">
            <Text size="sm" fw={600} style={BREAKS}>{cause.title}</Text>
            {current && (!problem.freshness || problem.attention) && <Text size="sm" component="div" data-testid="health-next-step" style={BREAKS}>{cause.remedy}</Text>}
          </Box>
        )}
        {/* A gap keeps the last known status, but never says the problem cleared. */}
        {problem.freshness && (
          <Text size="sm" data-testid="health-applies" style={BREAKS}>
            {problem.freshness_reason}
            {problem.evidence && <> Slow requests: {number(problem.evidence.slow)} of {number(problem.evidence.reads)}.</>}
            {problem.observed_through && <> Checked through<At iso={problem.observed_through} />.</>}
            {last && <> Last known status: {last.status}{last.priority && ` (${last.priority} priority)`}<At iso={last.end} />.</>}
          </Text>
        )}
        {!problem.freshness && !current && (
          <Text size="sm" data-testid="health-applies" style={BREAKS}>
            {problem.applies_reason ? `${problem.applies_reason}.` : `Not seen since ${timeOrDay(problem.last_seen)}.`}
          </Text>
        )}
        {/* The planner's few plain sentences on it, first, when it wrote them: model text, drawn through Said. */}
        {problem.summary && !cause && (
          <Box data-testid="health-summary">
            {summary && <Text size="sm" component="div" style={BREAKS}><Said raw={summary} inline /></Text>}
            {current && next && <Text size="sm" component="div" data-testid="health-next-step" style={BREAKS}>{next}</Text>}
          </Box>
        )}
        {current && problem.pattern && !said && (!problem.freshness || problem.recommended === "file_issue" && problem.buttons.includes("file_issue")) && (
          <Text size="sm" data-testid="health-pattern">Many tasks ended this way, so it needs a person to fix it. Press File issue to file an issue for them.</Text>
        )}
        {/* With a summary or a cause, what a service logged is the technical detail: closed until asked for. */}
        {said && (
          <Anchor component="button" type="button" size="xs" aria-expanded={detail} onClick={() => setDetail((o) => !o)} data-testid="health-detail-toggle" style={{ alignSelf: "flex-start" }}>
            {detail ? "Hide technical details" : places.length > 1 ? `Technical details: logged in ${places.length} places` : "Technical details"}
          </Anchor>
        )}
        {(!said || detail) &&
          places.map((place) => (
            <Place key={JSON.stringify([place.signature, place.service])} place={place} list={list} commit={commit} logs={readsLogs && !!place.search && problem.buttons.includes("open_logs")} dimmed={said} counted={places.length > 1} />
          ))}
        {problem.trend && <HealthTrend trend={problem.trend} />}
        <Seen problem={problem} />
        {problem.fix && <Fix fix={problem.fix} task={problem.task_id} error={problem.fix_error} />}
        {problem.tasks.length > 0 && Number(problem.tasks_usd ?? 0) > 0 && (
          <Text size="xs" c="dimmed" data-testid="health-tasks-usd">
            {`${problem.tasks.length} ${problem.tasks.length === 1 ? "task" : "tasks"} named here spent ${money(problem.tasks_usd)}`}
          </Text>
        )}
        <Names ids={[...problem.tasks, ...problem.goals]} />
        <Checked problem={problem} list={list} commit={commit} />
        <Notes problem={problem} />
        {problem.filing_error && (
          <Text size="xs" c="red" component="div" style={BREAKS}>Not filed: <Said raw={problem.filing_error} inline /></Text>
        )}
        {problem.dismissed && (
          <Text size="xs" c="dimmed" component="div" style={BREAKS}>Why dismissed: <Said raw={problem.dismissed.reason} inline /></Text>
        )}
      </Stack>
  );
}
