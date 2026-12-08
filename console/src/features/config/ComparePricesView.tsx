import { Text } from "@mantine/core";
import { InlineField } from "../../components/InlineField";
import { Facts } from "../../components/ui";
import { seats } from "../admin/CostCompare";
import { changed, type Staging } from "./ConfigViews";

// Comparison prices: what Claude's hosted harnesses charge, for the Costs page's comparison
// (config/compare_prices.json, costs/compare.py). The shipped values are the published prices.

// An amount as the document keeps it: dollars as text.
const dollars = (v: number | null) => (v === null ? undefined : String(v));

export function ComparePricesView({ staging: s }: { staging: Staging }) {
  const doc = s.document as { managed_agents?: Record<string, any>; enterprise?: Record<string, any> };
  const agents = doc.managed_agents ?? {};
  const enterprise = doc.enterprise ?? {};
  const amount = (value: unknown) => (value === undefined || value === "" ? null : Number(value));
  return (
    <Facts
      items={[
        [
          "Managed Agents hour",
          <InlineField
            kind="number"
            label="Managed Agents hour"
            value={amount(agents.session_hour_usd)}
            min={0}
            decimalScale={4}
            prefix="$"
            display={<Text size="sm">{agents.session_hour_usd ? `$${agents.session_hour_usd} an hour` : "Not set"}</Text>}
            changed={changed(s, ["managed_agents", "session_hour_usd"])}
            reasons={s.reasons("managed_agents.session_hour_usd")}
            readOnly={s.readOnly}
            onCommit={(v) => s.stage(["managed_agents"], { ...agents, session_hour_usd: dollars(v) })}
          />,
          "What Claude Managed Agents charges for each hour a session runs, on top of what its tokens cost.",
        ],
        [
          "Enterprise seat",
          <InlineField
            kind="number"
            label="Enterprise seat"
            value={amount(enterprise.seat_month_usd)}
            min={0}
            decimalScale={2}
            prefix="$"
            display={<Text size="sm">{enterprise.seat_month_usd ? `$${enterprise.seat_month_usd} a month` : "Not set"}</Text>}
            changed={changed(s, ["enterprise", "seat_month_usd"])}
            reasons={s.reasons("enterprise.seat_month_usd")}
            readOnly={s.readOnly}
            onCommit={(v) => s.stage(["enterprise"], { ...enterprise, seat_month_usd: v === null ? undefined : v.toFixed(2) })}
          />,
          "What Claude Enterprise charges for one seat each month, on top of what its tokens cost.",
        ],
        [
          "Fewest seats",
          <InlineField
            kind="number"
            label="Fewest seats"
            value={amount(enterprise.min_seats)}
            min={1}
            decimalScale={0}
            display={<Text size="sm">{enterprise.min_seats ? seats(enterprise.min_seats) : "Not set"}</Text>}
            changed={changed(s, ["enterprise", "min_seats"])}
            reasons={s.reasons("enterprise.min_seats")}
            readOnly={s.readOnly}
            onCommit={(v) => s.stage(["enterprise"], { ...enterprise, min_seats: v === null ? undefined : Math.round(v) })}
          />,
          "The fewest seats Claude Enterprise sells. The Costs page counts at least this many.",
        ],
      ]}
    />
  );
}
