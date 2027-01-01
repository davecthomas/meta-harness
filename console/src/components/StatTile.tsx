import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { Card, Group, Text, UnstyledButton } from "@mantine/core";
import { IconArrowRight, IconTrendingDown, IconTrendingUp } from "@tabler/icons-react";
import { money } from "../display";
import { LabelTip } from "./ui";

// Where a figure counted over days is heading, as a service worked it out: how fast it moves per day, or per whatever
// the figure is counted in (the slope of a best-fit line). show writes the speed, as money unless it says otherwise.
// good says which way is the good one: "down" for a cost, the default, and "up" for a figure where more is better.
export interface Heading {
  value: number | null | undefined;
  per: string;
  show?: (speed: number) => string;
  good?: "up" | "down";
}

// The arrow and the words for where a figure is heading. The good way is green and the other red. A speed that would
// be written as zero, such as less than half a cent, reads "Flat". No speed draws nothing.
export function Rate({ value, per, show = money, good = "down" }: Heading) {
  if (value === null || value === undefined) return null;
  const flat = show(Math.abs(value)) === show(0);
  const heading = flat ? "flat" : value > 0 ? "rising" : "falling";
  const Icon = flat ? IconArrowRight : value > 0 ? IconTrendingUp : IconTrendingDown;
  const well = good === "up" ? value > 0 : value < 0;
  return (
    <Group gap={4} component="span" wrap="nowrap" data-rate={heading}>
      <Text span c={flat ? "dimmed" : well ? "teal" : "red"} style={{ display: "inline-flex" }} aria-hidden>
        <Icon size={16} stroke={2.25} />
      </Text>
      {flat ? "Flat" : `${value > 0 ? "Rising" : "Falling"} ${show(Math.abs(value))} per ${per}`}
    </Group>
  );
}

// A value drawn with a caption under it, such as a median beside an average.
export interface Captioned {
  value: ReactNode;
  caption: string;
}

// A value as a screen reader hears it in the tile's name: words and numbers as they are, and anything else as loading.
const spoken = (value: ReactNode): string => (typeof value === "string" || typeof value === "number" ? String(value) : "loading");

// One number a page leads with: its label, the value, where it is heading, and a note or a link where there is one.
// Every page's tiles are this one, in a StatGrid, so a value is never cut off: the grid gives each tile room for its
// value and wraps to another row before it squeezes one, and a value too long for its tile breaks onto a second line.
export function StatTile(props: {
  label: string;
  // The value, or values: two or more side by side, each with its caption, such as a median and an average.
  value?: ReactNode;
  values?: Captioned[];
  // Where a value counted over days is heading, on a line of its own under the value. A count of right now has none.
  rate?: Heading;
  // A caption under the value. One that explains why there is no value (explains) is set larger.
  note?: ReactNode;
  explains?: boolean;
  // The value is drawn as one that needs attention.
  alert?: boolean;
  // Where the whole tile goes, or what pressing it does, and the words that say so: link shows them, and action says
  // them to a screen reader alone, for a tile with no link.
  to?: string;
  onClick?: () => void;
  link?: string;
  action?: string;
  // What the value means or how it is worked out, shown by an "i" beside the label. A tile with `to` is a link
  // itself, so it takes no info. Pressing the "i" of a tile with `onClick` shows the info and does not press the tile.
  info?: string;
  "data-testid"?: string;
}) {
  const shown = props.values ? props.values.map((one) => `${spoken(one.value)} ${one.caption}`).join(", ") : spoken(props.value);
  const said = props.action ? `${props.label}: ${props.action}` : `${props.label}: ${shown}. ${props.link ?? ""}`;
  // A tile that is pressed is a card whose label is a button that covers the whole card (mh-card-link in styles.css).
  // Its "i" sits beside that button and above it: a button cannot hold another. A press of the "i", with the pointer
  // or the keyboard, is the "i"'s alone.
  const label =
    props.onClick && !props.to ? (
      <UnstyledButton className="mh-card-link-target" onClick={props.onClick} aria-label={said} style={{ font: "inherit", textTransform: "inherit", color: "inherit" }}>
        {props.label}
      </UnstyledButton>
    ) : (
      props.label
    );
  const number = (value: ReactNode) => (
    <Text fz={28} fw={650} lh={1.1} c={props.alert ? "red" : undefined} style={{ fontVariantNumeric: "tabular-nums", overflowWrap: "anywhere", minWidth: 0 }}>
      {value ?? "–"}
    </Text>
  );
  const body = (
    <>
      <Text size="xs" c="dimmed" tt="uppercase" fw={600} component="div">
        {props.info && !props.to ? <LabelTip label={label} info={props.info} named={`About ${props.label}`} /> : label}
      </Text>
      <Group justify="space-between" align="flex-end" mt={6} wrap="wrap" gap="xs">
        {props.values ? (
          <Group gap="lg" align="flex-end" wrap="wrap">
            {props.values.map((one) => (
              <div key={one.caption} style={{ minWidth: 0 }}>
                {number(one.value)}
                <Text size="xs" c="dimmed">{one.caption}</Text>
              </div>
            ))}
          </Group>
        ) : (
          number(props.value)
        )}
        {props.link && <Text size="sm" c="var(--mantine-color-anchor)">{props.link}</Text>}
      </Group>
      {(props.rate || props.note) && (
        <Text size={props.explains ? "sm" : "xs"} c="dimmed" mt={6}>
          {props.rate && <Rate {...props.rate} />}
          {props.rate && props.note ? <span style={{ display: "block" }}>{props.note}</span> : props.note}
        </Text>
      )}
    </>
  );
  const style = { cursor: "pointer", textDecoration: "none", color: "inherit", textAlign: "left" as const };
  const testid = props["data-testid"];
  if (props.to) return <Card withBorder padding="lg" component={Link} to={props.to} style={style} aria-label={said} data-testid={testid}>{body}</Card>;
  if (props.onClick) return <Card withBorder padding="lg" className="mh-card-link mh-choice" data-testid={testid}>{body}</Card>;
  return <Card withBorder padding="lg" data-testid={testid}>{body}</Card>;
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
