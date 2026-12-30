import { OnlyMine, useOnlyMine } from "../../components/OnlyMine";
import { useAccess } from "../../access";
import { ActionIcon, Anchor, Center, Group, Loader, Paper, Stack, Text, Title } from "@mantine/core";
import { useSearchParams } from "react-router-dom";
import { api } from "../../api";
import { useData } from "../../data";
import { useNow } from "../../clock";
import type { RepoActivity } from "./api";
import { ReadFailed } from "../../components/ReadFailed";
import { DayGrid } from "./DayGrid";
import { Merged } from "./Merged";
import { dateTimeWithZone } from "../../display";

// One repo's days of activity as a grid shaded by how much Muxxy did.
function RepoPullRequests({ repo, today, year }: { repo: RepoActivity; today: Date; year: number }) {
  return (
    <Paper p="md" radius="md" withBorder data-testid={`repo-activity-${repo.repo}`}>
      <Group justify="space-between" gap="xs" mb="sm">
        <Title order={3} fz="md" fw={500} ff="monospace" style={{ overflowWrap: "anywhere", minWidth: 0 }}>
          <Anchor href={`https://github.com/${repo.repo}`} target="_blank" rel="noreferrer" inherit>{repo.repo}</Anchor>
        </Title>
        <Text size="xs" c="dimmed">{repo.total} pull request{repo.total === 1 ? "" : "s"} · last contribution {dateTimeWithZone(repo.contributed_at)}</Text>
      </Group>
      <DayGrid days={repo.days ?? []} year={year} today={today} />
    </Paper>
  );
}

// The year the address names (`year`), the current one when it names none or something else.
function yearOf(asked: string | null, current: number): number {
  const year = Number(asked);
  return asked !== null && Number.isInteger(year) ? year : current;
}

// The pull requests Muxxy has merged over all time, then each repo's days of one calendar year.
// A sysadmin reads every user's work, with Only mine to narrow it to their own goals (`mine` in the address).
export function Activity() {
  const everyone = useAccess().reads("others_goal");
  const mine = useOnlyMine() && everyone;
  return (
    <>
      {everyone && <Group justify="flex-end" mb="xs"><OnlyMine /></Group>}
      <Merged mine={mine} everyone={everyone} />
      <Years mine={mine} />
    </>
  );
}

// Each repo's days of one calendar year, the repos in the planner's order: the most recent contribution first.
// The year is in the address, so the browser's back and forward buttons step between years. A failed read keeps
// what the last one found, and so does a new year's read until it lands.
function Years({ mine }: { mine: boolean }) {
  const now = useNow(true, 60_000);
  const today = new Date(now);
  const current = today.getFullYear();
  const [params, setParams] = useSearchParams();
  const year = yearOf(params.get("year"), current);
  const { data: found, error: failed, more } = useData(api.pullRequests(year, mine), { keep: true });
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
          <Text fw={600}>No activity in {found.year}</Text>
          <Text size="sm" c="dimmed">{mine ? "A repository shows here in any year Muxxy works on a pull request in it for one of your goals." : "A repository shows here in any year Muxxy works on a pull request in it."}</Text>
        </Paper>
      )}
      <Stack gap="md">
        {found?.repos.map((repo) => <RepoPullRequests key={repo.repo} repo={repo} today={today} year={found.year} />)}
      </Stack>
    </>
  );
}
