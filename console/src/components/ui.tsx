import { useEffect, useState, type ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";
import { useMediaQuery } from "@mantine/hooks";
import { Tooltip, ActionIcon, Anchor, Badge, Button, Code, Collapse, Group, Stack, Table, Text, Title, UnstyledButton } from "@mantine/core";
import { IconArrowDown, IconArrowUp, IconChevronDown, IconChevronRight, IconInfoCircle } from "@tabler/icons-react";
import { issueUrl, refLabel } from "../api";
import { ApiError, SIGNED_OUT, sessionEnded } from "../client";
import { statusWords } from "./status";
import { useAccess, useReadOnlySays } from "../access";
import { ReadOnlyLabel } from "./ReadOnlyLabel";
import { errorText } from "./ReadFailed";
import { SettingLink } from "./SettingLink";
import { Details } from "./Said";
import { Notice } from "./Notice";

// Small pieces every page shares, so each page reads as layout and data.

// Whether the screen is below Mantine's sm breakpoint (48em), where a page makes room for what matters most.
export function usePhone(): boolean {
  return !!useMediaQuery("(max-width: 47.99em)", false, { getInitialValueInEffect: false });
}

// Sets the browser tab's title for a page: "Tasks · Muxxy" for a list, "<name> · Goal · Muxxy" or
// "<name> · Task · Muxxy" for one goal or task (kind). A goal or task page with no name yet, still loading or
// after a failed read, is "Goal · Muxxy" or "Task · Muxxy", so the tab never keeps the page before's title.
// With neither a name nor a kind, the tab stays as it was: a page that draws a "no such" page passes neither,
// so that page's own title stands.
export function usePageTitle(name: string | null | undefined, kind?: "Goal" | "Task"): void {
  useEffect(() => {
    if (!name && !kind) return;
    document.title = [name, kind, "Muxxy"].filter(Boolean).join(" \u00b7 ");
  }, [name, kind]);
}

// A page's title with its actions beside it, and its description below both, across the page's width.
export function PageHeader(props: { title: ReactNode; actions?: ReactNode }) {
  const phone = usePhone();
  const readOnly = useReadOnlySays();
  return (
    <Stack gap={6} mb="lg">
      <Group justify="space-between" align="flex-start" wrap="wrap" gap="md">
        <Title order={1} size={phone ? "h4" : "h2"} style={{ textWrap: "balance", overflowWrap: "anywhere", minWidth: 0, flex: "1 1 320px" }}>{props.title}</Title>
        {props.actions && <Group gap="sm">{props.actions}</Group>}
      </Group>
      {readOnly && <ReadOnlyLabel says={readOnly} />}
    </Stack>
  );
}

export function SectionTitle(props: { children: ReactNode; right?: ReactNode }) {
  return (
    <Group justify="space-between" mt="lg" mb="xs">
      <Title order={2} size="h4">{props.children}</Title>
      {props.right}
    </Group>
  );
}

// A section that folds away under its title: pressing the title hides what is under it, and pressing it again
// shows it. The browser keeps each section's choice by its id, so a section someone folded stays folded the next
// time that page opens. right: what sits at the title's other end, such as a link, shown either way.
// folded: the section starts folded until the person opens it. Either way, their choice is kept after that.
export function FoldSection(props: { id: string; title: ReactNode; right?: ReactNode; folded?: boolean; children: ReactNode; "data-testid"?: string }) {
  const key = `mh:fold:${useLocation().pathname}:${props.id}`;
  const [open, setOpen] = useState(() => {
    const kept = window.localStorage.getItem(key);
    return kept ? kept === "open" : !props.folded;
  });
  const toggle = () => {
    setOpen((now) => {
      window.localStorage.setItem(key, now ? "closed" : "open");
      return !now;
    });
  };
  return (
    <section data-testid={props["data-testid"]}>
      <Group justify="space-between" mt="lg" mb="xs" wrap="wrap">
        <Title order={2} size="h4">
          <UnstyledButton onClick={toggle} aria-expanded={open} style={{ font: "inherit", color: "inherit" }}>
            <Group gap={6} wrap="nowrap" component="span">
              {open ? <IconChevronDown size={18} /> : <IconChevronRight size={18} />}
              <span>{props.title}</span>
            </Group>
          </UnstyledButton>
        </Title>
        {props.right}
      </Group>
      <Collapse expanded={open}>{props.children}</Collapse>
    </section>
  );
}

// A long list in a box of its own: it scrolls inside the box, and folds away, so what comes after it on the
// page is not pushed out of reach. what: the list's name, as the fold says it ("the 12 tasks").
// A list of FOLD_FROM items or fewer is short enough to show as it is, with no box round it.
export const FOLD_FROM = 4;

// also: a second link beside the Hide link, drawn only while the list is shown.
export function ScrollFold({ what, count, also, children }: { what: string; count: number; also?: ReactNode; children: ReactNode }) {
  const [folded, setFolded] = useState(false);
  if (count < FOLD_FROM) return <>{children}</>;
  return (
    <div data-testid="scroll-fold">
      {also && !folded ? (
        <Group gap="md" mb={6}>
          <Anchor component="button" type="button" size="sm" onClick={() => setFolded((now) => !now)} aria-expanded={!folded}>
            {`Hide ${what}`}
          </Anchor>
          {also}
        </Group>
      ) : (
        <Anchor component="button" type="button" size="sm" mb={6} onClick={() => setFolded((now) => !now)} aria-expanded={!folded}>
          {folded ? `Show ${what}` : `Hide ${what}`}
        </Anchor>
      )}
      <Collapse expanded={!folded}>
        <div className="mh-scroll" role="region" aria-label={what} tabIndex={0}>{children}</div>
      </Collapse>
    </div>
  );
}

// The small title over one part of a box, such as a fact and its value.
export function PartTitle({ children }: { children: ReactNode }) {
  return <Text size="xs" fw={600} c="dimmed" tt="uppercase">{children}</Text>;
}

// The heading of a part of a section, a step under SectionTitle: what the few lines under it are about.
export function SubTitle(props: { children: ReactNode; mt?: string | number; mb?: string | number }) {
  return <Title order={3} size="h5" mt={props.mt} mb={props.mb ?? 4}>{props.children}</Title>;
}

// Where a task or goal stands, in the console's words for it, with what that means on hover and for a screen
// reader (components/status.ts).
// label: the words a service served for this status, such as a goal's ending ("Accepted with 2 open findings"), in
// place of the table's.
export function StatusBadge({ status, label }: { status: string; label?: string | null }) {
  const words = { ...statusWords(status), ...(label ? { label } : {}) };
  const badge = (
    <Badge color={words.color} variant="light" radius="sm" tt="none" data-status={status} aria-label={words.meaning ? `${words.label}: ${words.meaning}` : words.label}>
      {words.label}
    </Badge>
  );
  return words.meaning ? <Tooltip label={words.meaning} multiline maw={300} withArrow>{badge}</Tooltip> : badge;
}

// A failure, with what to do about it: the error, the page's own next step when it knows one, then the alert's own
// remedies, which every page keeps: Reload to try again, and where to read why if it fails again.
// next: the page's next step, a sentence drawn above the alert's remedies. retry={false}: the page draws its own
// button that tries again (such as Connect GitHub), so the alert draws no Reload; the line on where to read why stays.
// A lost session is known only by an ApiError with status 401, never by an error's words: a setting error can say
// "not signed in" too. It offers Sign in again alone, since neither the page's next step nor Reload can work until
// then.
// more: what the error of a failed read said of itself (the read's `more`), under Details as ReadFailed shows it.
// field: the Advanced setting the error names (the read's `fixField`); an ApiError carries its own. A sysadmin sees a
// link to its field first among the alert's controls.
export function ErrorAlert({ error: given, more, next, retry = true, field }: { error: string | Error | null; more?: string; next?: ReactNode; retry?: boolean; field?: string | null }) {
  // Whoever reads the logs is shown where the warning that names the error is.
  const readsLogs = useAccess().reads("logs");
  if (!given) return null;
  // An error object is said by errorText; another type than ApiError keeps its message under Details.
  const error = typeof given === "string" ? given : errorText(given);
  const named = field || (given instanceof ApiError ? given.fixField : "");
  const message = more || (typeof given !== "string" && !(given instanceof ApiError) ? given.message : "");
  const signedOut = sessionEnded(given);
  const where = readsLogs ? (
    <Text size="xs">
      If it fails again, <Anchor component={Link} to={`/sysadmin/logs?q=${encodeURIComponent(error.slice(0, 60))}&minutes=60`} size="xs">Sysadmin, Logs</Anchor>{" "}
      has the warning that names it.
    </Text>
  ) : (
    <Text size="xs">If it fails again, ask an admin to find its warning on the Logs page.</Text>
  );
  // Without Reload and the logs, the page's own button is what the reader presses.
  const beside = !signedOut && !retry && !readsLogs;
  const controls = signedOut ? (
    <>
      <Button size="compact-sm" variant="white" color="red" onClick={() => window.dispatchEvent(new Event(SIGNED_OUT))}>Sign in again</Button>
      <Text size="xs">After you sign in, you return to this page.</Text>
    </>
  ) : (
    <>
      <SettingLink field={named} />
      {retry && <Button size="compact-sm" variant="white" color="red" onClick={() => window.location.reload()}>Reload to try again</Button>}
      {where}
    </>
  );
  return (
    <Notice tone="error" mb="md" title={signedOut ? "Your session ended" : "Something failed"} data-testid="error-alert" action={beside ? { none: "beside" } : controls}>
      <Stack gap="xs">
        <Text size="sm">{signedOut ? "The console could not read this page because you are no longer signed in." : error}</Text>
        {message && message !== error ? <Details>{message}</Details> : null}
        {!signedOut && (typeof next === "string" ? <Text size="xs">{next}</Text> : next)}
        {beside && where}
      </Stack>
    </Notice>
  );
}

export function Id({ children }: { children: ReactNode }) {
  return <Text ff="monospace" size="xs" c="dimmed">{children}</Text>;
}

// An issue by its name, as a link to where a person reads it. One whose tracker gives no address, and a task
// kept in Muxxy alone, is its name with no link. mono: beside a title, as the small print under it.
export function IssueLink({ issueRef, mono = false, size }: { issueRef: string; mono?: boolean; size?: "xs" | "sm" }) {
  const url = issueUrl(issueRef);
  const look = { size: size ?? (mono ? "xs" : "sm"), ff: mono ? "monospace" : undefined } as const;
  if (url) return <Anchor href={url} target="_blank" rel="noreferrer" {...look}>{refLabel(issueRef)}</Anchor>;
  return mono ? <Text span c="dimmed" {...look}>{refLabel(issueRef)}</Text> : <Code>{refLabel(issueRef)}</Code>;
}

// A row's link to a goal or task. A task with a short name is called by it, over its title; anything else is
// called by its title, over its id.
export function TitleLink(props: { to: string; title: string; id: string; name?: string | null }) {
  return (
    <>
      <Anchor component={Link} to={props.to} fw={500} size="sm">{props.name || props.title}</Anchor>
      {props.name ? <Text size="xs" c="dimmed" lineClamp={1} title={props.title}>{props.title}</Text> : <Id>{props.id}</Id>}
    </>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <Text c="dimmed" size="sm" py="md">{children}</Text>;
}

// A column's header: what the cell shows, or a column's name and what the column holds.
export type Head = ReactNode | readonly [label: string, info: string];

function isTip(head: Head): head is readonly [string, string] {
  return Array.isArray(head) && head.length === 2 && typeof head[0] === "string" && typeof head[1] === "string";
}

// One header cell. A [name, info] pair draws the name with an "i" that says what the column holds, as Facts
// does for a row; a pair with no info draws the name alone, and one with no name draws an empty header.
// press: the column sorts, so its name is a button that does it. The "i" stays a control of its own.
function HeadCell({ head, press, mark }: { head: Head; press?: () => void; mark?: string }) {
  const button = (label: string) => <UnstyledButton fw="inherit" fz="inherit" onClick={press}>{label}{mark === "ascending" && <IconArrowUp size={14} aria-hidden style={{ verticalAlign: "middle" }} />}{mark === "descending" && <IconArrowDown size={14} aria-hidden style={{ verticalAlign: "middle" }} />}</UnstyledButton>;
  if (!isTip(head)) return <>{press && typeof head === "string" ? button(head) : head}</>;
  const [label, info] = head;
  if (!press) return info ? <LabelTip label={label} info={info} /> : <>{label}</>;
  return info ? <LabelTip label={button(label)} info={info} named={`What ${label} is`} /> : button(label);
}

// A table in a bordered, scrolling container, with the header row given as labels or [name, info] pairs.
// sorted: each heading's aria-sort, for a table whose headings sort its rows. presses: what pressing each heading
// does, for a heading that sorts. maxHeight: the table scrolls within it, and its headings stay in view.
export function DataTable(props: { head: Head[]; children: ReactNode; minWidth?: number; maxHeight?: number; caption?: string; sorted?: (("ascending" | "descending" | "none") | undefined)[]; presses?: ((() => void) | undefined)[] }) {
  return (
    <Table.ScrollContainer minWidth={props.minWidth ?? 720} maxHeight={props.maxHeight} type="native">
      <Table withTableBorder stickyHeader={props.maxHeight !== undefined} captionSide="top">
        {props.caption && <Table.Caption>{props.caption}</Table.Caption>}
        <Table.Thead>
          <Table.Tr>{props.head.map((h, i) => <Table.Th key={i} aria-sort={props.sorted?.[i]}><HeadCell head={h} press={props.presses?.[i]} mark={props.sorted?.[i]} /></Table.Th>)}</Table.Tr>
        </Table.Thead>
        <Table.Tbody>{props.children}</Table.Tbody>
      </Table>
    </Table.ScrollContainer>
  );
}

// The cell that names a row: a goal's or a task's title, a person's email. It keeps room for its words, so the
// other columns never squeeze it to a few letters a line, and it breaks a word only when the word is longer than
// the cell. Every table's name column is this one.
export function NameCell({ children, maw = 420, ...rest }: { children: ReactNode; maw?: number; "data-testid"?: string }) {
  return <Table.Td miw={240} maw={maw} style={{ overflowWrap: "break-word", wordBreak: "normal" }} {...rest}>{children}</Table.Td>;
}

// A setting's name with an "i" beside it that shows what the setting decides on hover or focus. Facts draws it
// for a row and DataTable for a column, so no page copies its markup. named: the "i"'s name for a screen reader,
// when "What <label> is" does not fit.
export function LabelTip({ label, info, named }: { label: ReactNode; info: string; named?: string }) {
  const name = typeof label === "string" ? label : "this setting";
  return (
    <Group gap={6} wrap="nowrap" component="span">
      <span>{label}</span>
      <Tooltip label={info} multiline maw={340} withArrow events={{ hover: true, focus: true, touch: true }}>
        <ActionIcon variant="transparent" color="gray" size="xs" aria-label={named ?? `What ${name} is`}>
          <IconInfoCircle size={15} />
        </ActionIcon>
      </Tooltip>
    </Group>
  );
}

// Label and value pairs, two columns wide on a large screen.
// A row's label, its value, and an optional note on what the setting is for: an "i" beside the label shows it on
// hover or focus.
export function Facts({ items, help }: { items: ([string, ReactNode] | [string, ReactNode, string])[]; help?: (label: string, info: string) => ReactNode }) {
  return (
    <Table variant="vertical" withTableBorder layout="fixed" className="mh-facts">
      <Table.Tbody>
        {items.map(([label, value, info]) => (
          <Table.Tr key={label}>
            <Table.Th className="mh-facts-label">
              {info ? help?.(label, info) ?? <LabelTip label={label} info={info} /> : label}
            </Table.Th>
            <Table.Td style={{ overflowWrap: "anywhere" }}>{value}</Table.Td>
          </Table.Tr>
        ))}
      </Table.Tbody>
    </Table>
  );
}

// A pull request's link, named by its number, opening GitHub in a new tab. Every list that shows one uses it. named:
// the link says "PR" itself, where no column or word beside it does.
export function PrLink({ url, size = "sm", named = false }: { url: string; size?: "xs" | "sm"; named?: boolean }) {
  const number = url.replace(/\/$/, "").split("/").pop();
  return (
    <Anchor href={url} target="_blank" size={size} onClick={(e) => e.stopPropagation()}>
      {named && "PR "}#{number}
    </Anchor>
  );
}
