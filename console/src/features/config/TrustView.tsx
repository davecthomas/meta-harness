import { Stack, Text } from "@mantine/core";
import { InlineField } from "../../components/InlineField";
import { Facts } from "../../components/ui";
import { number, percent } from "../../display";
import { changed, type Staging } from "./ConfigViews";

// Trust: the numbers that decide a Muxxy dev's trust level (config/trust.py). Only a sysadmin is served them. Each one
// needs a value: there is no safe one to assume.

type Setting = { key: string; label: string; what: string; unit?: "percent"; shown: (value: number) => string };

const SETTINGS: Setting[] = [
  { key: "to_start", label: "Changes you review first", what: "A new Muxxy dev has no score until you have decided on this many of their changes.", shown: (value) => number(value) },
  { key: "last", label: "Entries the score counts", what: "The score is the share approved among this many of the dev's latest entries.", shown: (value) => number(value) },
  { key: "trusted_percent", label: "Trusted at", what: "A dev with this share or more is trusted: their changes follow their goal's autonomy.", unit: "percent", shown: percent },
  { key: "spot_check_one_in", label: "Spot check one change in", what: "Of a trusted dev's changes, one in this many still waits for you.", shown: (value) => number(value) },
];

export function TrustView({ staging: s }: { staging: Staging }) {
  return (
    <Stack gap="md" data-testid="trust-settings">
      <Facts
        items={SETTINGS.map(({ key, label, what, unit, shown }) => {
          const value = typeof s.document[key] === "number" ? (s.document[key] as number) : null;
          return [
            label,
            <InlineField
              kind="number"
              label={label}
              value={value}
              min={1}
              max={100}
              decimalScale={0}
              unit={unit}
              display={<Text size="sm">{value === null ? "Not set" : shown(value)}</Text>}
              changed={changed(s, [key])}
              reasons={s.reasons(key)}
              readOnly={s.readOnly}
              onCommit={(v) => s.stage([key], v === null ? undefined : Math.round(v))}
            />,
            what,
          ];
        })}
      />
    </Stack>
  );
}
