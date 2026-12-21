import { useState, type ReactNode } from "react";
import { TicketText } from "../../components/TicketText";
import { Badge, Code, Collapse, Group, List, Paper, Stack, Text, UnstyledButton } from "@mantine/core";
import type { Finding, ReviewShown } from "../../api";
import { ActionButton } from "../../components/ActionButton";
import type { Action, Run } from "../../action";

// The most open findings shown in full before they are grouped by kind: a person deciding reads a few, never a page.
export const SHOWN_BEFORE_COUNTING = 5;

// What each kind of finding is called: a plan review's kinds (planner/plan_review.py KINDS) and a document review's
// (planner/document_review.py KINDS).
const KIND_NAMES: Record<string, string> = {
  missing_step: "Missing work",
  order: "Order",
  size: "Size",
  repo: "Repo",
  check: "Checks",
  risk: "Risk",
  scope: "Scope",
  quality: "Quality",
  coherence: "Coherence",
  completeness: "Completeness",
};

// What would settle a finding: new text, or a question for the document's author.
function settles(finding: Finding): string {
  return finding.change ? [finding.asks ? "Ask the author" : "To fix it", finding.change].join(": ") : "";
}

// One finding that blocks and is still open, as a card: its kind, the line or tasks it is about, what is wrong and
// what would settle it. With onDismiss, Not a problem settles it here.
export function FindingCard({ finding, action, onDismiss }: { finding: Finding; action?: Action; onDismiss?: (run: Run) => Promise<unknown> }) {
  return (
    <Paper withBorder p="sm" radius="md" data-testid="review-finding">
      <Group justify="space-between" align="flex-start" wrap="wrap" gap="sm">
        <Stack gap={4} style={{ flex: "1 1 320px" }}>
          <Group gap={6}>
            <Badge variant="light" color="red" tt="none" radius="sm">{finding.kind ? KIND_NAMES[finding.kind] ?? finding.kind : "Blocks"}</Badge>
            {finding.line && finding.url ? (
              <Badge variant="outline" tt="none" radius="sm" component="a" href={finding.url} target="_blank" rel="noreferrer" style={{ cursor: "pointer" }}>Line {finding.line}</Badge>
            ) : finding.line ? (
              <Badge variant="outline" tt="none" radius="sm">Line {finding.line}</Badge>
            ) : null}
            {finding.tasks.map((task) => <Badge key={task} variant="outline" tt="none" radius="sm">{task}</Badge>)}
          </Group>
          <Text size="sm"><TicketText>{finding.says}</TicketText></Text>
          {finding.passage ? (
            // The passage as reviewed beside the new text, so the owner reads what changes before Improve.
            <Group align="flex-start" wrap="wrap" gap="sm" data-testid="review-finding-change">
              <Stack gap={2} style={{ flex: "1 1 200px" }}>
                <Text size="xs" c="dimmed">The passage now</Text>
                <Code block data-testid="review-finding-passage">{finding.passage}</Code>
              </Stack>
              {finding.change && <Text size="sm" style={{ flex: "1 1 200px" }}><TicketText>{settles(finding)}</TicketText></Text>}
            </Group>
          ) : (
            finding.change && <Text size="sm"><TicketText>{settles(finding)}</TicketText></Text>
          )}
        </Stack>
        {onDismiss && <ActionButton size="xs" variant="default" action={action} doing="Dismissing…" run={onDismiss}>Not a problem</ActionButton>}
      </Group>
    </Paper>
  );
}

// What a review of a goal's plan or its document found (planner/review_run.py current), drawn the same for both: the
// review's line, what the page puts under it (children), each finding that blocks and is still open as a card, grouped
// by kind past a few, and what was fixed, what is only advice and what was dismissed as counts that open. Which
// finding is which is the planner's (groups). says: the line, when the page adds to the served one. hideOpen: the open
// findings show elsewhere on the page. onDismiss: what Not a problem sends for a finding, where a page offers it.
export function ReviewFindings({ review, says, hideOpen = false, action, onDismiss, children }: {
  review: ReviewShown;
  says?: string;
  hideOpen?: boolean;
  action?: Action;
  onDismiss?: (id: string) => (run: Run) => Promise<unknown>;
  children?: ReactNode;
}) {
  const [open, setOpen] = useState<string | null>(null);
  const groups = review.groups ?? { blocking: [], advice: [], fixed: [], dismissed: [] };
  const pick = (ids: string[] | undefined) => review.findings.filter((f) => (ids ?? []).includes(f.id));
  const still = pick(groups.blocking);
  const kinds = [...new Set(still.map((f) => f.kind || "other"))];
  const grouped = still.length > SHOWN_BEFORE_COUNTING;
  const card = (f: Finding) => <FindingCard key={f.id} finding={f} action={action} onDismiss={onDismiss?.(f.id)} />;
  const lists: [string, string, Finding[]][] = [
    ["fixed", "fixed", pick(groups.fixed)],
    ["advice", pick(groups.advice).length === 1 ? "suggestion" : "suggestions", pick(groups.advice)],
    ["dismissed", "dismissed", pick(groups.dismissed)],
  ];
  const shown = lists.find(([key]) => key === open)?.[2] ?? [];
  // A suggestion opens as a card, as a finding that blocks is drawn: its passage, its new text and its line's link.
  const cards = open === "advice" ? shown : [];
  return (
    <Stack gap="sm">
      <Text size="sm" data-testid="review-says"><TicketText>{says ?? review.says ?? ""}</TicketText></Text>
      {children}
      {!hideOpen && !grouped && still.map(card)}
      {!hideOpen && grouped && (
        <Group gap={6} data-testid="review-finding-kinds">
          {kinds.map((kind) => (
            <UnstyledButton key={kind} onClick={() => setOpen(open === kind ? null : kind)} aria-expanded={open === kind}>
              <Badge variant={open === kind ? "filled" : "light"} color="red" tt="none" radius="sm" size="lg" style={{ cursor: "pointer" }}>
                {KIND_NAMES[kind] ?? "Other"}: {still.filter((f) => (f.kind || "other") === kind).length}
              </Badge>
            </UnstyledButton>
          ))}
        </Group>
      )}
      {!hideOpen && grouped && open && kinds.includes(open) && still.filter((f) => (f.kind || "other") === open).map(card)}
      {lists.some(([, , items]) => items.length > 0) && (
        <Group gap={6}>
          {lists.filter(([, , items]) => items.length > 0).map(([key, word, items]) => (
            <UnstyledButton key={key} onClick={() => setOpen(open === key ? null : key)} aria-expanded={open === key} data-testid={`review-${key}`}>
              <Badge variant={open === key ? "filled" : "default"} tt="none" radius="sm" style={{ cursor: "pointer" }}>{items.length} {word}</Badge>
            </UnstyledButton>
          ))}
        </Group>
      )}
      {cards.map((f) => <FindingCard key={f.id} finding={f} />)}
      <Collapse expanded={shown.length > 0 && cards.length === 0}>
        <List size="sm" spacing={4} data-testid="review-list">
          {shown.map((f) => (
            // One size and one color: what was wrong, then what settles it, read as one sentence after another.
            <List.Item key={f.id}><TicketText>{[f.says, f.change ? settles(f) : ""].filter(Boolean).join(" ")}</TicketText></List.Item>
          ))}
        </List>
      </Collapse>
    </Stack>
  );
}
