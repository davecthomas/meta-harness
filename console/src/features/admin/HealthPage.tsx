import { useCallback, useEffect, useState } from "react";
import { Button, Group, Stack, Text, Title } from "@mantine/core";
import { Link } from "react-router-dom";
import { api } from "../../api";
import { errorText } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { Empty, ErrorAlert, PageHeader } from "../../components/ui";
import { reloadNeeds } from "../overview/needsYou";
import type { HealthList, HealthProblem } from "./api";
import { HealthCard, KINDS, Named } from "./HealthCard";
import { dismissedLast } from "./healthTime";

// The sysadmin's Health page (docs/specs/system-health.md): each problem the services logged in the last week,
// by kind, defects first and high before normal, as a card each. A log line is a fact about the deployment, so it
// is listed here and never asked of anyone in Needs you. The planner decides each card's order and buttons.

export function HealthPage() {
  const [list, setList] = useState<HealthList | null>(null);
  const [commit, setCommit] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showQuiet, setShowQuiet] = useState(false);

  const load = useCallback(async () => {
    try {
      setList(await api.health());
      setError(null);
    } catch (err) {
      setError(errorText(err));
    }
  }, []);
  // What changed a problem can change what needs the sysadmin, so every page showing that list reads it again.
  const changed = useCallback(async () => {
    await load();
    void reloadNeeds();
  }, [load]);

  useEffect(() => {
    void load();
    api.version().then((v) => setCommit(v.commit), () => setCommit(null));
  }, [load]);

  const groups = list
    ? Object.keys(KINDS).map((kind) => ({ kind, rows: dismissedLast(list.problems.filter((p) => p.kind === kind)) })).filter((g) => g.rows.length)
    : [];
  const card = (problem: HealthProblem) => <HealthCard key={problem.signature} problem={problem} list={list!} commit={commit} onDone={changed} onError={setError} />;

  return (
    <>
      <PageHeader title="Health" />
      <ErrorAlert error={error} />
      {list && !list.suggestions && (
        <Group gap="sm" mb="sm" data-testid="health-suggestions-off">
          <Text size="sm">Suggestions are off, so Muxxy suggests no fixes.</Text>
          <Button size="xs" variant="default" component={Link} to="/config?kind=system_health">Turn them on</Button>
        </Group>
      )}
      {list && list.suggestions && list.filing?.mode === "off" && (
        <Group gap="sm" mb="sm" data-testid="health-filing-off">
          <Text size="sm" component="div">Muxxy files no issues: <Said raw={list.filing.off_because} inline /></Text>
          <Button size="xs" variant="default" component={Link} to="/config?kind=system_health">Fix the settings</Button>
        </Group>
      )}
      {list && list.problems.length === 0 && <Empty>No problems in the last week.</Empty>}
      {groups.map(({ kind, rows }) => (
        <Stack key={kind} gap="xs" mb="lg" data-testid={`health-${kind}`}>
          <Title order={3} size="h4">{`${KINDS[kind].title} ${rows.length}`}</Title>
          {kind === "work"
            ? // A work problem belongs to the task or goal it names, so it is listed under that.
              [...new Set(rows.map((p) => p.under))].map((under) => (
                <Stack key={under || "none"} gap="xs">
                  {under && <Group gap={4}><Text size="sm">Under</Text><Named id={under} /></Group>}
                  {rows.filter((p) => p.under === under).map(card)}
                </Stack>
              ))
            : rows.map(card)}
        </Stack>
      ))}
      {list && list.quiet.length > 0 && (
        // Problems quiet for over a week are kept only for a choice a sysadmin made, which stays undoable here.
        <Stack gap="xs" mb="lg" data-testid="health-quiet">
          <Group>
            <Button size="xs" variant="subtle" onClick={() => setShowQuiet((open) => !open)}>
              {showQuiet ? "Hide" : "Show"} {list.quiet.length} quiet {list.quiet.length === 1 ? "problem" : "problems"} with a choice kept
            </Button>
          </Group>
          {showQuiet && dismissedLast(list.quiet).map(card)}
        </Stack>
      )}
    </>
  );
}
