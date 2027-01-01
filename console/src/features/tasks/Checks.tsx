import { useEffect, useRef, useState } from "react";
import { TIPS } from "../help/tips";
import { Anchor, Badge, Group, Stack, Table, Text } from "@mantine/core";
import { api, type PullCheck, type PullChecks } from "../../api";
import { ReadFailed, retriesOf } from "../../components/ReadFailed";
import { readNow, shown, useData, useDataEach } from "../../data";
import { useNow } from "../../clock";
import { DataTable, Empty } from "../../components/ui";
import { withBaseFailures } from "./path";
import { WaitsOnOutside } from "../../components/Outside";
import { duration } from "../../display";
import { ended, endedAs, jobName, ran, replacedNote, stillGoing } from "./checkState";

// The checks in a line, for a step or a card: "4 of 6 passed, sandbox running 2m 10s, usually about 4m". The
// checks that stopped before they finished are named apart from those that failed, and those that fail on the
// default branch too after it all.
export function checksLine(checks: PullChecks | null, now: number): string {
  if (!checks) return "";
  return withBaseFailures(counted(checks, now), checks.inherited);
}

// The Checks tab's name, with how the checks stand once they are known: how many passed while they run, then
// "failed" or "stopped" when one did. held: an outside system holds the task, so its checks wait with it, however
// they last ended.
export function checksLabel(checks: PullChecks | null, held = false): string {
  if (!checks || !checks.total) return "Checks";
  if (checks.waiting_to_start || held) return "Checks (waiting)";
  if (checks.state === "pending") return `Checks (${checks.passed}/${checks.total})`;
  return checks.state === "failed" || checks.state === "stopped" ? `Checks (${checks.state})` : "Checks";
}

function counted(checks: PullChecks, now: number): string {
  if (!checks.total) return "Waiting for GitHub to start the checks";
  // Every check listed has ended, and GitHub has more to start: a count here would look complete.
  if (checks.waiting_to_start) return `Waiting for GitHub to start the checks. ${checks.passed} passed so far`;
  const parts = [`${checks.passed} of ${checks.total} passed`];
  if (checks.failed.length) parts.push(`failed: ${checks.failed.join(", ")}`);
  if (checks.stopped?.length) parts.push(`stopped: ${checks.stopped.join(", ")}`);
  const going = checks.checks.filter((c) => !ended(c));
  // The one that will finish last: the longest usual time, else the first.
  const slowest = [...going].sort((a, b) => (b.usual_seconds ?? 0) - (a.usual_seconds ?? 0))[0];
  if (slowest) {
    const took = ran(slowest, now);
    parts.push(`${slowest.name} ${took === null ? "waiting to start" : `running ${duration(took)}`}${going.length > 1 ? ` and ${going.length - 1} more` : ""}`);
  }
  // How long this commit's own checks usually take: the slowest of them. Not every check of the default
  // branch runs on a pull request (a deploy does not), so only the ones here count.
  const usual = Math.max(0, ...checks.checks.map((c) => c.usual_seconds ?? 0));
  if (going.length && usual) parts.push(`usually about ${duration(usual * 1000)} in all`);
  return parts.join(", ");
}

// The checks as useChecks reads them: what was last read, why the last read failed with what its error said of
// itself (more), and when the page reads them again after a failure, from the read's own pace (retries).
export interface ChecksRead {
  checks: PullChecks | null;
  error: string | null;
  more?: string;
  retries: string;
}

// The checks on the commit a task waits on, read again every few seconds while any is going. active false:
// nothing is read (the task has no pull request, or nobody is looking). again: read once more when it changes,
// such as when the task records a step.
export function useChecks(taskId: string, active: boolean, again?: unknown, sha?: string | null): ChecksRead {
  // Read often while a check runs, and seldom once all have ended: the read's description holds both paces.
  const [going, setGoing] = useState(true);
  const described = api.pullChecks(taskId, going, sha);
  const { data: checks, error, more } = useData(active ? described : null);
  const runs = !checks || checks.state === "pending" || checks.state === "none";
  useEffect(() => setGoing(runs), [runs]);
  // Read again when `again` changes. The first read is the store's own, when the part shows.
  const was = useRef(again);
  useEffect(() => {
    if (was.current === again) return;
    was.current = again;
    if (active) void readNow(api.pullChecks(taskId, true, sha));
  }, [active, taskId, again, sha]);
  return { checks, error, more, retries: retriesOf(described) };
}

// The checks on each of these commits, in their order, for the steps of a task's path whose checks have ended. Null is
// a commit not read yet, or one whose read failed. Each is read when a part shows it and when the task records a step.
// It is read often only while one of its checks still runs, as its last answer says.
export function useCommitChecks(taskId: string, shas: readonly string[]): (PullChecks | null)[] {
  const described = shas.map((sha) => {
    const last = shown(api.pullChecks(taskId, false, sha, true));
    return api.pullChecks(taskId, !!last && stillGoing(last), sha, true);
  });
  return useDataEach(described).map((read) => read.data);
}

// A check's state, from how it ended. held: an outside system holds the task. A check that did not pass then is
// shown plainly, with no alarm: it runs again once the system is back. onBase: the check fails on the default
// branch too, so it is not the change's to fix, and is shown with no alarm either. A check that stopped before it
// finished is no failure of the change, so it raises no alarm: why it stopped is under its name.
function StateBadge({ check, held, onBase }: { check: PullCheck; held: boolean; onBase: boolean }) {
  if (!ended(check)) return <Badge variant="light" color={check.status === "queued" ? "gray" : "blue"} tt="none">{check.status === "queued" ? "Waiting to start" : "Running"}</Badge>;
  const how = endedAs(check);
  if (how === "passed") return <Badge variant="light" color="teal" tt="none">{check.skipped ? "Skipped" : "Passed"}</Badge>;
  if (onBase) return <Badge variant="light" color="gray" tt="none">Fails on the default branch too</Badge>;
  if (held) return <Badge variant="light" color="gray" tt="none">Did not pass</Badge>;
  return how === "failed" ? <Badge variant="light" color="red" tt="none">Failed</Badge> : <Badge variant="light" color="gray" tt="none">Stopped</Badge>;
}

// The time of the check that will finish last, counted as the task's path counts a step that is still going.
function RunningNow({ checks, now }: { checks: PullChecks; now: number }) {
  const going = checks.checks.filter((check) => !ended(check) && check.status !== "queued");
  const slowest = [...going].sort((a, b) => (b.usual_seconds ?? 0) - (a.usual_seconds ?? 0))[0];
  const took = slowest ? ran(slowest, now) : null;
  if (took === null) return null;
  return (
    <Text size="sm" c="dimmed" data-testid="checks-running">
      <Text span fz={28} fw={700} lh={1.1} ff="monospace" c="blue" mr={4}>{duration(took)}</Text>
      so far
    </Text>
  );
}

// A task's Checks tab: each of the code host's checks on the commit the task waits on, as it runs, from what
// useChecks read. system: the outside system that holds the task, when one does.
export function Checks({ checks, error, more, retries, system = null, onNewest, showRow }: ChecksRead & { system?: string | null; onNewest?: () => void; showRow?: string | null }) {
  const going = !!checks && stillGoing(checks);
  const now = useNow(going);
  // A job on the timeline with no log opens this tab and asks for its row. The row is here, not on the timeline.
  useEffect(() => {
    if (!showRow || !checks) return;
    document.getElementById(`check-${showRow}`)?.scrollIntoView({ block: "center" });
  }, [showRow, checks]);
  if (!checks) return error ? <ReadFailed what="this task's checks" error={error} more={more} retries={retries} /> : <Empty>Reading the checks…</Empty>;
  const older = !!checks.newest && checks.newest !== checks.sha;
  const where = checks.of === "merge" ? "the merge commit" : `pull request #${checks.number}'s ${older ? "earlier" : "newest"} commit`;
  const onBase = new Set(checks.inherited ?? []);
  return (
    <Stack gap="sm">
      {older && (
        <Text size="sm" c="orange" data-testid="checks-not-newest">
          This is not the newest commit. The newest is <Text span ff="monospace">{checks.newest!.slice(0, 7)}</Text>.{" "}
          <Anchor component="button" type="button" size="sm" onClick={onNewest}>Show the newest commit's checks</Anchor>
        </Text>
      )}
      {system && <WaitsOnOutside system={system} />}
      <Text size="sm" data-testid="checks-summary">
        {!system && <Text span fw={600}>{checksLine(checks, now)}</Text>}
        <Text span c="dimmed">{system ? "On" : " · on"} {where}, <Text span ff="monospace">{checks.sha.slice(0, 7)}</Text></Text>
      </Text>
      <Text size="xs" c="dimmed">
        {checks.of === "merge"
          ? "The task closes when all of these checks pass. If a newer merge replaced one of these runs, the newer run's result counts."
          : "The review starts when all of these checks pass. If one fails, the task goes to a fix run. If one stops before it finishes, Muxxy starts it again."}
        {onBase.size > 0 && " A check that fails on the default branch too doesn't hold up the review. Fixing it is separate work."}
      </Text>
      {error && <Text size="xs" c="orange">The last read failed, so this may be out of date: {error}</Text>}
      {going && <RunningNow checks={checks} now={now} />}
      {checks.total > 0 && (
        <DataTable head={["Check", "State", "Time", ["Usual time", TIPS.usualTime], ""]} minWidth={560}>
          {checks.checks.map((check) => {
            const took = ran(check, now);
            return (
              <Table.Tr key={check.name} id={`check-${check.name}`} data-testid={`check-${check.name}`}>
                <Table.Td>
                  <Text size="sm">{jobName(check.name)}</Text>
                  {/* How it stopped, in the server's words. */}
                  {ended(check) && endedAs(check) === "stopped" && check.said && (
                    <Text size="sm" c="dimmed" data-testid="check-stopped">{check.said}</Text>
                  )}
                  {replacedNote(check) && (
                    <Text size="sm" c="dimmed" data-testid="check-replaced">{replacedNote(check)}</Text>
                  )}
                </Table.Td>
                <Table.Td><StateBadge check={check} held={!!system} onBase={onBase.has(check.name)} /></Table.Td>
                <Table.Td><Text size="sm" ff="monospace">{took === null ? "" : `${duration(took)}${ended(check) ? "" : " so far"}`}</Text></Table.Td>
                <Table.Td><Text size="sm" c="dimmed" ff="monospace">{check.usual_seconds === null ? "" : duration(check.usual_seconds * 1000)}</Text></Table.Td>
                <Table.Td>{check.url && <Group justify="flex-end"><Anchor href={check.url} target="_blank" size="sm">Log</Anchor></Group>}</Table.Td>
              </Table.Tr>
            );
          })}
        </DataTable>
      )}
    </Stack>
  );
}
