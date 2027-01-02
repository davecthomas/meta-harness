import { useState } from "react";
import { Anchor, Code, Paper, SimpleGrid, Stack, Table, Tabs, Text } from "@mantine/core";
import { Decisions } from "./Decisions";
import { ModelProviders } from "./ModelProviders";
import { secretManager } from "./secretManager";
import { api, type MhEvent } from "../../api";
import { DataTable, ErrorAlert, Facts, PageHeader, usePageTitle } from "../../components/ui";
import { Details } from "../../components/Said";
import { Refreshing } from "../../components/Refreshing";
import { useData } from "../../data";
import { dateTimeWithZone } from "../../display";
import { Notice } from "../../components/Notice";

const REPO_URL = "https://github.com/davecthomas/meta-harness";

export function DeploysPage() {
  usePageTitle("Deploys");
  const { data: deployed, error, refreshing } = useData(api.deploys());
  return (
    <>
      <PageHeader title="Deploys" actions={<Refreshing on={refreshing} />} />
      <ErrorAlert error={error} />
      {deployed && (
        <Facts
          items={[
            ["Version", <Text size="sm">{deployed.version}</Text>],
            ["Commit, on the main server and the edge", deployed.commit ? <Anchor href={`${REPO_URL}/commit/${deployed.commit}`} target="_blank" ff="monospace" size="sm">{deployed.commit.slice(0, 12)}</Anchor> : <Text size="sm" c="dimmed">Not set here</Text>],
            ["Edge revision", <Code>{deployed.revision ?? "local"}</Code>],
            ["Deploy runs", <Anchor href={`${REPO_URL}/actions/workflows/deploy.yml`} target="_blank" size="sm">GitHub Actions</Anchor>],
          ]}
        />
      )}
    </>
  );
}

const AUDITED = ["config_changed", "kill_switch_changed", "user_invited", "user_role_changed", "user_deprovisioned", "trust_change_marked_reverted", "trust_mark_removed", "trust_started_over"];

export function AuditPage() {
  usePageTitle("Audit");
  const [view, setView] = useState("changes");
  const { data: found, error, refreshing } = useData(api.recentEvents(AUDITED, 200));
  // Newest first.
  const events = found && [...found].reverse();
  return (
    <>
      <PageHeader title="Audit" actions={view === "changes" && <Refreshing on={refreshing} />} />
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
              <Table.Td><Text size="sm" c="dimmed">{dateTimeWithZone(e.time_utc)}</Text></Table.Td>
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

// How the audit names a role, as the Users page sets it: a Muxxy dev is a user who steers Muxxy's own code.
const AS_ROLE: Record<string, string> = { admin: "an admin", muxxy_dev: "a Muxxy dev" };

export function describeAudit(e: MhEvent): string {
  const p = e.payload;
  if (e.event_type === "user_invited") return `Invited ${p.email} as ${AS_ROLE[String(p.role)] ?? "a regular user"}`;
  if (e.event_type === "user_role_changed") return `Made ${p.email} ${AS_ROLE[String(p.to)] ?? "a regular user"}`;
  if (e.event_type === "user_deprovisioned") return `Ended ${p.email}'s access`;
  if (e.event_type === "trust_change_marked_reverted") return `Marked a merged change of ${p.email}'s as reverted: ${p.change}`;
  if (e.event_type === "trust_mark_removed") return `Removed the reverted mark from a change of ${p.email}'s: ${p.change}`;
  if (e.event_type === "trust_started_over") return `Started ${p.email}'s trust record over`;
  if (e.event_type === "kill_switch_changed") return `${p.engaged ? "Turned the kill switch on" : "Turned the kill switch off"}`;
  const verb = p.origin === "rollback" ? `Rolled ${p.kind} back to version ${p.rolled_back_from}, saved as` : `Saved ${p.kind}`;
  return `${verb} version ${p.version}${p.note ? `: ${p.note}` : ""}`;
}

export function CloudPage() {
  usePageTitle("Google Cloud");
  // Where the deployment runs, as the edge reports it (deploy/environment.json, through the release stack).
  const { data: where, error } = useData(api.cloud());
  const p = where?.project;
  const links: [string, string, string][] = [
    ...(p
      ? ([
          ...(where?.zone ? [["The main server", `https://console.cloud.google.com/compute/instancesDetail/zones/${where.zone}/instances/mh-vm?project=${p}`, "mh-vm: all of Muxxy's services, and task sandboxes"]] : []),
          ...(where?.zone ? (where.servers ?? []).map((s) => [s.said, `https://console.cloud.google.com/compute/instancesDetail/zones/${where.zone}/instances/${s.name}?project=${p}`, `${s.name}: task sandboxes only`]) : []),
          ...(where?.region ? [["The edge", `https://console.cloud.google.com/run/detail/${where.region}/mh-edge?project=${p}`, "Cloud Run service mh-edge: the console and /v1 routing"]] : []),
          ["Logs", `https://console.cloud.google.com/logs/query?project=${p}`, "Logs Explorer for the project"],
          ["Secrets", secretManager(p), "Secret Manager: provider keys, the service key, GitHub App keys"],
        ] as [string, string, string][])
      : []),
    ["Deploy runs", `${REPO_URL}/actions/workflows/deploy.yml`, "GitHub Actions: every deploy, its plan and its result"],
  ];
  return (
    <>
      <PageHeader title="Google Cloud" />
      <ErrorAlert error={error} />
      {where && !p && <Notice tone="warning" mb="md" action={{ none: "elsewhere" }}>The edge did not report which Google Cloud project it runs in, so this page links only to the deploy runs.</Notice>}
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
      <ModelProviders project={p} />
    </>
  );
}
