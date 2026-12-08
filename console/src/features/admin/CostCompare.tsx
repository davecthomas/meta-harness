import { Anchor, Table, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { api } from "../../api";
import { useData } from "../../data";
import { DataTable, ErrorAlert, LabelTip, SectionTitle } from "../../components/ui";
import { usd } from "../../money";

// The Costs page's comparison: what the work in the range cost on Muxxy, and what the same work would cost on
// Claude Managed Agents and on Claude Enterprise (GET /v1/costs/compare). The prices are a Configuration kind.

// How a harness's total stands against Muxxy's.
export function against(total: number, muxxy: number): string {
  const gap = Math.round((total - muxxy) * 100) / 100;
  if (gap === 0) return "The same";
  return `${usd(Math.abs(gap))} ${gap > 0 ? "more" : "less"}`;
}

const hours = (n: number) => `${n.toFixed(1)} ${n === 1 ? "hour" : "hours"}`;

export function CostCompare({ from, to }: { from: string; to: string }) {
  const { data: found, error } = useData(`costs-compare:${from}:${to}`, () => api.costsCompare({ from, to }));
  if (!found) return error ? <ErrorAlert error={error} /> : null;
  const { muxxy, managed_agents: agents, enterprise, prices } = found;
  const rows: [string, string, number, string, number][] = [
    [
      "Muxxy",
      "What Muxxy's model calls cost, and the Google Cloud bill.",
      muxxy.ai,
      found.cloud_connected ? `${usd(muxxy.cloud)} for Google Cloud` : "Google Cloud is not connected",
      muxxy.total,
    ],
    [
      "Claude Managed Agents",
      `The same work's tokens at Claude's prices, and ${usd(prices.session_hour_usd)} for each hour a run took.`,
      agents.ai,
      `${usd(agents.sessions)} for ${hours(agents.hours)} of runs`,
      agents.total,
    ],
    [
      "Claude Enterprise",
      `The same work's tokens at Claude's prices, and ${usd(prices.seat_month_usd)} a month for each user who ran work ` +
        `in these days. It counts at least ${prices.min_seats} seats.`,
      enterprise.ai,
      `${usd(enterprise.seat_cost)} for ${enterprise.seats} seats`,
      enterprise.total,
    ],
  ];
  return (
    <>
      <SectionTitle right={<Anchor component={Link} to="/config?kind=compare_prices" size="sm">Change the prices</Anchor>}>
        Compared with hosted harnesses
      </SectionTitle>
      <DataTable head={["", "AI", "Hosting", "Total", "Difference"]} minWidth={720}>
        {rows.map(([name, info, ai, hosting, total], i) => (
          <Table.Tr key={name} data-testid="compare-row">
            <Table.Td><LabelTip label={<Text size="sm" fw={600}>{name}</Text>} info={info} /></Table.Td>
            <Table.Td>{usd(ai)}</Table.Td>
            <Table.Td>{hosting}</Table.Td>
            <Table.Td><Text size="sm" fw={600}>{usd(total)}</Text></Table.Td>
            <Table.Td>{i === 0 ? "" : against(total, muxxy.total)}</Table.Td>
          </Table.Tr>
        ))}
      </DataTable>
      {found.other_models.paid > 0 && (
        <Text size="sm" c="dimmed" mt="xs" mb="lg">
          Runs on other labs&apos; models cost {usd(found.other_models.paid)}. Claude would charge {usd(found.other_models.as_claude)} for the same tokens.
        </Text>
      )}
    </>
  );
}
