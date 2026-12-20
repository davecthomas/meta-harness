import { useEffect, useRef, type ReactNode, type RefObject } from "react";
import { Button, Group, Stack, Text } from "@mantine/core";
import { InlineField } from "../../components/InlineField";
import { Facts, SectionTitle } from "../../components/ui";
import { usd, usdWhole } from "../../money";
import { ADVANCED_SECTIONS, ISSUE_SIZES, advancedRowId, type AdvancedSetting, type AdvancedType } from "./advanced";
import type { AdvancedServed } from "./api";
import { changed, type Staging } from "./ConfigViews";

// The Advanced settings: one row for each setting a sysadmin tunes, in sections (advanced.ts). Each value edits in
// place and stages, as on every tab. A field shows the document's value, or "<value>, the default" from what the
// service serves, or "The default" when it serves none. Emptying a field removes the value, so the default applies
// again. field: the setting a link opened (`/config?kind=advanced&field=<key>`), scrolled to and opened.
export function AdvancedView({ staging: s, served, field }: { staging: Staging; served?: Record<string, AdvancedServed> | null; field?: string | null }) {
  const opened = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    opened.current?.scrollIntoView?.({ block: "center" });
  }, []);
  return (
    <Stack gap={0}>
      {ADVANCED_SECTIONS.map((section) => (
        <div key={section.key}>
          <SectionTitle>{section.title}</SectionTitle>
          <Facts items={section.settings.map((setting) => row(s, setting, served?.[setting.key], field === setting.key ? opened : null))} />
        </div>
      ))}
    </Stack>
  );
}

const NUMBERS: AdvancedType[] = ["amount", "whole_dollars", "whole_number", "days", "percent", "seconds"];

const isSet = (value: unknown) => value !== undefined && value !== null && value !== "";

// A number of a type as a field shows it.
function formatted(type: AdvancedType, value: unknown): string {
  if (type === "amount") return usd(value as string | number);
  if (type === "whole_dollars") return usdWhole(value as string | number);
  if (type === "percent") return `${value}%`;
  if (type === "seconds") return `${value} seconds`;
  if (type === "days") return `${value} days`;
  return String(value);
}

// An end of a range as a refusal or a tip says it: an amount in whole dollars when it has no cents.
function limitText(type: AdvancedType, value: string): string {
  return type === "amount" && Number.isInteger(Number(value)) ? usdWhole(value) : formatted(type, value);
}

// The range the service serves, in words, for the info tip; "" when it serves none.
function rangeText(type: AdvancedType, known?: AdvancedServed): string {
  if (!known) return "";
  const parts: string[] = [];
  if (known.least !== undefined) parts.push(`${known.above ? "Above" : "From"} ${limitText(type, known.least)}`);
  if (known.most !== undefined) parts.push(`${parts.length ? (known.above ? "up to" : "to") : "Up to"} ${limitText(type, known.most)}`);
  return parts.length ? ` ${parts.join(", ")}.` : "";
}

// Why a number is outside the served range, said under the field; null when it is inside it, or none is served.
function outside(type: AdvancedType, value: number, known?: AdvancedServed): string | null {
  if (known?.least !== undefined) {
    const least = Number(known.least);
    if (known.above && value <= least) return `Set ${type === "amount" ? "an amount" : "a number"} above ${limitText(type, known.least)}`;
    if (!known.above && value < least) return `At least ${limitText(type, known.least)}`;
  }
  if (known?.most !== undefined && value > Number(known.most)) return `At most ${limitText(type, known.most)}`;
  return null;
}

// A number as the document stores it: an amount as text to the cent, as the service's examples write it.
function stored(type: AdvancedType, value: number): string | number {
  if (type === "amount") return value.toFixed(2);
  return ["whole_dollars", "whole_number", "seconds"].includes(type) ? Math.round(value) : value;
}

function row(s: Staging, setting: AdvancedSetting, known: AdvancedServed | undefined, opened: RefObject<HTMLDivElement | null> | null): [string, ReactNode, string] {
  const type = setting.type === "sizes" ? (setting.each ?? "amount") : setting.type;
  const field =
    setting.type === "sizes" ? sizesField(s, setting, type, known, opened !== null)
    : NUMBERS.includes(setting.type) ? numberField(s, setting, type, known, opened !== null)
    : setting.type === "switch" ? switchField(s, setting, known)
    : setting.type === "text" ? textField(s, setting, known, opened !== null)
    : shownOnly(s, setting, known);
  return [
    setting.label,
    <div id={advancedRowId(setting.key)} ref={opened ?? undefined}>{field}</div>,
    `${setting.tip}${rangeText(type, known)}`,
  ];
}

// One number: the document's value, else the served default.
function numberField(s: Staging, setting: AdvancedSetting, type: AdvancedType, known: AdvancedServed | undefined, open: boolean): ReactNode {
  const set = s.document[setting.key];
  const value = isSet(set) ? Number(set) : null;
  const per = setting.per ? ` ${setting.per}` : "";
  const shown = value !== null ? `${formatted(type, value)}${per}` : isSet(known?.default) ? `${formatted(type, known?.default)}${per}, the default` : "The default";
  return (
    <InlineField
      kind="number"
      label={setting.label}
      value={value}
      decimalScale={type === "amount" ? 2 : ["days", "percent"].includes(type) ? 2 : 0}
      prefix={type === "amount" || type === "whole_dollars" ? "$" : undefined}
      allowEmpty
      opened={open}
      display={<Text size="sm" fw={600}>{shown}</Text>}
      changed={changed(s, [setting.key])}
      reasons={s.reasons(setting.key)}
      readOnly={s.readOnly}
      onCommit={(v) => {
        const why = v === null ? null : outside(type, v, known);
        if (why) return why;
        s.stage([setting.key], v === null ? undefined : stored(type, v));
      }}
    />
  );
}

// One field for each size. Emptying one removes only that size, which then takes the served default: the
// setting falls_to names when the staged document sets it, else what the service serves for the size.
function sizesField(s: Staging, setting: AdvancedSetting, type: AdvancedType, known: AdvancedServed | undefined, open: boolean): ReactNode {
  const given = s.document[setting.key];
  const sizes = known?.sizes ?? ISSUE_SIZES;
  const each: Record<string, unknown> = given && typeof given === "object" && !Array.isArray(given) ? given : {};
  const per = setting.per ? ` ${setting.per}` : "";
  const falls = known?.falls_to;
  const defaults = (known?.default && typeof known.default === "object" ? known.default : {}) as Record<string, unknown>;
  return (
    <Stack gap={4}>
      {sizes.map((size, i) => {
        const set = each[size];
        const value = isSet(set) ? Number(set) : null;
        // A task runs at the limit falls_to names held to the setting's highest amount, so the default shows held.
        const taken = falls && isSet(s.document[falls]) ? s.document[falls] : defaults[size];
        const fallen = isSet(taken) && isSet(known?.most) && Number(taken) > Number(known?.most) ? known?.most : taken;
        const name = size.charAt(0).toUpperCase() + size.slice(1);
        const shown = value !== null ? `${name}: ${formatted(type, value)}${per}` : isSet(fallen) ? `${name}: ${formatted(type, fallen)}${per}, the default` : `${name}: the default`;
        return (
          <InlineField
            key={size}
            kind="number"
            label={`${setting.label}, ${size}`}
            value={value}
            decimalScale={type === "amount" ? 2 : 0}
            prefix={type === "amount" ? "$" : undefined}
            allowEmpty
            opened={open && i === 0}
            display={<Text size="sm" fw={600}>{shown}</Text>}
            changed={changed(s, [setting.key, size])}
            reasons={s.reasons(`${setting.key}.${size}`)}
            readOnly={s.readOnly}
            onCommit={(v) => {
              const why = v === null ? null : outside(type, v, known);
              if (why) return why;
              const next = { ...each };
              if (v === null) delete next[size];
              else next[size] = stored(type, v);
              s.stage([setting.key], Object.keys(next).length ? next : undefined);
            }}
          />
        );
      })}
      {s.reasons(setting.key).map((r) => <Text key={r} size="xs" c="red">{r}</Text>)}
    </Stack>
  );
}

// On or off. One that differs from its default has Use the default, which removes the value.
function switchField(s: Staging, setting: AdvancedSetting, known: AdvancedServed | undefined): ReactNode {
  const set = s.document[setting.key];
  const on = Boolean(set ?? known?.default ?? false);
  const differs = set !== undefined && (known?.default === undefined || set !== known.default);
  return (
    <Group gap="sm">
      <InlineField
        kind="switch"
        label={setting.label}
        nameByLabel
        value={on}
        switchLabel={set === undefined && known?.default !== undefined ? `${on ? "On" : "Off"}, the default` : on ? "On" : "Off"}
        changed={changed(s, [setting.key])}
        reasons={s.reasons(setting.key)}
        readOnly={s.readOnly}
        onCommit={(v) => s.stage([setting.key], v)}
      />
      {differs && !s.readOnly && (
        <Button size="compact-sm" variant="default" onClick={() => s.stage([setting.key], undefined)}>Use the default</Button>
      )}
    </Group>
  );
}

// Text on one line. Emptied, the value goes, and the default applies.
function textField(s: Staging, setting: AdvancedSetting, known: AdvancedServed | undefined, open: boolean): ReactNode {
  const set = s.document[setting.key];
  const shown = isSet(set) ? String(set) : isSet(known?.default) ? `${String(known?.default)}, the default` : "The default";
  return (
    <InlineField
      kind="text"
      label={setting.label}
      value={isSet(set) ? String(set) : null}
      opened={open}
      display={<Text size="sm">{shown}</Text>}
      changed={changed(s, [setting.key])}
      reasons={s.reasons(setting.key)}
      readOnly={s.readOnly}
      onCommit={(v) => s.stage([setting.key], v === "" ? undefined : v)}
    />
  );
}

// A label or a reader list, shown as it is. A label is picked from the labels Muxxy lists, and a reader list has a
// row for each reader: the setting that first takes one of these types brings its editor and the call it needs.
function shownOnly(s: Staging, setting: AdvancedSetting, known: AdvancedServed | undefined): ReactNode {
  const set = s.document[setting.key];
  const value = set !== undefined ? set : known?.default;
  return (
    <Stack gap={2}>
      <Text size="sm">{value === undefined ? "The default" : typeof value === "string" ? value : JSON.stringify(value)}</Text>
      {s.reasons(setting.key).map((r) => <Text key={r} size="xs" c="red">{r}</Text>)}
    </Stack>
  );
}
