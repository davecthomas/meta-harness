import { Badge, Group, Table, Text } from "@mantine/core";
import { api } from "../../api";
import { useData } from "../../data";
import { Refreshing } from "../../components/Refreshing";
import { DataTable, Empty, ErrorAlert, PageHeader, NameCell, usePageTitle } from "../../components/ui";
import { StatGrid, StatTile } from "../../components/StatTile";
import { date, money } from "../../display";
import { TASK_SANDBOX_INFO } from "../config/advanced";

// The answer's types live with its read in api.ts.
export type { SystemStats, UserStats, UserStatsAnswer } from "./api";

const PROVIDERS: Record<string, string> = { anthropic: "Anthropic", openai: "OpenAI", google: "Google", typesafe: "TypeSafe (Jev)" };
const when = (at: string | null) => (at ? date(at) : "Never");

// The sysadmin console's first page: every user with their sign-in, goals, tasks, spend, keys and GitHub
// connection. It lists no goal and no task: what a user works on is theirs alone. Someone who reads no other user
// gets the same totals and their own row.
export function UserStatsPage() {
  usePageTitle("User statistics");
  const { data: found, error, refreshing } = useData(api.userStats());
  const users = (found?.users ?? []).filter((u) => u.status !== "deprovisioned");
  return (
    <>
      <PageHeader title="User statistics" actions={<Refreshing on={refreshing} />} />
      <ErrorAlert error={error} />
      {found && (
        <StatGrid data-testid="user-totals">
          <StatTile label="Users" value={found.totals.users} />
          <StatTile label="Have signed in" value={found.totals.signed_in} />
          <StatTile label="Open goals" value={found.totals.open_goals} />
          <StatTile label="Running tasks" value={found.totals.running_tasks} />
          <StatTile label="Spent" value={money(found.totals.spent_usd)} />
          {found.capacity && <StatTile label="Task sandboxes in use" value={found.capacity.sandboxes === null ? found.capacity.sandboxes_in_use : `${found.capacity.sandboxes_in_use} of ${found.capacity.sandboxes}`} info={TASK_SANDBOX_INFO} />}
          {found.capacity && <StatTile label="Waiting for a task sandbox" value={found.capacity.waiting_for_sandbox} />}
        </StatGrid>
      )}
      {found?.scope === "own" && <Text size="sm" mb="md" data-testid="own-scope">The totals count everyone who uses Muxxy. The table shows only you.</Text>}
      {found && users.length === 0 && !found.system && <Empty>No user yet. Invite one on the Users page.</Empty>}
      {(users.length > 0 || found?.system) && (
        <DataTable head={["User", "Last sign-in", "Goals", "Tasks", "Spent", "Model keys", "GitHub"]} minWidth={860}>
          {users.map((u) => (
            <Table.Tr key={u.email} data-testid={`stats-${u.email}`}>
              <NameCell>
                <Group gap={6} wrap="nowrap">
                  <Text size="sm">{u.email}</Text>
                  {u.role === "admin" && <Badge size="xs" variant="light" tt="none">Sysadmin</Badge>}
                  {u.role === "muxxy_dev" && <Badge size="xs" variant="light" tt="none">Muxxy dev</Badge>}
                </Group>
              </NameCell>
              <Table.Td>{when(u.last_sign_in_at)}</Table.Td>
              <Table.Td style={{ fontVariantNumeric: "tabular-nums" }}>{u.goals}{u.open_goals > 0 ? ` (${u.open_goals} open)` : ""}</Table.Td>
              <Table.Td style={{ fontVariantNumeric: "tabular-nums" }}>{u.tasks}{u.running_tasks > 0 ? ` (${u.running_tasks} running)` : ""}</Table.Td>
              <Table.Td style={{ fontVariantNumeric: "tabular-nums" }}>{money(u.spent_usd)}</Table.Td>
              <Table.Td>{u.key_providers.length ? u.key_providers.map((p) => PROVIDERS[p] ?? p).join(", ") : "None"}</Table.Td>
              <Table.Td>{u.github_login ?? "Not connected"}</Table.Td>
            </Table.Tr>
          ))}
          {found?.system && (
            <Table.Tr data-testid="stats-system">
              <Table.Td><Text size="sm" fw={500}>System</Text></Table.Td>
              <Table.Td />
              <Table.Td style={{ fontVariantNumeric: "tabular-nums" }}>{found.system.goals}{found.system.open_goals > 0 ? ` (${found.system.open_goals} open)` : ""}</Table.Td>
              <Table.Td style={{ fontVariantNumeric: "tabular-nums" }}>{found.system.tasks}{found.system.running_tasks > 0 ? ` (${found.system.running_tasks} running)` : ""}</Table.Td>
              <Table.Td style={{ fontVariantNumeric: "tabular-nums" }}>{money(found.system.spent_usd)}</Table.Td>
              <Table.Td>The deployment's keys</Table.Td>
              <Table.Td />
            </Table.Tr>
          )}
        </DataTable>
      )}
    </>
  );
}
