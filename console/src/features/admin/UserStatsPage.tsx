import { useEffect, useState } from "react";
import { Badge, Card, Group, SimpleGrid, Table, Text } from "@mantine/core";
import { call } from "../../client";
import { DataTable, Empty, ErrorAlert, PageHeader } from "../../components/ui";
import { errorText } from "../../components/ReadFailed";

// One user as the sysadmin sees them: who they are and how much they use. Counts only, never their work.
export interface UserStats {
  email: string;
  role: string;
  status: string;
  invited_at: string | null;
  last_sign_in_at: string | null;
  goals: number;
  open_goals: number;
  tasks: number;
  running_tasks: number;
  spent_usd: string;
  key_providers: string[];
  github_login: string | null;
}

// Muxxy's own work on the problems it logged: the sysadmin goals, which count toward no user.
export type SystemStats = Pick<UserStats, "goals" | "open_goals" | "tasks" | "running_tasks" | "spent_usd">;

export interface UserStatsAnswer {
  users: UserStats[];
  // Absent from an older planner.
  system?: SystemStats;
  totals: { users: number; signed_in: number; open_goals: number; running_tasks: number; spent_usd: string };
  // How full the deployment is. sandboxes: the most it runs at once, null when it sets no limit.
  capacity?: { sandboxes_in_use: number; sandboxes: number | null; waiting_for_sandbox: number };
}

export const userStats = () => call<UserStatsAnswer>("/v1/sysadmin/users");

const PROVIDERS: Record<string, string> = { anthropic: "Anthropic", openai: "OpenAI", google: "Google", typesafe: "TypeSafe (Jev)" };
const when = (at: string | null) => (at ? new Date(at).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }) : "Never");

function Figure({ label, value }: { label: string; value: string | number }) {
  return (
    <Card withBorder padding="md">
      <Text size="xs" c="dimmed" tt="uppercase" fw={600}>{label}</Text>
      <Text fz={28} fw={700} lh={1.1} mt={4} style={{ fontVariantNumeric: "tabular-nums" }}>{value}</Text>
    </Card>
  );
}

// The sysadmin console's first page: every user with their sign-in, goals, tasks, spend, keys and GitHub
// connection. It lists no goal and no task: what a user works on is theirs alone.
export function UserStatsPage() {
  const [found, setFound] = useState<UserStatsAnswer | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    userStats().then(setFound, (err) => setError(`${errorText(err)}. Reload the page to try again.`));
  }, []);
  const users = (found?.users ?? []).filter((u) => u.status !== "deprovisioned");
  return (
    <>
      <PageHeader title="User statistics" />
      <ErrorAlert error={error} />
      {found && (
        <SimpleGrid cols={{ base: 2, sm: 4, lg: found.capacity ? 7 : 5 }} spacing="md" mb="lg" data-testid="user-totals">
          <Figure label="Users" value={found.totals.users} />
          <Figure label="Have signed in" value={found.totals.signed_in} />
          <Figure label="Open goals" value={found.totals.open_goals} />
          <Figure label="Running tasks" value={found.totals.running_tasks} />
          <Figure label="Spent" value={`$${found.totals.spent_usd}`} />
          {found.capacity && <Figure label="Sandboxes in use" value={found.capacity.sandboxes === null ? found.capacity.sandboxes_in_use : `${found.capacity.sandboxes_in_use} of ${found.capacity.sandboxes}`} />}
          {found.capacity && <Figure label="Waiting for a sandbox" value={found.capacity.waiting_for_sandbox} />}
        </SimpleGrid>
      )}
      {found && users.length === 0 && !found.system && <Empty>No user yet. Invite one on the Users page.</Empty>}
      {(users.length > 0 || found?.system) && (
        <DataTable head={["User", "Last sign-in", "Goals", "Tasks", "Spent", "Model keys", "GitHub"]} minWidth={860}>
          {users.map((u) => (
            <Table.Tr key={u.email} data-testid={`stats-${u.email}`}>
              <Table.Td>
                <Group gap={6} wrap="nowrap">
                  <Text size="sm">{u.email}</Text>
                  {u.role === "admin" && <Badge size="xs" variant="light" tt="none">Sysadmin</Badge>}
                </Group>
              </Table.Td>
              <Table.Td>{when(u.last_sign_in_at)}</Table.Td>
              <Table.Td style={{ fontVariantNumeric: "tabular-nums" }}>{u.goals}{u.open_goals > 0 ? ` (${u.open_goals} open)` : ""}</Table.Td>
              <Table.Td style={{ fontVariantNumeric: "tabular-nums" }}>{u.tasks}{u.running_tasks > 0 ? ` (${u.running_tasks} running)` : ""}</Table.Td>
              <Table.Td style={{ fontVariantNumeric: "tabular-nums" }}>${u.spent_usd}</Table.Td>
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
              <Table.Td style={{ fontVariantNumeric: "tabular-nums" }}>${found.system.spent_usd}</Table.Td>
              <Table.Td>The deployment's</Table.Td>
              <Table.Td />
            </Table.Tr>
          )}
        </DataTable>
      )}
    </>
  );
}
