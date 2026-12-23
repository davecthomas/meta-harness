import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { Autocomplete, Badge, Button, Group, Loader, Stack, Text, TextInput, Textarea } from "@mantine/core";
import { IconPlus } from "@tabler/icons-react";
import { InlineField, type DraftProps } from "../../components/InlineField";
import { PickedName } from "../../components/PickedName";
import { Facts, SectionTitle } from "../../components/ui";
import { decimal, money, moneyWhole, number, percent, type Amount } from "../../display";
import { LabelOption, useLabelSuggestions } from "../goals/LabelField";
import { api } from "../../api";
import { Details } from "../../components/Said";
import { useData } from "../../data";
import type { IssueSource } from "../trackers/api";
import { ADVANCED_SECTIONS, ISSUE_SIZES, advancedRowId, emptiedHint, type AdvancedSetting, type AdvancedType } from "./advanced";
import type { AdvancedServed } from "./api";
import { changed, type Staging } from "./ConfigViews";
import { limitWords } from "./limitWords";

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
// The number types the document stores as whole numbers.
const WHOLE: AdvancedType[] = ["whole_dollars", "whole_number", "percent", "seconds"];

const isSet = (value: unknown) => value !== undefined && value !== null && value !== "";

// A count with its unit, in the singular for 1: "1 day", "300 seconds".
const counted = (value: unknown, unit: string) => `${number(value as Amount)} ${Number(value) === 1 ? unit : `${unit}s`}`;

// A number of a type as a field shows it, written with display.ts.
function formatted(type: AdvancedType, value: unknown): string {
  const amount = value as Amount;
  if (type === "amount") return money(amount);
  if (type === "whole_dollars") return moneyWhole(amount);
  if (type === "percent") return percent(amount);
  if (type === "seconds") return counted(value, "second");
  if (type === "days") return counted(value, "day");
  return number(amount);
}

// What follows a number: the setting's rate, such as "per task", or its unit, such as "GB", in the singular for 1.
function after(setting: AdvancedSetting, value: unknown): string {
  const per = setting.per;
  if (!per) return "";
  const one = Number(value) === 1 && !per.startsWith("per ") && per.endsWith("s");
  return ` ${one ? per.slice(0, -1) : per}`;
}

// An end of a range as an error or a tip says it: an amount in whole dollars when it has no cents, and a number
// with its unit, but not its rate.
function limitText(type: AdvancedType, setting: AdvancedSetting, value: string): string {
  const shown = type === "amount" && Number.isInteger(Number(value)) ? moneyWhole(value) : formatted(type, value);
  return setting.per?.startsWith("per ") ? shown : `${shown}${after(setting, value)}`;
}

// The range the service serves, in words, for the info tip; "" when it serves none.
function rangeText(type: AdvancedType, setting: AdvancedSetting, known?: AdvancedServed): string {
  if (!known) return "";
  const least = known.least !== undefined ? limitText(type, setting, known.least) : null;
  const most = known.most !== undefined ? limitText(type, setting, known.most) : null;
  let words =
    least !== null && most !== null ? (known.above ? `Above ${least}, up to ${most}` : `From ${least} to ${most}`)
    : least !== null ? (known.above ? `Above ${least}` : `${least} or more`)
    : most !== null ? `Up to ${most}`
    : "";
  if (known.or_zero) {
    const zero = setting.zero ? `0, which ${setting.zero}` : "0";
    words = words ? `${zero}, or ${words.charAt(0).toLowerCase()}${words.slice(1)}` : zero;
  }
  return words ? ` ${words}.` : "";
}

// Why a number is outside the served range, said under the field; null when it is inside it, or none is served.
function outside(type: AdvancedType, setting: AdvancedSetting, value: number, known?: AdvancedServed): string | null {
  if (known?.or_zero && value === 0) return null;
  if (known?.least !== undefined) {
    const least = Number(known.least);
    const end = limitText(type, setting, known.least);
    if (known.above && value <= least) return `Set ${type === "amount" ? "an amount" : "a number"} above ${end}`;
    if (!known.above && value < least) return known.or_zero ? `0, or at least ${end}` : `At least ${end}`;
  }
  if (known?.most !== undefined && value > Number(known.most)) return `At most ${limitText(type, setting, known.most)}`;
  return null;
}

// A number as the document stores it: an amount as text to the cent, as the service's examples write it.
function stored(type: AdvancedType, value: number): string | number {
  if (type === "amount") return decimal(value, 2);
  return WHOLE.includes(type) ? Math.round(value) : value;
}

function row(s: Staging, setting: AdvancedSetting, known: AdvancedServed | undefined, opened: RefObject<HTMLDivElement | null> | null): [string, ReactNode, string] {
  const type = setting.type === "sizes" ? (setting.each ?? "amount") : setting.type;
  const open = opened !== null;
  // A whole number the service serves as a switch takes no range in its tip: it is on or off.
  const switched = NUMBERS.includes(setting.type) && known?.switch_on !== undefined;
  const field =
    setting.type === "sizes" ? sizesField(s, setting, type, known, open)
    : switched ? switchedNumberField(s, setting, known)
    : NUMBERS.includes(setting.type) ? numberField(s, setting, type, known, open)
    : setting.type === "switch" ? switchField(s, setting, known)
    : setting.type === "text" ? textField(s, setting, known, open)
    : setting.type === "label" ? labelField(s, setting, known, open)
    : setting.type === "choice" ? choiceField(s, setting, known, open)
    : <ReadersField s={s} setting={setting} known={known} />;
  return [
    setting.label,
    <div id={advancedRowId(setting.key)} ref={opened ?? undefined}>{field}</div>,
    `${setting.tip}${switched ? "" : rangeText(type, setting, known)}`,
  ];
}

// One number: the document's value, else the served default.
function numberField(s: Staging, setting: AdvancedSetting, type: AdvancedType, known: AdvancedServed | undefined, open: boolean): ReactNode {
  const set = s.document[setting.key];
  const value = isSet(set) ? Number(set) : null;
  const shown =
    value !== null ? `${formatted(type, value)}${after(setting, value)}`
    : isSet(known?.default) ? `${formatted(type, known?.default)}${after(setting, known?.default)}, the default`
    : "The default";
  return (
    <InlineField
      kind="number"
      label={setting.label}
      value={value}
      decimalScale={type === "amount" || type === "days" ? 2 : 0}
      unit={type === "amount" || type === "whole_dollars" ? "dollars" : undefined}
      allowEmpty
      opened={open}
      display={<Text size="sm" fw={600}>{shown}</Text>}
      changed={changed(s, [setting.key])}
      reasons={s.reasons(setting.key)}
      readOnly={s.readOnly}
      onCommit={(v) => {
        const why = v === null ? null : outside(type, setting, v, known);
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
        const shown =
          value !== null ? `${name}: ${formatted(type, value)}${after(setting, value)}`
          : isSet(fallen) ? `${name}: ${formatted(type, fallen)}${after(setting, fallen)}, the default`
          : `${name}: the default`;
        return (
          <InlineField
            key={size}
            kind="number"
            label={`${setting.label}, ${size}`}
            value={value}
            decimalScale={type === "amount" ? 2 : 0}
            unit={type === "amount" ? "dollars" : undefined}
            allowEmpty
            opened={open && i === 0}
            display={<Text size="sm" fw={600}>{shown}</Text>}
            changed={changed(s, [setting.key, size])}
            reasons={s.reasons(`${setting.key}.${size}`)}
            readOnly={s.readOnly}
            onCommit={(v) => {
              const why = v === null ? null : outside(type, setting, v, known);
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

// Staged as undefined, which removes the value so the default applies: the button beside a switch that differs from
// its default.
function UseTheDefault({ s, setting }: { s: Staging; setting: AdvancedSetting }) {
  return <Button size="compact-sm" variant="default" onClick={() => s.stage([setting.key], undefined)}>Use the default</Button>;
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
      {differs && !s.readOnly && <UseTheDefault s={s} setting={setting} />}
    </Group>
  );
}

// A whole number shown as a switch, as the service serves it with switch_on: on above 0. Turned on, it stores
// switch_on, and turned off, 0. One that differs from its default has Use the default, which removes the value.
function switchedNumberField(s: Staging, setting: AdvancedSetting, known: AdvancedServed | undefined): ReactNode {
  const set = s.document[setting.key];
  const onOf = (value: unknown) => Number(value) > 0;
  const hasDefault = isSet(known?.default);
  const on = isSet(set) ? onOf(set) : hasDefault && onOf(known?.default);
  const differs = isSet(set) && (!hasDefault || onOf(set) !== onOf(known?.default));
  return (
    <Group gap="sm">
      <InlineField
        kind="switch"
        label={setting.label}
        nameByLabel
        value={on}
        switchLabel={!isSet(set) && hasDefault ? `${on ? "On" : "Off"}, the default` : on ? "On" : "Off"}
        changed={changed(s, [setting.key])}
        reasons={s.reasons(setting.key)}
        readOnly={s.readOnly}
        onCommit={(v) => s.stage([setting.key], v ? known?.switch_on : 0)}
      />
      {differs && !s.readOnly && <UseTheDefault s={s} setting={setting} />}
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

// What a choice field says when the service sent no list: its value is still taken as typed.
export const CHOICES_UNLISTED = "Muxxy did not send the list, so type the value exactly.";

// A value picked from the list the service serves (choices), as every field whose values a service lists is: a name
// off the list is refused, and a saved one the list no longer holds is marked. Emptied, the value goes, and the
// default applies.
function choiceField(s: Staging, setting: AdvancedSetting, known: AdvancedServed | undefined, open: boolean): ReactNode {
  const set = s.document[setting.key];
  return (
    <PickedName
      label={setting.label}
      what={setting.what ?? "value"}
      where={setting.where ?? "Muxxy"}
      value={typeof set === "string" ? set : ""}
      empty={setting.empty ?? (typeof known?.default === "string" ? `${known.default}, the default` : "The default")}
      {...(known?.servers && limitWords(set, known.servers, setting.empty ?? "", known.automatic))}
      emptied={emptiedHint(setting)}
      known={known?.choices ?? null}
      unreadable={known && !known.choices ? CHOICES_UNLISTED : null}
      strict
      testId={`${advancedRowId(setting.key)}-unlisted`}
      changed={changed(s, [setting.key])}
      reasons={s.reasons(setting.key)}
      readOnly={s.readOnly}
      opened={open}
      onCommit={(v) => s.stage([setting.key], v === "" ? undefined : v)}
    />
  );
}

// The choice that stores "" for a label: no label at all. A label holds no space, so no label can be named this.
export const NO_LABEL = "None (no label)";

// A label, picked from the labels on the open issues Muxxy lists, or typed, since a label may be on no issue yet.
// None stores "", and shows as None. Emptied, the value goes, and the default applies.
function labelField(s: Staging, setting: AdvancedSetting, known: AdvancedServed | undefined, open: boolean): ReactNode {
  const set = s.document[setting.key];
  const named = (label: string) => (label === "" ? "None" : label);
  const shown = typeof set === "string" ? named(set) : typeof known?.default === "string" ? `${named(known.default)}, the default` : "The default";
  return (
    <InlineField
      kind="custom"
      label={setting.label}
      // The draft the field opens with: None as its choice, a label as it is, and nothing for the default.
      value={set === "" ? NO_LABEL : typeof set === "string" ? set : ""}
      opened={open}
      display={<Text size="sm">{shown}</Text>}
      changed={changed(s, [setting.key])}
      reasons={s.reasons(setting.key)}
      readOnly={s.readOnly}
      input={(draft) => <LabelInput label={setting.label} {...draft} />}
      onCommit={(v: string) => {
        const typed = String(v ?? "").trim();
        s.stage([setting.key], typed === "" ? undefined : typed === NO_LABEL ? "" : typed);
      }}
    />
  );
}

// Labels from every registered repo.
const EVERY_REPO: string[] = [];

// The tracker the labels are read from, with what it asks of a goal, as New goal asks it: the default settings its
// setup gives a new goal, such as Jira's default project, without which Jira lists no labels. tracker: whose labels;
// the default tracker's when empty. The source is null until the trackers are read, so nothing is read before, and
// `unread` says why when they cannot be.
function useLabelSource(tracker?: string): { source: IssueSource | null; unread: string | null } {
  const listed = useData(api.trackers());
  if (!listed.data) return { source: null, unread: listed.error };
  const scheme = tracker || listed.data.default;
  return { source: { tracker: scheme, settings: { ...((listed.data.trackers ?? []).find((t) => t.scheme === scheme)?.goal_defaults ?? {}) } }, unread: null };
}

// What the field says when the labels cannot be listed. The label is still taken, so it says to type it, and the
// service's reason, which speaks of a goal's settings, sits under Details.
export const LABELS_UNLISTED = "Muxxy could not list the labels, so type the label exactly.";

// The label's input: the labels Muxxy lists (GET /v1/labels), read while it is open, with None first. A label no open
// issue has is still taken, and the field says so, so a typo shows. When the labels cannot be read, it says so and
// still takes what is typed. none: whether None is offered (a repo's theme labels use it too, where a theme needs a
// label and only the label of other work may be none). tracker: whose labels; the default tracker's when empty.
export function LabelInput({ label, value, onChange, invalid, none = true, w = 320, tracker }: DraftProps<string> & { label: string; none?: boolean; w?: number; tracker?: string }) {
  const { source, unread } = useLabelSource(tracker);
  const { options, byName, error, loaded, loading } = useLabelSuggestions(EVERY_REPO, source);
  const typed = (value ?? "").trim();
  const why = error ?? unread;
  const hint = why ? LABELS_UNLISTED : loaded && typed && typed !== NO_LABEL && !byName.has(typed) ? "No open issue has this label yet." : null;
  return (
    <Stack gap={4}>
      <Autocomplete
        aria-label={label}
        size="xs"
        w={w}
        placeholder="Pick or type a label"
        value={value ?? ""}
        onChange={onChange}
        data={[...(none ? [NO_LABEL] : []), ...options.map((o) => o.label)]}
        error={invalid}
        maxDropdownHeight={280}
        rightSection={loading ? <Loader size="xs" aria-label="Loading labels" /> : undefined}
        renderOption={({ option }) => {
          const found = byName.get(option.value);
          return found ? <LabelOption row={found} /> : option.value;
        }}
      />
      {/* Advice, not an error: the label is still taken. */}
      {hint && <Text size="xs" c="orange">{hint}</Text>}
      {why && <Details>{why}</Details>}
    </Stack>
  );
}

interface Reader {
  label: string;
  reader: string;
}
type Readers = Record<string, Reader>;

// A reader list in a value: an object of readers by id. An empty one counts as none, as the planner reads it.
function readersIn(value: unknown): Readers | null {
  return value && typeof value === "object" && !Array.isArray(value) && Object.keys(value).length ? (value as Readers) : null;
}

// A new reader's id, from its label: lower case, each run of other characters an underscore, and unique.
function readerId(label: string, taken: string[]): string {
  const base = label.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "") || "reader";
  let id = base;
  for (let n = 2; taken.includes(id); n++) id = `${base}_${n}`;
  return id;
}

const READER_NEEDS = "Give the reader a label and say who reads it.";

// The readers a narrative is written for: a row for each, its label and the text that says who reads it, each edited
// in place. Rows are added and removed, and each change stages the whole list. Removing every row removes the value,
// so the default readers apply, which show while the document sets none.
function ReadersField({ s, setting, known }: { s: Staging; setting: AdvancedSetting; known: AdvancedServed | undefined }) {
  const [adding, setAdding] = useState(false);
  const [draft, setDraft] = useState<Reader>({ label: "", reader: "" });
  const [why, setWhy] = useState<string | null>(null);
  const own = readersIn(s.document[setting.key]);
  const defaults = readersIn(known?.default);
  const rows = own ?? defaults ?? {};
  const stageRows = (next: Readers) => s.stage([setting.key], Object.keys(next).length ? next : undefined);

  function add() {
    const label = draft.label.trim();
    const reader = draft.reader.trim();
    if (!label || !reader) return setWhy(READER_NEEDS);
    stageRows({ ...rows, [readerId(label, Object.keys(rows))]: { label, reader } });
    close();
  }

  function close() {
    setAdding(false);
    setDraft({ label: "", reader: "" });
    setWhy(null);
  }

  return (
    <Stack gap="xs">
      {Object.entries(rows).map(([id, reader]) => (
        <Group key={id} gap="sm" wrap="nowrap" align="flex-start" justify="space-between">
          <div style={{ flex: 1, minWidth: 0 }}>
            <InlineField
              kind="custom"
              label={`reader ${reader.label}`}
              value={{ label: reader.label, reader: reader.reader }}
              multiline
              display={
                <Stack gap={0}>
                  <Text size="sm" fw={600}>{reader.label}</Text>
                  <Text size="sm">{reader.reader}</Text>
                </Stack>
              }
              readOnly={s.readOnly}
              check={(next: Reader) => (next.label.trim() && next.reader.trim() ? null : READER_NEEDS)}
              input={(edit) => (
                <Stack gap={4}>
                  <TextInput size="xs" aria-label={`${reader.label}: label`} value={edit.value.label} error={edit.invalid} onChange={(e) => edit.onChange({ ...edit.value, label: e.currentTarget.value })} />
                  <Textarea size="xs" autosize minRows={2} aria-label={`${reader.label}: who reads it`} value={edit.value.reader} error={edit.invalid} onChange={(e) => edit.onChange({ ...edit.value, reader: e.currentTarget.value })} />
                </Stack>
              )}
              onCommit={(next: Reader) => stageRows({ ...rows, [id]: { label: next.label.trim(), reader: next.reader.trim() } })}
            />
          </div>
          {!s.readOnly && (
            <Button
              size="compact-sm"
              variant="default"
              aria-label={`Remove reader ${reader.label}`}
              onClick={() => {
                const next = { ...rows };
                delete next[id];
                stageRows(next);
              }}
            >
              Remove
            </Button>
          )}
        </Group>
      ))}
      {own === null && <Text size="sm" c="dimmed">{defaults ? "The default readers" : "The default"}</Text>}
      {adding && (
        <Stack gap={4}>
          <TextInput size="xs" label="Label" value={draft.label} onChange={(e) => setDraft({ ...draft, label: e.currentTarget.value })} />
          <Textarea size="xs" autosize minRows={2} label="Who reads it" value={draft.reader} onChange={(e) => setDraft({ ...draft, reader: e.currentTarget.value })} />
          {why && <Text size="xs" c="red">{why}</Text>}
          <Group gap="xs">
            <Button size="compact-sm" onClick={add}>Add</Button>
            <Button size="compact-sm" variant="default" onClick={close}>Cancel</Button>
          </Group>
        </Stack>
      )}
      {!s.readOnly && (
        <Group gap="sm">
          {!adding && <Button size="compact-sm" variant="default" leftSection={<IconPlus size={14} />} onClick={() => setAdding(true)}>Add a reader</Button>}
          {own !== null && <UseTheDefault s={s} setting={setting} />}
          {changed(s, [setting.key]) && <Badge size="xs" color="yellow" variant="light" tt="none">not saved</Badge>}
        </Group>
      )}
      {s.reasons(setting.key).map((r) => <Text key={r} size="xs" c="red">{r}</Text>)}
    </Stack>
  );
}
