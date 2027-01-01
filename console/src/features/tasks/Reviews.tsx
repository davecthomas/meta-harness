import { AsWritten, Said } from "../../components/Said";
import { useEffect, useState, type ReactNode } from "react";
import { offers } from "./TaskManagerPanel";
import { Anchor, Badge, Button, Card, Group, Modal, Stack, Text, Textarea } from "@mantine/core";
import { Link, useSearchParams } from "react-router-dom";
import { api, type ReviewRound, type Task } from "../../api";
import { ModelCall } from "../../components/ModelCall";
import { Empty } from "../../components/ui";
import { CandidateName, OutcomeBadge, VerdictBadge } from "./words";
import { ActionButton } from "../../components/ActionButton";
import { CommandButton } from "../../components/CommandButton";
import { TASK } from "./taskCommands";
import { useTaskAddress } from "./taskAddress";
import type { Run } from "../../action";
import { Offered } from "../../access";
import { dateTimeWithZone } from "../../display";
import { briefly } from "../../plainLines";
import { PullFinding, repoOf } from "./PullFinding";
import { Notice } from "../../components/Notice";

function nextLine(round: ReviewRound, runAt: (run: string) => string) {
  const n = round.next;
  if (n.kind === "fix") return <Text size="sm">Sent to <Anchor component={Link} to={runAt(n.run_id ?? "")}>fix run {n.attempt ?? ""}</Anchor></Text>;
  if (n.kind === "merged") return <Text size="sm">Merged</Text>;
  if (n.kind === "reviewed_again") return <Text size="sm">Reviewed again, because the pull request got a new commit before the next step</Text>;
  if (n.kind === "waiting") return <Text size="sm">Waiting for a person{n.reason ? <>: <Said raw={n.reason} inline /></> : ""}</Text>;
  if (n.kind === "ended") return <Text size="sm">The reviews stopped{n.reason ? <>: <Said raw={n.reason} inline /></> : ""}</Text>;
  return <Text size="sm" c="dimmed">Still in progress</Text>;
}

// What a task in each status says when its pull request has no review yet: words only.
const NO_REVIEW_YET: Record<string, string> = { running: "No review yet. The checks or the review are still running." };

// Why a pull request has no review yet, from its task's state.
function noReviewYet(task: Task): ReactNode {
  return NO_REVIEW_YET[task.status] ?? (task.status_reason ? <>No review: <Said served={task.said} raw={task.status_reason} inline /></> : "No review.");
}

// Every review round on a task's pull request: the verdict, who reviewed which commit, the summary, the
// findings as their pull request shows them (PullFinding), and what came next.
//
// While the task holds its newest review for an operator (waiting_on: review), each of that round's findings
// can be dismissed, with why, and Send to fix now ends the wait: the fix run is asked only for what is left.
// Send to fix now and Dismiss the finding are busy from the press until the page shows the answer, each with a
// failure beside it (action.ts).
export function Reviews({ task, rounds }: { task: Task; rounds: ReviewRound[] }) {
  const [dismissing, setDismissing] = useState<{ round: number; n: number; says: string } | null>(null);
  const [reason, setReason] = useState("");
  // A round named in the address (?round=, as a review's box on the timeline opens it) is scrolled to and marked.
  const [params] = useSearchParams();
  const address = useTaskAddress();
  const runAt = (run: string) => address(task.id, { run });
  const asked = Number(params.get("round")) || null;
  useEffect(() => {
    if (asked) document.querySelector(`[data-testid="review-${asked}"]`)?.scrollIntoView?.({ block: "start", behavior: "smooth" });
  }, [asked, rounds.length]);
  if (!rounds.length) return <Empty>{noReviewYet(task)}</Empty>;
  const repo = repoOf(task.pr_url);
  // The served moves offer to start the fix run while the newest round waits for a person (moves.served).
  const held = offers(task, "proceed_review") ? rounds[rounds.length - 1].round : null;

  const dismiss = async (run: Run) => {
    if (!dismissing) return;
    await run(api.dismissFinding(task.id, dismissing.round, dismissing.n, reason.trim()));
    setDismissing(null);
    setReason("");
  };

  return (
    <Stack gap="md">
      {held !== null && (
        <Notice tone="ask" title={`Round ${held} is waiting for you before its fix run starts`} role="alert">
          <Stack gap="xs">
            <Text size="sm"><Said served={task.said} raw={task.status_reason} inline /></Text>
            <Text size="sm">Dismiss any wrong finding and say why. The fix run handles the rest; if none are left, the round counts as clean.</Text>
            <Group gap="sm">
              {/* A served move: drawn for whoever may approve the task's changes (access.ts Offered). */}
              <Offered><CommandButton command={TASK.proceed_review} given={{ task: task.id, round: held }} size="xs" doing="Sending…" /></Offered>
            </Group>
          </Stack>
        </Notice>
      )}
      {rounds.map((r) => (
        <Card
          key={r.round}
          withBorder
          padding="md"
          data-testid={`review-${r.round}`}
          data-asked={asked === r.round || undefined}
          style={asked === r.round ? { borderColor: "var(--mantine-primary-color-filled)", boxShadow: "0 0 0 2px var(--mantine-primary-color-light)" } : undefined}
        >
          <Stack gap="xs">
            <Group justify="space-between">
              <Group gap="xs">
                <Text fw={650}>Round {r.round}</Text>
                <VerdictBadge verdict={r.verdict} />
                {!r.provenance && <CandidateName pair={r.reviewer} />}
                {!r.provenance?.at && r.reviewed_at && <Text size="xs" c="dimmed">{dateTimeWithZone(r.reviewed_at)}</Text>}
              </Group>
              {r.head_sha && repo && (
                <Text size="xs" c="dimmed">at commit <Anchor href={`https://github.com/${repo}/commit/${r.head_sha}`} target="_blank" ff="monospace" size="xs">{r.head_sha.slice(0, 7)}</Anchor></Text>
              )}
            </Group>
            <ModelCall call={r.provenance} pair={r.reviewer} />
            {r.summary && (
              <Text size="sm" style={{ whiteSpace: "pre-wrap" }}><AsWritten>{r.summary}</AsWritten></Text>
            )}
            {r.findings.length > 0 && (
              <Stack gap="xs">
                {r.findings.map((f, i) => {
                  const n = f.n ?? i + 1;
                  return (
                    <PullFinding
                      key={n}
                      finding={f}
                      repo={repo}
                      commit={r.head_sha}
                      over={!!f.dismissed}
                      testId={`finding-${r.round}-${n}`}
                      marks={(f.outcome || f.dismissed) && (
                        <>
                          <OutcomeBadge outcome={f.outcome} />
                          {f.dismissed && (
                            <Badge color="gray" variant="light" tt="none" title={f.dismissed.reason}>
                              dismissed{f.dismissed.by ? ` by ${f.dismissed.by}` : ""}: <AsWritten>{f.dismissed.reason}</AsWritten>
                            </Badge>
                          )}
                        </>
                      )}
                      action={held === r.round && !f.dismissed && (
                        <Button size="xs" variant="default" aria-label={`Dismiss finding ${n}`} onClick={() => setDismissing({ round: r.round, n, says: briefly(f, f.body) })}>Dismiss</Button>
                      )}
                    />
                  );
                })}
              </Stack>
            )}
            <Group justify="space-between">
              {nextLine(r, runAt)}
              <Group gap="md">
                {r.run_id && (
                  <Anchor component={Link} to={runAt(r.run_id)} size="xs">Show review run</Anchor>
                )}
                {r.review_url && <Anchor href={r.review_url} target="_blank" size="xs">The review on GitHub</Anchor>}
              </Group>
            </Group>
          </Stack>
        </Card>
      ))}
      <Modal opened={dismissing !== null} onClose={() => setDismissing(null)} title={`Dismiss finding ${dismissing?.n ?? ""}`}>
        <Stack gap="md">
          <Text size="sm" c="dimmed">{dismissing?.says}</Text>
          <Textarea
            label="Why"
            description="Shown on this review and posted on the pull request."
            autosize
            minRows={2}
            value={reason}
            onChange={(e) => setReason(e.currentTarget.value)}
          />
          <Group justify="flex-end">
            <Button variant="default" onClick={() => setDismissing(null)}>Cancel</Button>
            <ActionButton color="orange" disabled={!reason.trim()} doing="Dismissing…" run={dismiss}>
              Dismiss the finding
            </ActionButton>
          </Group>
        </Stack>
      </Modal>
    </Stack>
  );
}
