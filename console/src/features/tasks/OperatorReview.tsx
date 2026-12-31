import { useState } from "react";
import { Button, Checkbox, Group, NumberInput, Stack, Text, Textarea } from "@mantine/core";
import { IconUserCheck } from "@tabler/icons-react";
import { api, type ReviewRound, type Task } from "../../api";
import { PickedName, Unreadable } from "../../components/PickedName";
import { ActionButton } from "../../components/ActionButton";
import { useAction, type Run } from "../../action";
import { useData } from "../../data";
import { offers } from "./TaskManagerPanel";
import { Offered } from "../../access";
import { PullFinding, repoOf } from "./PullFinding";
import { Notice } from "../../components/Notice";

// An operator's own review of a task's pull request, in place of leaving the round to the agent.
//
// Take over this review claims the round: the agent's review still finishes, and the round then waits for the
// operator's verdict. They start from the agent's findings, keep the ones that are right, add their own, and
// submit. With nothing kept or added the round is clean; otherwise the fix run is asked for exactly those. Their
// review is posted on the pull request under their name. Give it back returns the round to the agent's verdict.

interface Own {
  path: string;
  line: number | string;
  body: string;
}

// Whether a review can be taken over now: the served moves offer it (moves.served) while the task runs with a
// pull request and no one holds its review.
export const canTakeOver = (task: Pick<Task, "standing">) => offers(task, "take_over_review");

// Busy from the press until the page shows the task it answers, with a failure beside it (action.ts). onChanged:
// what the page does once the review is the person's, such as opening the task's reviews.
export function TakeOverReview(props: { task: Task; onChanged?: (task: Task) => void; size?: "xs" | "sm"; variant?: string }) {
  if (!canTakeOver(props.task)) return null;
  const claim = async (run: Run) => {
    const claimed = await run(api.claimReview(props.task.id));
    props.onChanged?.(claimed);
  };
  // A served move: drawn for whoever may approve the task's changes (access.ts Offered).
  return (
    <Offered>
      <Group gap="xs">
        <ActionButton size={props.size ?? "xs"} variant={props.variant} color="violet" leftSection={<IconUserCheck size={14} />} doing="Taking over…" run={claim}>
          Take over this review
        </ActionButton>
      </Group>
    </Offered>
  );
}

// At the top of the task's page while an operator holds its review: what is happening, and once the agent's
// review has finished, the form the operator gives their verdict with.
// Each button is busy from the press until the page shows the task it answers, with a failure beside it; while one
// is busy, the others wait.
export function OperatorReview({ task, rounds }: { task: Task; rounds: ReviewRound[] }) {
  // The verdict is asked for once the agent's review has finished: the served moves offer it then.
  const waiting = offers(task, "give_verdict");
  const agent = rounds.length ? rounds[rounds.length - 1] : null;
  const [dropped, setDropped] = useState<Set<number>>(new Set());
  const [own, setOwn] = useState<Own[]>([]);
  const asking = useAction();
  const passing = useAction();
  const releasing = useAction();
  const busy = asking.busy || passing.busy || releasing.busy;
  // The files the pull request changes, as the Changes tab reads them: null while loading.
  const reading = Boolean(task.review_claimed_by) && waiting;
  const diff = useData(reading ? api.pullDiff(task.id) : null);
  const changed = diff.data ? diff.data.files.map((f) => f.path) : null;
  const unreadable = diff.data ? null : diff.error;
  // Shown while someone holds the review: the served moves then offer to give it back.
  if (!task.review_claimed_by || !offers(task, "release_review")) return null;
  const who = task.review_claimed_by;
  const findings = waiting && agent ? agent.findings : [];
  const keep = findings.map((_, i) => i + 1).filter((n) => !dropped.has(n));
  const added = own.filter((f) => f.body.trim());
  const asks = keep.length + added.length;

  const verdict = (clean: boolean) => (run: Run) =>
    run(api.reviewVerdict(task.id, {
      verdict: clean ? "clean" : "changes",
      keep: clean ? [] : keep,
      findings: clean ? [] : added.map((f) => ({ body: f.body.trim(), ...(f.path.trim() ? { path: f.path.trim() } : {}), ...(Number(f.line) >= 1 ? { line: Number(f.line) } : {}) })),
    }));
  const edit = (i: number, change: Partial<Own>) => setOwn((now) => now.map((f, n) => (n === i ? { ...f, ...change } : f)));

  // Its verdict and its release are served moves: drawn for whoever may approve the task's changes (access.ts Offered).
  return (
    <Offered>
    <Notice tone="review" title={waiting ? `This review is waiting for ${who}'s verdict` : `${who} took over this review`} icon={<IconUserCheck size={18} />} mb="md" role="alert" data-testid="operator-review">
      <Stack gap="sm">
        {!waiting ? (
          <Text size="sm">The agent's review is still running. When it finishes, {who} gives the verdict, starting from the agent's findings.</Text>
        ) : (
          <>
            <Text size="sm">
              The agent's review {agent ? `came back ${agent.verdict === "clean" ? "clean" : `with ${findings.length} ${findings.length === 1 ? "finding" : "findings"}`}` : "has finished"}.
              Keep the findings that are right, add your own, and submit. The fix run works on exactly what you submit. If you submit no findings, the round counts as clean.
            </Text>
            {findings.map((f, i) => (
              <PullFinding
                key={i}
                finding={f}
                repo={repoOf(task.pr_url)}
                commit={agent?.head_sha}
                lead={(
                  <Checkbox
                    checked={!dropped.has(i + 1)}
                    onChange={(e) => {
                      const on = e.currentTarget.checked;
                      setDropped((now) => {
                        const next = new Set(now);
                        if (on) next.delete(i + 1);
                        else next.add(i + 1);
                        return next;
                      });
                    }}
                    aria-label={`Keep the agent's finding ${i + 1}`}
                  />
                )}
              />
            ))}
            {own.map((f, i) => (
              <Group key={i} gap="xs" align="flex-start" wrap="nowrap">
                <div>
                  <PickedName
                    label={`Path of your finding ${i + 1}`}
                    what="file"
                    where="The pull request"
                    value={f.path}
                    empty="path (optional)"
                    known={changed}
                    unreadable={unreadable}
                    testId={`path-unknown-${i + 1}`}
                    onCommit={(name) => edit(i, { path: name })}
                  />
                  <Unreadable what="changed files" error={unreadable} />
                </div>
                <NumberInput aria-label={`Line of your finding ${i + 1}`} placeholder="line" min={1} allowDecimal={false} value={f.line} onChange={(v) => edit(i, { line: v })} w={90} />
                <Textarea aria-label={`Your finding ${i + 1}`} placeholder="What needs to change, and why" autosize minRows={1} value={f.body} onChange={(e) => edit(i, { body: e.currentTarget.value })} style={{ flex: 1 }} />
                <Button size="compact-xs" variant="subtle" color="gray" mt={6} onClick={() => setOwn((now) => now.filter((_, n) => n !== i))}>Remove</Button>
              </Group>
            ))}
            <Group gap="sm">
              <Button size="xs" variant="default" onClick={() => setOwn((now) => [...now, { path: "", line: "", body: "" }])}>Add a finding</Button>
              <ActionButton size="xs" color="orange" action={asking} disabled={busy || !asks} doing="Submitting…" run={verdict(false)}>
                Submit: changes needed ({asks})
              </ActionButton>
              <ActionButton size="xs" color="teal" action={passing} disabled={busy || added.length > 0} doing="Submitting…" run={verdict(true)}>
                Submit: no change needed
              </ActionButton>
            </Group>
          </>
        )}
        <Group gap="sm">
          <ActionButton size="xs" variant="subtle" color="gray" action={releasing} disabled={busy} doing="Giving it back…" run={(run) => run(api.releaseReview(task.id))}>
            Give the review back to the agent
          </ActionButton>
        </Group>
      </Stack>
    </Notice>
    </Offered>
  );
}
