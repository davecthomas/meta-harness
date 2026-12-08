import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { Card, Group, Text } from "@mantine/core";
import { LabelTip } from "./ui";

// One number a page leads with: its label, the value, and a note or a link where there is one. Every page's
// tiles are this one, in a StatGrid, so a value is never cut off: the grid gives each tile room for its value
// and wraps to another row before it squeezes one, and a value too long for its tile breaks onto a second line.
export function StatTile(props: {
  label: string;
  value: ReactNode;
  // A caption under the value. One that explains why there is no value (explains) is set larger.
  note?: ReactNode;
  explains?: boolean;
  // The value is drawn as one that needs attention.
  alert?: boolean;
  // Where the whole tile goes, or what pressing it does, and the words that say so.
  to?: string;
  onClick?: () => void;
  link?: string;
  // What the value means or how it is worked out, shown by an "i" beside the label. A tile with `to` or `onClick`
  // is a button itself, so it takes no info.
  info?: string;
}) {
  const body = (
    <>
      <Text size="xs" c="dimmed" tt="uppercase" fw={600} component="div">
        {props.info && !props.to && !props.onClick ? <LabelTip label={props.label} info={props.info} named={`About ${props.label}`} /> : props.label}
      </Text>
      <Group justify="space-between" align="flex-end" mt={6} wrap="wrap" gap="xs">
        <Text fz={28} fw={650} lh={1.1} c={props.alert ? "red" : undefined} style={{ fontVariantNumeric: "tabular-nums", overflowWrap: "anywhere", minWidth: 0 }}>
          {props.value ?? "–"}
        </Text>
        {props.link && <Text size="sm" c="var(--mantine-color-anchor)">{props.link}</Text>}
      </Group>
      {props.note && <Text size={props.explains ? "sm" : "xs"} c="dimmed" mt={6}>{props.note}</Text>}
    </>
  );
  const said = `${props.label}: ${typeof props.value === "string" || typeof props.value === "number" ? props.value : "loading"}. ${props.link ?? ""}`;
  const style = { cursor: "pointer", textDecoration: "none", color: "inherit", textAlign: "left" as const };
  if (props.to) return <Card withBorder padding="lg" component={Link} to={props.to} style={style} aria-label={said}>{body}</Card>;
  if (props.onClick) return <Card withBorder padding="lg" component="button" type="button" onClick={props.onClick} style={style} aria-label={said}>{body}</Card>;
  return <Card withBorder padding="lg">{body}</Card>;
}

// The row of tiles: as many across as fit at `least` wide each, so seven tiles on a narrow page become two rows
// in place of seven tiles too narrow for their values.
export function StatGrid({ children, least = "11rem", ...rest }: { children: ReactNode; least?: string; "data-testid"?: string }) {
  return (
    <div {...rest} style={{ display: "grid", gridTemplateColumns: `repeat(auto-fit, minmax(${least}, 1fr))`, gap: "var(--mantine-spacing-md)", marginBottom: "var(--mantine-spacing-lg)" }}>
      {children}
    </div>
  );
}
