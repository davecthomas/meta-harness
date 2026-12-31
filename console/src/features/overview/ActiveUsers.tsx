import { Anchor, Table, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { useAccess } from "../../access";
import { api } from "../../api";
import { ReadFailed } from "../../components/ReadFailed";
import { DataTable, Empty, NameCell, SectionTitle } from "../../components/ui";
import { useData } from "../../data";
import { dateTimeWithZone, number } from "../../display";
import type { WorkCounts } from "./api";

function PullCount({ count, unverified }: { count: number | null; unverified?: number }) {
  if (count === null) return <Table.Td>Count unavailable</Table.Td>;
  if (!unverified) return <Table.Td>{number(count)}</Table.Td>;
  return (
    <Table.Td>
      {number(count)} confirmed
      <Text size="xs" c="dimmed">{number(unverified)} unverified</Text>
    </Table.Td>
  );
}

function Counts({ counts }: { counts: WorkCounts }) {
  return (
    <>
      <Table.Td>{number(counts.open_goals)}</Table.Td>
      <PullCount count={counts.open_prs} unverified={counts.unverified_open} />
      <PullCount count={counts.created_prs} unverified={counts.unverified_created} />
    </>
  );
}

export function ActiveUsers() {
  const allowed = useAccess().reads("user_activity");
  const { data, error, more } = useData(allowed ? api.activeAccounts() : null);
  if (!allowed) return null;
  return (
    <section>
      <SectionTitle right={<Anchor size="sm" component={Link} to="/sysadmin/users?tab=activity">View user activity</Anchor>}>
        Active users{data && ` · ${number(data.count)}`}
      </SectionTitle>
      {error && <ReadFailed what="active users" error={error} more={more} stale={!!data} />}
      {!data && !error && <Text size="sm" c="dimmed">Loading…</Text>}
      {data && !data.users.length && !error && <Empty>No accounts had work in the last 24 hours.</Empty>}
      {data && data.users.length > 0 && (
        <DataTable head={["Account", "Open goals now", "Open PRs now", ["PRs created in 24 hours", "Includes pull requests that have since merged or closed."]]}
          minWidth={550} caption="Accounts with work in the last 24 hours, most recent first. Created PRs count only those Muxxy opened.">
          {data.users.map((row) => (
            <Table.Tr key={row.user}>
              <NameCell>{row.user}<Text size="xs" c="dimmed">{dateTimeWithZone(row.last_at)}</Text></NameCell>
              <Counts counts={row} />
            </Table.Tr>
          ))}
          <Table.Tr fw={600}>
            <NameCell>Active users total</NameCell>
            <Counts counts={data.totals} />
          </Table.Tr>
        </DataTable>
      )}
    </section>
  );
}
