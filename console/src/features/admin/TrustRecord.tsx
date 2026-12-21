import { useState, type ReactNode } from "react";
import { Box, Button, Center, Group, Loader, Modal, Stack, Table, Text, Title } from "@mantine/core";
import { IconArrowBackUp, IconArrowForwardUp, IconCircleCheck, IconCircleX, IconGitMerge, IconRestore, type Icon } from "@tabler/icons-react";
import { api, type TrustChange, type TrustEntry, type TrustLevelName, type TrustRecordAnswer } from "../../api";
import { Address } from "../../components/Address";
import { ConfirmButton } from "../../components/ConfirmButton";
import { ReadFailed } from "../../components/ReadFailed";
import { RowCards } from "../../components/RowCards";
import { TRUST_LEVELS, TrustLevel, colorOf } from "../../components/TrustLevel";
import { DataTable, Empty, NameCell, PrLink } from "../../components/ui";
import { useData } from "../../data";
import { cssPercent, dateTimeWithZone, number, percent } from "../../display";
import { whyHeld } from "../tasks/approvalWords";

// A Muxxy dev's trust, for a sysadmin alone: the Trust cell of the Users table, and the record it opens
// (GET /v1/admin/users/{email}/trust, planner/trust_api.py). Each of the record's buttons asks first, and its answer
// is the record as it is now, which shows at once.

// What became of a change, by the entry's outcome. merged is this page's own: a reviewed merge with no entry.
const OUTCOMES: Record<string, { name: string; icon: Icon; color: string }> = {
  approved: { name: "Approved", icon: IconCircleCheck, color: "teal.6" },
  sent_back: { name: "Sent back", icon: IconArrowBackUp, color: "orange.6" },
  withdrawn: { name: "Withdrawn", icon: IconArrowForwardUp, color: "dimmed" },
  reverted: { name: "Reverted", icon: IconCircleX, color: "red.6" },
  mark_removed: { name: "Mark removed", icon: IconRestore, color: "dimmed" },
  started_over: { name: "Started over", icon: IconRestore, color: "dimmed" },
  merged: { name: "Merged", icon: IconGitMerge, color: "dimmed" },
};

// The Trust cell of the Users table: the level, and the score once there is one. Pressing it opens the record.
export function TrustButton({ email, level, share, onOpen }: { email: string; level: TrustLevelName; share?: number | null; onOpen: () => void }) {
  const { name, icon: Icon, color } = TRUST_LEVELS[level];
  const scored = typeof share === "number";
  return (
    <Button
      size="compact-sm"
      variant="default"
      leftSection={<Icon size={16} color={colorOf(color)} aria-hidden />}
      onClick={onOpen}
      aria-label={`${name}${scored ? ` ${percent(share)}` : ""}, trust record of ${email}`}
    >
      {name}{scored && <Text span size="sm" c="dimmed" ml={6}>{percent(share)}</Text>}
    </Button>
  );
}

export function TrustRecord({ email, onClose }: { email: string | null; onClose: () => void }) {
  const { data, error, more } = useData(email ? api.trustRecord(email) : null);
  return (
    <Modal opened={email !== null} onClose={onClose} title={<Text fw={600} style={{ overflowWrap: "anywhere" }}>Trust record of {email}</Text>} size={1120} centered>
      {error && <ReadFailed what="the trust record" error={error} more={more} />}
      {!data && !error && <Center h={120}><Loader aria-label="Loading the trust record" /></Center>}
      {email && data && <Record email={email} record={data} />}
    </Modal>
  );
}

// A line of the record's tables: an entry, or a reviewed merge that has none.
type Line = Pick<TrustEntry, "outcome" | "task_id" | "title" | "change" | "why" | "reason" | "decided_by" | "yolo" | "at"> & { key: string };

function Record({ email, record }: { email: string; record: TrustRecordAnswer }) {
  const [older, setOlder] = useState(false);
  const { level, share, bar, entries, changes } = record;
  const counted = entries.filter((entry) => entry.counts);
  const line = (entry: TrustEntry): Line => ({ ...entry, key: `entry-${entry.id}` });
  // A reviewed merge with no entry, such as a YOLO whose fixes changed the change, counts for nothing, and may be
  // marked as reverted like any other.
  const named = new Set(entries.map((entry) => entry.task_id));
  const unnamed = changes
    .filter((change) => change.reviewed_by && !named.has(change.task_id))
    .map((change): Line => ({ ...change, key: `change-${change.task_id}`, outcome: "merged", why: null, reason: "", decided_by: change.reviewed_by ?? "", yolo: false, at: change.merged_at }));
  const rest = [...entries.filter((entry) => !entry.counts).map(line), ...unnamed].sort((a, b) => b.at.localeCompare(a.at));
  const unread = changes.filter((change) => !change.reviewed_by);

  // The one line of each reviewed merge that has its Mark as reverted, or the way to take the mark off: the newest that
  // counts, or else the newest. A merge with no review has its own in the table below.
  const reviewed = new Map(changes.filter((change) => change.reviewed_by).map((change) => [change.task_id, change]));
  const holds = new Map<string, string>();
  for (const one of [...counted.map(line), ...rest]) {
    if (one.task_id && reviewed.has(one.task_id) && !holds.has(one.task_id)) holds.set(one.task_id, one.key);
  }
  const mark = (one: Line) => {
    const change = one.task_id ? reviewed.get(one.task_id) : undefined;
    return change && holds.get(change.task_id) === one.key ? <Mark email={email} change={change} /> : null;
  };

  return (
    <Stack gap="lg">
      <Group justify="space-between" align="flex-end" wrap="wrap">
        <Stack gap={2}>
          <TrustLevel level={level} />
          {share === null
            ? <Text size="sm">No score yet</Text>
            : <Text size="sm">{tally(counted)}</Text>}
        </Stack>
        {counted.length > 0 && (
          <ConfirmButton
            size="xs"
            variant="default"
            color="red"
            label="Start over"
            title="Start this trust record over?"
            says={`${email} goes back to New, and nothing on the record counts any more. A sysadmin approves their next changes.`}
            onConfirm={(run) => run(api.trustStartOver(email))}
          />
        )}
      </Group>
      {share !== null && <ScoreBar level={level} share={share} bar={bar} />}
      <Section title="Changes that count">
        {counted.length ? <Lines lines={counted.map(line)} action={mark} /> : <Empty>None yet</Empty>}
      </Section>
      <Section title="Merged with no review">
        {unread.length ? <Unreviewed email={email} changes={unread} /> : <Empty>None</Empty>}
      </Section>
      {rest.length > 0 && (
        <Stack gap="xs" align="flex-start">
          <Button size="compact-sm" variant="subtle" aria-expanded={older} onClick={() => setOlder(!older)}>
            {older ? "Hide what does not count" : `Show what does not count (${number(rest.length)})`}
          </Button>
          {older && <Box w="100%"><Lines lines={rest} action={mark} /></Box>}
        </Stack>
      )}
    </Stack>
  );
}

// What the entries that count were. A change that was approved and then reverted has two, so they are counted as
// entries and not as changes.
function tally(entries: TrustEntry[]): string {
  const named = ["approved", "sent_back", "withdrawn", "reverted"]
    .map((outcome) => ({ name: OUTCOMES[outcome].name.toLowerCase(), many: entries.filter((entry) => entry.outcome === outcome).length }))
    .filter(({ many }) => many > 0);
  if (entries.length === 1) return `Last entry: ${named[0]?.name}`;
  return `Last ${number(entries.length)} entries: ${named.map(({ name, many }) => `${number(many)} ${name}`).join(", ")}`;
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Stack gap="xs" component="section" aria-label={title}>
      <Title order={3} size="h5">{title}</Title>
      {children}
    </Stack>
  );
}

// The score against the bar. The score's number is above its end and the bar's is below its mark, so the two never
// meet, and each number leans in from the edge it is near.
function ScoreBar({ level, share, bar }: { level: TrustLevelName; share: number; bar: number }) {
  const at = (value: number) => ({ left: cssPercent(value), transform: `translateX(${cssPercent(-value)})`, whiteSpace: "nowrap" as const });
  return (
    <Box pos="relative" py={22} data-testid="trust-score">
      <Text size="sm" fw={600} pos="absolute" top={0} style={at(share)}>{percent(share)}</Text>
      <Box h={12} style={{ borderRadius: 6, background: "var(--mantine-color-default-border)", overflow: "hidden" }}>
        <Box h={12} w={cssPercent(share)} bg={TRUST_LEVELS[level].color} />
      </Box>
      <Box pos="absolute" top={18} left={cssPercent(bar)} h={20} w={2} bg="var(--mantine-color-text)" />
      <Text size="xs" pos="absolute" bottom={0} style={at(bar)}>Trusted at {percent(bar)}</Text>
    </Box>
  );
}

function ChangeName({ title, change }: { title: string | null; change: string | null }) {
  if (!change) return null;
  return (
    <Stack gap={0} align="flex-start">
      {title && <Text size="sm">{title}</Text>}
      <PrLink url={change} named />
    </Stack>
  );
}

// What an entry was for, with the pull request it names as a link.
function Reason({ text }: { text: string }) {
  const [, url, rest] = /^(https:\/\/\S+) (.*)$/.exec(text) ?? [];
  return <Text size="xs" c="dimmed">{url ? <><PrLink url={url} size="xs" named /> {rest}</> : text}</Text>;
}

function Outcome({ outcome, reason }: Line) {
  const { name, icon: Icon, color } = OUTCOMES[outcome] ?? OUTCOMES.merged;
  return (
    <Group gap={6} wrap="nowrap" align="flex-start">
      <Icon size={16} color={colorOf(color)} aria-hidden style={{ flexShrink: 0, marginTop: 2 }} />
      <div>
        <Text size="sm">{name}</Text>
        {reason && <Reason text={reason} />}
      </div>
    </Group>
  );
}

function Lines({ lines, action }: { lines: Line[]; action: (line: Line) => ReactNode }) {
  const head = ["Change", "Outcome", "Why it was reviewed", "Decided by", "When"];
  const rows = lines.map((one) => ({
    key: one.key,
    name: <ChangeName {...one} />,
    outcome: <Outcome {...one} />,
    held: <Text size="sm">{whyHeld(one.why)}</Text>,
    by: <Text size="sm" c="dimmed" style={{ overflowWrap: "break-word" }}><Address of={one.decided_by} />{one.yolo && ", by YOLO"}</Text>,
    at: <Text size="sm" c="dimmed">{dateTimeWithZone(one.at)}</Text>,
    button: action(one),
    reviewed: !!one.why,
  }));
  const buttons = rows.some((row) => row.button);
  return (
    <RowCards
      table={
        <DataTable head={buttons ? [...head, ""] : head} minWidth={860}>
          {rows.map((row) => (
            <Table.Tr key={row.key} data-testid={row.key}>
              <NameCell>{row.name}</NameCell>
              <Table.Td>{row.outcome}</Table.Td>
              <Table.Td>{row.held}</Table.Td>
              <Table.Td>{row.by}</Table.Td>
              <Table.Td miw={130}>{row.at}</Table.Td>
              {buttons && <Table.Td><Group justify="flex-end">{row.button}</Group></Table.Td>}
            </Table.Tr>
          ))}
        </DataTable>
      }
      cards={rows.map((row) => ({
        key: row.key,
        name: row.name,
        fields: [["Outcome", row.outcome], ...(row.reviewed ? [["Why it was reviewed", row.held] as [string, ReactNode]] : []), ["Decided by", row.by], ["When", row.at]],
        actions: row.button,
      }))}
    />
  );
}

function Unreviewed({ email, changes }: { email: string; changes: TrustChange[] }) {
  const rows = changes.map((change) => ({
    key: `unreviewed-${change.task_id}`,
    name: <ChangeName {...change} />,
    merged: <Text size="sm" c="dimmed">{dateTimeWithZone(change.merged_at)}</Text>,
    button: <Mark email={email} change={change} />,
  }));
  return (
    <RowCards
      table={
        <DataTable head={["Change", "Merged", ""]} minWidth={560}>
          {rows.map((row) => (
            <Table.Tr key={row.key} data-testid={row.key}>
              <NameCell>{row.name}</NameCell>
              <Table.Td>{row.merged}</Table.Td>
              <Table.Td><Group justify="flex-end">{row.button}</Group></Table.Td>
            </Table.Tr>
          ))}
        </DataTable>
      }
      cards={rows.map((row) => ({ key: row.key, name: row.name, fields: [["Merged", row.merged]], actions: row.button }))}
    />
  );
}

// Mark as reverted, on a merged change, or Remove the mark, on one that is marked.
function Mark({ email, change }: { email: string; change: TrustChange }) {
  if (change.reverted) {
    return (
      <ConfirmButton
        size="compact-xs"
        variant="default"
        label="Remove the mark"
        title="Remove the reverted mark?"
        says="The change no longer counts as reverted. The record keeps that you removed the mark."
        onConfirm={(run) => run(api.trustRemoveMark(email, change.task_id))}
      />
    );
  }
  return (
    <ConfirmButton
      size="compact-xs"
      variant="light"
      color="red"
      label="Mark as reverted"
      title="Mark this change as reverted?"
      says={`The change counts against ${email}'s score. Nothing changes on GitHub.`}
      onConfirm={(run) => run(api.trustMarkReverted(email, change.task_id))}
    />
  );
}
