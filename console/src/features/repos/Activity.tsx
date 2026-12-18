import { ActionIcon, Anchor, Box, Center, Group, Loader, Paper, Stack, Text, Title } from "@mantine/core";
import { useSearchParams } from "react-router-dom";
import { api } from "../../api";
import { useData } from "../../data";
import { useNow } from "../../clock";
import { when } from "../../components/ui";
import type { RepoActivity } from "./api";
import { ReadFailed } from "../../components/ReadFailed";
import { DayGrid } from "./DayGrid";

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
// One repo's days of activity as a grid shaded by how much Muxxy did, with how many pull requests are in each state.
function RepoPullRequests({ repo, today, year }: { repo: RepoActivity; today: Date; year: number }) {
  const states = repo.states;
  return (
    <Paper p="md" radius="md" withBorder data-testid={`repo-activity-${repo.repo}`}>
      <Group justify="space-between" gap="xs" mb="sm">
        <Title order={3} fz="md" fw={500} ff="monospace" style={{ overflowWrap: "anywhere", minWidth: 0 }}>
          <Anchor href={`https://github.com/${repo.repo}`} target="_blank" rel="noreferrer" inherit>{repo.repo}</Anchor>
        </Title>
        <Text size="xs" c="dimmed">{repo.total} pull request{repo.total === 1 ? "" : "s"} · last contribution {when(repo.contributed_at)}</Text>
      </Group>
      <DayGrid days={repo.days ?? []} year={year} today={today} />
      <Group gap="md" mt="sm">
        {[...PR_STATES, ...(states.held ? [HELD] : [])].map((s) => (
          <Group key={s.key} gap={4}>
            <Box w={10} h={10} style={{ borderRadius: 2, background: s.color }} />
            <Text size="xs">{s.label} {states[s.key]}</Text>
          </Group>
        ))}
      </Group>
    </Paper>
  );
}

// The year the address names (`year`), the current one when it names none or something else.
function yearOf(asked: string | null, current: number): number {
  const year = Number(asked);
  return asked !== null && Number.isInteger(year) ? year : current;
}

// Each repo's days of one calendar year, the repos in the planner's order: the most recent contribution first.
// The year is in the address, so the browser's back and forward buttons step between years. A failed read keeps
// what the last one found, and so does a new year's read until it lands.
export function Activity() {
  const now = useNow(true, 60_000);
  const today = new Date(now);
  const current = today.getFullYear();
  const [params, setParams] = useSearchParams();
  const year = yearOf(params.get("year"), current);
  const { data: found, error: failed, more } = useData(api.pullRequests(year), { keep: true });
  if (!found && !failed) return <Center h={200}><Loader aria-label="Loading the pull requests" /></Center>;
  const go = (to: number) => setParams((was) => { const next = new URLSearchParams(was); next.set("year", String(to)); return next; });
  const first = found?.first_year ?? year;
  return (
    <>
      <Title order={2} fz="lg" mb="sm">GitHub activity from Muxxy</Title>
      <Group gap="xs" mb="md" data-testid="activity-year">
        <ActionIcon variant="default" aria-label="The year before" disabled={year <= first} onClick={() => go(year - 1)}>‹</ActionIcon>
        <Text fw={600}>{year}</Text>
        <ActionIcon variant="default" aria-label="The year after" disabled={year >= current} onClick={() => go(year + 1)}>›</ActionIcon>
      </Group>
      {failed && <ReadFailed what="the pull requests" error={failed} more={more} />}
      {found?.repos.length === 0 && (
        <Paper withBorder p="lg" radius="md" data-testid="no-repo-activity">
          <Text fw={600}>No pull requests in {found.year}</Text>
          <Text size="sm" c="dimmed">A repository shows here once Muxxy opens a pull request in it.</Text>
        </Paper>
      )}
      <Stack gap="md">
        {found?.repos.map((repo) => <RepoPullRequests key={repo.repo} repo={repo} today={today} year={found.year} />)}
      </Stack>
    </>
  );
}
