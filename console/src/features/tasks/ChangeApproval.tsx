import { useState, type ReactNode } from "react";
import { Anchor, Center, Code, Group, Loader, Paper, Stack, Text, Textarea, Title } from "@mantine/core";
import { IconAlertTriangle, IconArrowBackUp, IconBolt, IconCircleCheck, IconCircleDashed, IconGitMerge, IconRefresh, type Icon } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { Offered } from "../../access";
import { NotSent, type Run } from "../../action";
import { api, type ChangeApproval as Shown, type Task } from "../../api";
import { described } from "../../commands";
import { ActionButton } from "../../components/ActionButton";
import { ConfirmButton } from "../../components/ConfirmButton";
import { ReadFailed } from "../../components/ReadFailed";
import { AsWritten } from "../../components/Said";
import { Facts } from "../../components/ui";
import { readNow } from "../../data";
import { dateTimeWithZone, number } from "../../display";
import { approvers, whyHeld } from "./approvalWords";
import { useShownChange } from "./shownChange";
import { offers } from "./TaskManagerPanel";
import { TASK } from "./taskCommands";

// The longest comment Send back takes (tasks/approval_api.py SendBackIn).
const MOST = 4000;

const plural = (count: number, one: string, many = `${one}s`) => `${number(count)} ${count === 1 ? one : many}`;

// A fact of a change Muxxy has not read from GitHub.
const UNREAD = "Not read yet";

// How the change's checks stand on GitHub (code_hosts/base.py CHECKS_STATES), in words.
function checksSaid(checks: Shown["checks"]): string {
  if (!checks) return UNREAD;
  const named = (names: string[]) => (names.length ? `: ${names.join(", ")}` : "");
  if (checks.state === "passed") return "All passed";
  if (checks.state === "pending") return "Still running";
  if (checks.state === "failed") return `Failed${named(checks.failed)}`;
  if (checks.state === "missing") return `Not started${named(checks.missing)}`;
  if (checks.state === "stopped") return "Stopped before they finished";
  return "None";
}

const Files = ({ paths }: { paths: string[] }) => <Stack gap={2} align="flex-start">{paths.map((path) => <Code key={path}>{path}</Code>)}</Stack>;

// On the page of a task whose change to Muxxy's own repo waits for a person, or was sent back: what its approver
// reads before they press, and their buttons. The facts and the buttons are the service's (GET
// /v1/tasks/{id}/approval). While the change waits these are the page's only buttons that merge it
// (TaskManagerPanel.tsx offeredMoves). Whoever may not approve it, its author included, reads who can. A workflow
// change that waits to be pushed has its own panel for whoever may approve it (WorkflowApproval.tsx), and here says
// only why it waits and who can.
export function ChangeApproval({ task }: { task: Task }) {
  const push = task.waiting_on === "workflow_change";
  const waits = !!task.approval?.waits;
  const sentBack = !!task.approval?.sent_back;
  const shown = (waits || sentBack) && !push;
  const { data, error, more } = useShownChange(shown ? task.id : null);
  // The commit the page first showed. One that came since closes an open dialog, and the page says to read it.
  const [first, setFirst] = useState("");
  const head = data?.head_sha ?? "";
  if (head && !first) setFirst(head);
  const [comment, setComment] = useState("");
  if (push && waits && !offers(task, "approve_workflow_change")) {
    return <Panel title="Waiting for approval"><Facts items={why(task.approval?.needs, task.approval?.why)} /></Panel>;
  }
  if (!shown) return null;
  // A press names the commit on the page, so with none there is no button.
  const presses = head ? data?.presses ?? [] : [];
  const theirs = presses.length > 0 || (!head && !!task.approval?.presses.length);
  const title = sentBack ? "Sent back" : theirs ? "Waiting for your approval" : "Waiting for approval";
  return (
    <Panel title={title}>
      {error && <ReadFailed what="the change" error={error} more={more} />}
      {!data && !error && <Center h={120}><Loader aria-label="Loading the change" /></Center>}
      {data && (
        <>
          {sentBack && data.sent_back && (
            <Stack gap={4}>
              <Text size="sm" c="dimmed">{data.sent_back.by}, {dateTimeWithZone(data.sent_back.at)}</Text>
              <Text size="sm" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }} data-testid="sent-back-comment"><AsWritten>{data.sent_back.comment}</AsWritten></Text>
            </Stack>
          )}
          {data.read_now === false && <Text size="sm" role="status">{unread(head, theirs)}</Text>}
          <Facts items={facts(task, data, theirs, sentBack)} />
          <Review taskId={task.id} data={data} />
          {presses.length > 0 && first && head !== first && <Text size="sm" fw={600} role="status">The pull request got a new commit after this page loaded. Read the change before you press.</Text>}
          {presses.length > 0 && <Presses key={head} taskId={task.id} head={head} presses={presses} comment={comment} onComment={setComment} />}
        </>
      )}
    </Panel>
  );
}

// What the page says while GitHub does not answer. head: the commit of the change as Muxxy last read it, if it has.
// theirs: the reader may approve it.
function unread(head: string, theirs: boolean): string {
  if (head) return "GitHub did not answer, so this is the change as Muxxy last read it. Muxxy keeps trying.";
  return `GitHub did not answer, so Muxxy has not read this change yet. It keeps trying${theirs ? ", and the buttons show here once it has" : ""}.`;
}

function Panel({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Paper withBorder p="md" mt="sm" mb="md" component="section" aria-label={title} data-testid="approval">
      <Stack gap="md">
        <Title order={2} size="h4">{title}</Title>
        {children}
      </Stack>
    </Paper>
  );
}

// Why it waits, and who can approve it, each once the service says it. may: the reader has buttons for it, so who can
// is left out, unless no reason is given, as when the trust numbers cannot be used: then it is all there is to say.
function why(needs: string | undefined, reason: string | undefined, may = false): [string, ReactNode][] {
  const said: [string, string][] = [["Why it waits", whyHeld(reason)], ["Who can approve it", may && reason ? "" : approvers(needs)]];
  return said.filter(([, words]) => words).map(([label, words]) => [label, <Text size="sm">{words}</Text>]);
}

// What the change is and why it waits. A fact the service leaves out has no row.
function facts(task: Task, data: Shown, may: boolean, sentBack: boolean): [string, ReactNode][] {
  const { files = [], protected_files: held = [], authors = [], approved } = data;
  const size = files.length ? `${plural(files.length, "file")}, ${plural(data.lines_added ?? 0, "line")} added, ${number(data.lines_removed ?? 0)} removed` : UNREAD;
  const rows: [string, ReactNode][] = [];
  if (authors.length) rows.push(["Changed by", authors.join(", ")]);
  if (!sentBack) rows.push(...why(data.needs || task.approval?.needs, data.why || task.approval?.why, may));
  rows.push(["Size", size], ["Checks", checksSaid(data.checks)], ["Protected files", held.length ? <Files paths={held} /> : files.length ? "None" : UNREAD]);
  if (approved?.ended) {
    rows.push(["Earlier approval", (
      <Stack gap={4}>
        <Text size="sm">{approved.by}{approved.yolo && ", by YOLO"}, {dateTimeWithZone(approved.at)}. {approved.ended}</Text>
        {approved.changed_since.length > 0 && <><Text size="sm">Changed since:</Text><Files paths={approved.changed_since} /></>}
      </Stack>
    )]);
  }
  return rows.map(([label, value]) => [label, typeof value === "string" ? <Text size="sm">{value}</Text> : value]);
}

interface Finding { path?: string | null; line?: number | null; body?: string }

function Verdict({ icon: Icon, color, says, link, summary, findings = [] }: { icon: Icon; color: string; says: string; link?: ReactNode; summary?: string; findings?: Finding[] }) {
  return (
    <Stack gap={4}>
      <Group gap={6} wrap="nowrap" align="flex-start">
        <Icon size={18} color={color} aria-hidden style={{ flexShrink: 0, marginTop: 2 }} />
        <Group gap={6}>
          <Text size="sm" fw={600}>{says}</Text>
          {link}
        </Group>
      </Group>
      {summary && <Text size="sm" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}><AsWritten>{summary}</AsWritten></Text>}
      {findings.map((finding, i) => (
        <Text key={i} size="sm" style={{ overflowWrap: "anywhere" }}>
          {finding.path && <Code>{finding.path}{finding.line ? `:${finding.line}` : ""}</Code>} <AsWritten>{finding.body ?? ""}</AsWritten>
        </Text>
      ))}
    </Stack>
  );
}

const GOOD = "var(--mantine-color-teal-6)", BAD = "var(--mantine-color-orange-6)", NONE = "var(--mantine-color-dimmed)";

// What Muxxy's last review of the change said, and the security review's word where one ran.
function Review({ taskId, data }: { taskId: string; data: Shown }) {
  const { review, security_review: security } = data;
  const open = (review?.findings ?? []).filter((finding) => !finding.dismissed);
  const passed = !!review && (review.verdict === "clean" || !open.length);
  const older = review?.head_sha && data.head_sha && review.head_sha !== data.head_sha ? " an earlier commit" : "";
  const link = <Anchor component={Link} to={`/tasks/${taskId}?tab=reviews`} size="sm">See the review</Anchor>;
  // Muxxy cannot tell whether the security review read this commit: GitHub did not answer, or the review came first.
  const which = security?.current === false ? " an earlier commit" : "";
  const secured = security?.current == null ? "The last security review" : "The security review";
  return (
    <>
      {!review && <Verdict icon={IconCircleDashed} color={NONE} says="Muxxy has not reviewed it yet" />}
      {review && passed && <Verdict icon={IconCircleCheck} color={GOOD} says={older ? `Muxxy's review passed${older}` : "Muxxy's review passed"} link={link} summary={review.summary} />}
      {review && !passed && <Verdict icon={IconAlertTriangle} color={BAD} says={`Muxxy's review left ${plural(open.length, "finding")}${older ? ` on${older}` : ""}`} link={link} summary={review.summary} findings={open} />}
      {security && <Verdict icon={security.passed ? IconCircleCheck : IconAlertTriangle} color={security.passed ? GOOD : BAD} says={security.passed ? `${secured} passed${which}` : `${secured} refused${which || " it"}`} summary={security.summary} findings={security.passed ? [] : security.findings} />}
    </>
  );
}

// The buttons the service offers this reader, in its order. Each names the commit the page shows, so a press never
// approves a commit that came later: the service refuses it, and the change is read again.
function Presses({ taskId, head, presses, comment, onComment }: { taskId: string; head: string; presses: string[]; comment: string; onComment: (comment: string) => void }) {
  const press = (go: (run: Run) => Promise<unknown>) => async (run: Run) => {
    try {
      await go(run);
    } catch (err) {
      // A press is refused when the change moved on: a new commit, or somebody else's press. The page then shows both.
      void Promise.all([readNow(api.task(taskId)), readNow(api.taskApproval(taskId))]);
      throw err;
    }
  };
  const buttons: Record<string, ReactNode> = {
    yolo: (
      <ConfirmButton
        key="yolo"
        size="sm"
        color="teal"
        leftSection={<IconBolt size={16} />}
        label="YOLO"
        title="YOLO this change?"
        says="Muxxy reviews the change once more, fixes anything it finds, then merges it. It counts as your approval. You're asked again if Muxxy can't fix what it finds, or if someone else changes it."
        onConfirm={press((run) => run(api.approveYolo(taskId, head)))}
      />
    ),
    merge: (
      <ConfirmButton
        key="merge"
        size="sm"
        variant="default"
        leftSection={<IconGitMerge size={16} />}
        label="Merge now"
        title="Merge this change now?"
        says="It merges as it is once its checks pass, with no other review. It counts as your approval, and you cannot undo the merge from here."
        onConfirm={press((run) => run(described(TASK.merge, { task: taskId, commit: head })))}
      />
    ),
    review: (
      <ActionButton key="review" size="sm" variant="default" leftSection={<IconRefresh size={16} />} doing="Asking for a review…" run={press((run) => run(api.reviewAgain(taskId, head)))}>
        Review again
      </ActionButton>
    ),
    send_back: (
      <ConfirmButton
        key="send_back"
        size="sm"
        variant="default"
        leftSection={<IconArrowBackUp size={16} />}
        label="Send back"
        title="Send this change back?"
        says={
          <Stack gap="sm">
            <Text size="sm">Its author reads your comment on this page.</Text>
            <Textarea label="Comment" required autosize minRows={3} maxLength={MOST} value={comment} onChange={(event) => onComment(event.currentTarget.value)} data-autofocus />
          </Stack>
        }
        onConfirm={(run) => {
          const words = comment.trim();
          if (!words) throw new NotSent("Write the comment first.", "The change's author reads it.");
          return press((send) => send(api.sendChangeBack(taskId, head, words)))(run);
        }}
      />
    ),
  };
  // Drawn for whoever the service offers them, who may only read the rest of the task (access.ts Offered).
  return <Offered><Group gap="sm" data-testid="approval-presses">{presses.map((name) => buttons[name])}</Group></Offered>;
}
