import { ApiError, notMoved } from "../../client";
import { useEffect, useState } from "react";
import { useWorkChanged } from "../goals/goalSync";
import { useNavigate } from "react-router-dom";
import { Anchor, Box, Center, Group, Loader, Paper, Stack, Text, Title, Tooltip } from "@mantine/core";
import { api } from "../../api";
import { when } from "../../components/ui";
import type { PullRequestCell, PullRequests, RepoActivity } from "./api";
import { errorText, ReadFailed } from "../../components/ReadFailed";
import { heldBy, useOutside } from "../../components/Outside";

// What each pull request state means, and its color: the two that need an operator are the strongest. Blocked
// and waiting count the pull requests whose tasks the Task Manager says the operator has, as Needs you does.
export const PR_STATES = [
  { key: "blocked", label: "Blocked", color: "var(--mantine-color-red-6)" },
  { key: "waiting", label: "Waiting", color: "var(--mantine-color-orange-5)" },
  { key: "in_review", label: "In review", color: "var(--mantine-color-blue-5)" },
  // Open on the code host with its task over: nobody is asked to act on it, so it is not counted as waiting.
  { key: "left_open", label: "Left open", color: "var(--mantine-color-gray-7)" },
  { key: "merged", label: "Merged", color: "var(--mantine-color-teal-3)" },
  { key: "closed", label: "Closed", color: "var(--mantine-color-gray-5)" },
] as const;
// A pull request whose task an outside system holds: it asks nothing of anyone, whatever state it was in.
const HELD = { key: "held", label: "Waiting on a service", color: "var(--mantine-color-gray-4)" } as const;
const STATE_COLOR = Object.fromEntries([...PR_STATES, HELD].map((s) => [s.key, s.color])) as Record<string, string>;
// The state a cell draws: held, for a task in the set an outside system holds.
const drawn = (pr: PullRequestCell, held: ReadonlySet<string>): string => (held.has(pr.task_id) ? HELD.key : pr.state);
const CELL = 14;

function Cell({ pr, open, held }: { pr: PullRequestCell; open: (pr: PullRequestCell) => void; held: ReadonlySet<string> }) {
  const shown = drawn(pr, held);
  const state = shown === HELD.key ? "waiting on a service" : pr.state.replace("_", " ");
  const label = (
    <Stack gap={2}>
      <Text size="xs" fw={600}>{pr.title}</Text>
      <Text size="xs">{pr.repo} #{pr.pr_url.split("/").pop()} · {state}</Text>
      <Text size="xs">Opened {when(pr.opened_at)}, {state} since {when(pr.state_at)}</Text>
      <Text size="xs">{pr.fix_rounds} fix round{pr.fix_rounds === 1 ? "" : "s"}</Text>
    </Stack>
  );
  return (
    <Tooltip label={label} withArrow>
      <Box
        role="link"
        tabIndex={0}
        aria-label={`${pr.title}: ${state}`}
        data-testid={`cell-${pr.task_id}`}
        data-state={shown}
        onClick={() => open(pr)}
        onKeyDown={(e) => e.key === "Enter" && open(pr)}
        style={{ width: CELL, height: CELL, borderRadius: 3, background: STATE_COLOR[shown], cursor: "pointer" }}
      />
    </Tooltip>
  );
}

// One repo's pull requests, oldest on the left, colored by state, with how many are in each state.
function RepoPullRequests({ repo, prs, held }: { repo: RepoActivity; prs: PullRequestCell[]; held: ReadonlySet<string> }) {
  const navigate = useNavigate();
  const open = (pr: PullRequestCell) =>
    navigate(`/tasks/${pr.task_id}` + (pr.latest_run_id ? `?run=${encodeURIComponent(pr.latest_run_id)}` : ""));
  const count = (state: string) => prs.filter((p) => drawn(p, held) === state).length;
  return (
    <Paper p="md" radius="md" withBorder data-testid={`repo-activity-${repo.repo}`}>
      <Group justify="space-between" gap="xs" mb="sm">
        <Title order={3} fz="md" fw={500} ff="monospace" style={{ overflowWrap: "anywhere", minWidth: 0 }}>
          <Anchor href={`https://github.com/${repo.repo}`} target="_blank" rel="noreferrer" inherit>{repo.repo}</Anchor>
        </Title>
        <Text size="xs" c="dimmed">{repo.total} pull request{repo.total === 1 ? "" : "s"} · last contribution {when(repo.contributed_at)}</Text>
      </Group>
      <Group gap={3}>
        {prs.map((pr) => <Cell key={pr.task_id} pr={pr} open={open} held={held} />)}
      </Group>
      <Group gap="md" mt="sm">
        {[...PR_STATES, ...(count(HELD.key) ? [HELD] : [])].map((s) => (
          <Group key={s.key} gap={4}>
            <Box w={10} h={10} style={{ borderRadius: 2, background: s.color }} />
            <Text size="xs">{s.label} {count(s.key)}</Text>
          </Group>
        ))}
        {repo.left_out > 0 && <Text size="xs" c="dimmed">{repo.left_out} older not shown</Text>}
      </Group>
    </Paper>
  );
}

// During a deploy, a planner from before this tab answers with no repos. That is a failed read: shown as it
// is, it would say there are no pull requests.
async function read(): Promise<PullRequests> {
  const found = await notMoved(api.pullRequests());
  if (!Array.isArray(found.repos)) throw new ApiError(502, "Muxxy is being updated");
  return found;
}

// Each repo's pull requests of the last 13 weeks, the repos in the planner's order: the most recent
// contribution first. A cell opens its task's latest run. A failed read keeps what the last one found.
export function Activity() {
  const [found, setFound] = useState<PullRequests | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const load = () =>
    void read().then(
      (now) => {
        setFound(now);
        setFailed(null);
      },
      (err) => setFailed(errorText(err)),
    );
  useEffect(load, []);
  useWorkChanged(load);
  // While an outside system is down, the tasks it holds: their cells are drawn as waiting on it.
  const down = useOutside().length;
  const [held, setHeld] = useState<ReadonlySet<string>>(new Set());
  useEffect(() => {
    if (!down) return setHeld(new Set());
    let stale = false;
    notMoved(api.tasks({ hasIt: "outside" }, 0, 200)).then((page) => !stale && setHeld(new Set(page.items.filter((t) => heldBy(t)).map((t) => t.id))), () => undefined);
    return () => {
      stale = true;
    };
  }, [down, found]);
  if (!found && !failed) return <Center h={200}><Loader aria-label="Loading the pull requests" /></Center>;
  return (
    <>
      <Title order={2} fz="lg" mb="sm">GitHub activity from Muxxy</Title>
      {failed && <ReadFailed what="the pull requests" error={failed} />}
      {found?.repos.length === 0 && (
        <Paper withBorder p="lg" radius="md" data-testid="no-repo-activity">
          <Text fw={600}>No pull requests in the last {found.days} days</Text>
          <Text size="sm" c="dimmed">A repository in Settings shows here once Muxxy opens a pull request in it.</Text>
        </Paper>
      )}
      <Stack gap="md">
        {found?.repos.map((repo) => (
          <RepoPullRequests key={repo.repo} repo={repo} prs={found.prs.filter((pr) => pr.repo === repo.repo)} held={held} />
        ))}
      </Stack>
    </>
  );
}
