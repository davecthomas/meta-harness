import { useEffect, useState } from "react";
import { CostExplorer } from "../performance/PerformancePage";
import { Alert, Anchor, Code, Paper, SimpleGrid, Stack, Table, Tabs, Text, Title } from "@mantine/core";
import { Decisions } from "./Decisions";
import { api, type MhEvent } from "../../api";
import { DataTable, ErrorAlert, Facts, PageHeader, when, usePageTitle } from "../../components/ui";
import { Details } from "../../components/Said";
import { errorText } from "../../components/ReadFailed";

const REPO_URL = "https://github.com/davecthomas/meta-harness";

export function DeploysPage() {
  usePageTitle("Deploys");
  const [deployed, setDeployed] = useState<{ version: string; commit: string | null; revision: string | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.deploys().then(setDeployed, (err) => setError(errorText(err)));
  }, []);
  return (
    <>
      <PageHeader title="Deploys" />
      <ErrorAlert error={error} />
      {deployed && (
        <Facts
          items={[
            ["Version", <Text size="sm">{deployed.version}</Text>],
            ["Commit, on the VM and the edge", deployed.commit ? <Anchor href={`${REPO_URL}/commit/${deployed.commit}`} target="_blank" ff="monospace" size="sm">{deployed.commit.slice(0, 12)}</Anchor> : <Text size="sm" c="dimmed">Not set here</Text>],
            ["Edge revision", <Code>{deployed.revision ?? "local"}</Code>],
            ["Deploy runs", <Anchor href={`${REPO_URL}/actions/workflows/deploy.yml`} target="_blank" size="sm">GitHub Actions</Anchor>],
          ]}
        />
      )}
    </>
  );
}

const AUDITED = ["config_changed", "kill_switch_changed", "user_invited", "user_role_changed", "user_deprovisioned"];

export function AuditPage() {
  usePageTitle("Audit");
  const [view, setView] = useState("changes");
  const [events, setEvents] = useState<MhEvent[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.recentEvents(AUDITED, 200).then((found) => setEvents([...found].reverse()), (err) => setError(errorText(err)));
  }, []);
  return (
    <>
      <PageHeader title="Audit" />
      <Tabs value={view} onChange={(v) => setView(v ?? "changes")} mb="md">
        <Tabs.List>
          <Tabs.Tab value="changes">Changes by people</Tabs.Tab>
          <Tabs.Tab value="decisions">Decisions by AI</Tabs.Tab>
        </Tabs.List>
      </Tabs>
      {view === "decisions" ? <Decisions /> : (
      <>
      <ErrorAlert error={error} />
      {events && events.length > 0 && (
        <DataTable head={["When", "Who", "What"]}>
          {events.map((e) => (
            <Table.Tr key={e.event_id}>
              <Table.Td><Text size="sm" c="dimmed">{when(e.time_utc)}</Text></Table.Td>
              <Table.Td><Text size="sm">{e.actor ?? "Muxxy"}</Text></Table.Td>
              <Table.Td>
                <Text size="sm">{describeAudit(e)}</Text>
                {e.event_type === "kill_switch_changed" && typeof e.payload.reason === "string" && e.payload.reason && <Details label="Reason">{e.payload.reason}</Details>}
              </Table.Td>
            </Table.Tr>
          ))}
        </DataTable>
      )}
      </>
      )}
    </>
  );
}

export function describeAudit(e: MhEvent): string {
  const p = e.payload;
  if (e.event_type === "user_invited") return `Invited ${p.email} as ${p.role === "admin" ? "an admin" : "a regular user"}`;
  if (e.event_type === "user_role_changed") return `Made ${p.email} ${p.to === "admin" ? "an admin" : "a regular user"}`;
  if (e.event_type === "user_deprovisioned") return `Ended ${p.email}'s access`;
  if (e.event_type === "kill_switch_changed") return `${p.engaged ? "Turned the kill switch on" : "Lifted the kill switch"}`;
  const verb = p.origin === "rollback" ? `rolled ${p.kind} back to version ${p.rolled_back_from}, as` : `saved ${p.kind}`;
  return `${verb} version ${p.version}${p.note ? `: ${p.note}` : ""}`;
}

export function CloudPage() {
  usePageTitle("Google Cloud");
  // Where the deployment runs, as the edge reports it (deploy/environment.json, through the release stack).
  const [where, setWhere] = useState<{ project: string; region: string | null; zone: string | null } | null>(null);
  useEffect(() => {
    api.deploys().then(
      (d) => setWhere(d.project ? { project: d.project, region: d.region ?? null, zone: d.zone ?? null } : null),
      () => setWhere(null),
    );
  }, []);
  const p = where?.project;
  const links: [string, string, string][] = [
    ...(p
      ? ([
          ...(where?.zone ? [["The VM", `https://console.cloud.google.com/compute/instancesDetail/zones/${where.zone}/instances/mh-vm?project=${p}`, "mh-vm, every control-plane service and the per-run sandboxes"]] : []),
          ...(where?.region ? [["The edge", `https://console.cloud.google.com/run/detail/${where.region}/mh-edge?project=${p}`, "Cloud Run service mh-edge: the console and /v1 routing"]] : []),
          ["Logs", `https://console.cloud.google.com/logs/query?project=${p}`, "Logs Explorer for the project"],
          ["Secrets", `https://console.cloud.google.com/security/secret-manager?project=${p}`, "Secret Manager: provider keys, the service key, GitHub App keys"],
        ] as [string, string, string][])
      : []),
    ["Deploy runs", `${REPO_URL}/actions/workflows/deploy.yml`, "GitHub Actions: every deploy, its plan and its result"],
  ];
  return (
    <>
      <PageHeader title="Google Cloud" />
      {!p && <Alert color="yellow" mb="md">The edge has not said which Google Cloud project it runs in, so only the deploy runs are linked.</Alert>}
      <SimpleGrid cols={{ base: 1, md: 2 }}>
        {links.map(([title, href, what]) => (
          <Paper key={title} p="md" withBorder>
            <Stack gap={4}>
              <Anchor href={href} target="_blank" fw={600}>{title}</Anchor>
              <Text size="sm" c="dimmed">{what}</Text>
            </Stack>
          </Paper>
        ))}
      </SimpleGrid>
      {/* What the deployment's Google Cloud bill comes to: the deployment's cost, not any user's work, so it is
          here and not on Performance. */}
      <Title order={2} size="h3" mt="xl" mb="md">Cloud costs</Title>
      <CostExplorer fixed="cloud" />
    </>
  );
}
