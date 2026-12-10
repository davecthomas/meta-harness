import { AsWritten, Said } from "../../components/Said";
import { errorText } from "../../components/ReadFailed";
import { useEffect, useState, type ReactNode } from "react";
import { offers } from "./TaskManagerPanel";
import { Alert, Anchor, Badge, Button, Card, Group, Modal, Stack, Text, Textarea } from "@mantine/core";
import { Link, useSearchParams } from "react-router-dom";
import { api, type ReviewRound, type Task } from "../../api";
import { Empty, when } from "../../components/ui";
import { CandidateName, OutcomeBadge, VerdictBadge } from "./words";
import { notMovedSend } from "../../action";

function repoOf(prUrl: string | null): string | null {
  const m = /github\.com\/([^/]+\/[^/]+)\/pull\//.exec(prUrl ?? "");
  return m ? m[1] : null;
}

function nextLine(round: ReviewRound, taskId: string) {
  const n = round.next;
  if (n.kind === "fix") return <Text size="sm">Sent to <Anchor component={Link} to={`/tasks/${taskId}?run=${encodeURIComponent(n.run_id ?? "")}`}>fix run {n.attempt ?? ""}</Anchor></Text>;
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
// findings linked to their lines at the reviewed commit, and what came next.
//
// While the task holds its newest review for an operator (waiting_on: review), each of that round's findings
// can be dismissed, with why, and Send to fix now ends the wait: the fix run is asked only for what is left.
export function Reviews({ task, rounds, onAnswered }: { task: Task; rounds: ReviewRound[]; onAnswered?: () => void }) {
  const [dismissing, setDismissing] = useState<{ round: number; n: number; body: string } | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // A round named in the address (?round=, as a review's box on the timeline opens it) is scrolled to and marked.
  const [params] = useSearchParams();
  const asked = Number(params.get("round")) || null;
  useEffect(() => {
    if (asked) document.querySelector(`[data-testid="review-${asked}"]`)?.scrollIntoView?.({ block: "start", behavior: "smooth" });
  }, [asked, rounds.length]);
  if (!rounds.length) return <Empty>{noReviewYet(task)}</Empty>;
  const repo = repoOf(task.pr_url);
  // The served moves offer to start the fix run while the newest round waits for a person (moves.served).
  const held = offers(task, "proceed_review") ? rounds[rounds.length - 1].round : null;

  async function answer(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await action();
      setDismissing(null);
      setReason("");
      onAnswered?.();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Stack gap="md">
      {held !== null && (
        <Alert color="orange" title={`Round ${held} is waiting for you before its fix run starts`} role="alert">
          <Stack gap="xs">
            <Text size="sm"><Said served={task.said} raw={task.status_reason} inline /></Text>
            <Text size="sm">Dismiss any wrong finding and say why. The fix run handles the rest; if none are left, the round counts as clean.</Text>
            <Group gap="sm">
              <Button size="xs" loading={busy} onClick={() => void answer(() => notMovedSend(api.proceedReview(task.id, held)))}>Send to fix now</Button>
              {error && <Text size="sm" c="red">{error}</Text>}
            </Group>
          </Stack>
        </Alert>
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
                <CandidateName pair={r.reviewer} />
                {r.reviewed_at && <Text size="xs" c="dimmed">{when(r.reviewed_at)}</Text>}
              </Group>
              {r.head_sha && repo && (
                <Text size="xs" c="dimmed">at commit <Anchor href={`https://github.com/${repo}/commit/${r.head_sha}`} target="_blank" ff="monospace" size="xs">{r.head_sha.slice(0, 7)}</Anchor></Text>
              )}
            </Group>
            {r.summary && (
              <Text size="sm" style={{ whiteSpace: "pre-wrap" }}><AsWritten>{r.summary}</AsWritten></Text>
            )}
            {r.findings.length > 0 && (
              <Stack gap={4}>
                {r.findings.map((f, i) => (
                  <Group key={i} gap="xs" align="flex-start" wrap="nowrap" data-testid={`finding-${r.round}-${f.n ?? i + 1}`} opacity={f.dismissed ? 0.6 : 1}>
                    {f.path && repo && r.head_sha ? (
                      <Anchor href={`https://github.com/${repo}/blob/${r.head_sha}/${f.path}${f.line ? `#L${f.line}` : ""}`} target="_blank" ff="monospace" size="xs" style={{ whiteSpace: "nowrap" }}>
                        {f.path}{f.line ? `:${f.line}` : ""}
                      </Anchor>
                    ) : f.path ? <Text ff="monospace" size="xs">{f.path}</Text> : null}
                    <Text size="sm" td={f.dismissed ? "line-through" : undefined}>{f.body}</Text>
                    <OutcomeBadge outcome={f.outcome} />
                    {f.dismissed && (
                      <Badge color="gray" variant="light" tt="none" style={{ flexShrink: 0 }} title={f.dismissed.reason}>
                        dismissed{f.dismissed.by ? ` by ${f.dismissed.by}` : ""}: <AsWritten>{f.dismissed.reason}</AsWritten>
                      </Badge>
                    )}
                    {held === r.round && !f.dismissed && (
                      <Button
                        size="compact-xs"
                        variant="light"
                        color="orange"
                        style={{ flexShrink: 0 }}
                        aria-label={`Dismiss finding ${f.n ?? i + 1}`}
                        onClick={() => setDismissing({ round: r.round, n: f.n ?? i + 1, body: f.body })}
                      >
                        Dismiss
                      </Button>
                    )}
                  </Group>
                ))}
              </Stack>
            )}
            <Group justify="space-between">
              {nextLine(r, task.id)}
              <Group gap="md">
                {r.run_id && (
                  <Anchor component={Link} to={`/tasks/${task.id}?run=${encodeURIComponent(r.run_id)}`} size="xs">Show review run</Anchor>
                )}
                {r.review_url && <Anchor href={r.review_url} target="_blank" size="xs">The review on GitHub</Anchor>}
              </Group>
            </Group>
          </Stack>
        </Card>
      ))}
      <Modal opened={dismissing !== null} onClose={() => setDismissing(null)} title={`Dismiss finding ${dismissing?.n ?? ""}`}>
        <Stack gap="md">
          <Text size="sm" c="dimmed">{dismissing?.body}</Text>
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
            <Button
              color="orange"
              loading={busy}
              disabled={!reason.trim()}
              onClick={() => dismissing && void answer(() => notMovedSend(api.dismissFinding(task.id, dismissing.round, dismissing.n, reason.trim())))}
            >
              Dismiss the finding
            </Button>
          </Group>
        </Stack>
      </Modal>
    </Stack>
  );
}
