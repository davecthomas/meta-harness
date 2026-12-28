import { useState, type ReactNode } from "react";
import { TicketText } from "../../components/TicketText";
import { Badge, Code, Group, Stack, Text, UnstyledButton } from "@mantine/core";
import type { Finding, ReviewShown } from "../../api";
import { ActionButton } from "../../components/ActionButton";
import { FindingCard } from "../../components/FindingCard";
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

// What a review reviewed: the goal's document, or its plan.
type Subject = "document" | "plan";

// One finding of a goal's review, as the shared card: a plan's tasks over its lines, and the kind, a document's path
// and line, the passage and what would settle it under More detail. With onDismiss, Not a problem settles it here.
export function GoalFinding({ finding, of, action, onDismiss }: { finding: Finding; of: Subject; action?: Action; onDismiss?: (run: Run) => Promise<unknown> }) {
  const plans = of === "plan";
  return (
    <FindingCard
      finding={finding}
      about="document"
      asks={finding.asks}
      answered={finding.answered}
      kind={finding.kind ? KIND_NAMES[finding.kind] ?? finding.kind : "Blocks"}
      at={plans ? undefined : { path: finding.tasks[0], line: finding.line, href: finding.url }}
      marks={plans && finding.tasks.length > 0 && finding.tasks.map((task) => <Badge key={task} variant="outline" tt="none" radius="sm">{task}</Badge>)}
      action={onDismiss && <ActionButton size="xs" variant="default" action={action} doing="Dismissing…" run={onDismiss}>Not a problem</ActionButton>}
    >
      <TicketText>{finding.says}</TicketText>
      {finding.passage ? (
        // The passage as reviewed beside the new text, so the owner reads what changes before Improve.
        <Group align="flex-start" wrap="wrap" gap="sm" mt={4} data-testid="review-finding-change">
          <Stack gap={2} style={{ flex: "1 1 200px" }}>
            <Text size="xs" c="dimmed">The passage now</Text>
            <Code block data-testid="review-finding-passage">{finding.passage}</Code>
          </Stack>
          {finding.change && <Text size="sm" style={{ flex: "1 1 200px" }}><TicketText>{settles(finding)}</TicketText></Text>}
        </Group>
      ) : (
        finding.change && <Text size="sm" mt={4}><TicketText>{settles(finding)}</TicketText></Text>
      )}
    </FindingCard>
  );
}

// What a review of a goal's plan or its document found (planner/review_run.py current), drawn the same for both: the
// review's line, what the page puts under it (children), each finding that blocks and is still open as a card, grouped
// by kind past a few, and what was fixed, what is only advice and what was dismissed as counts that open to the same
// cards. Which finding is which is the planner's (groups). of: what the review read. says: the line, when the page adds
// to the served one. hideOpen: the open findings show elsewhere on the page. onDismiss: what Not a problem sends for a
// finding, where a page offers it.
export function ReviewFindings({ review, of, says, hideOpen = false, action, onDismiss, children }: {
  review: ReviewShown;
  of: Subject;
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
  const card = (f: Finding) => <GoalFinding key={f.id} finding={f} of={of} action={action} onDismiss={onDismiss?.(f.id)} />;
  const lists: [string, string, Finding[]][] = [
    ["fixed", "fixed", pick(groups.fixed)],
    ["advice", pick(groups.advice).length === 1 ? "suggestion" : "suggestions", pick(groups.advice)],
    ["dismissed", "dismissed", pick(groups.dismissed)],
  ];
  const shown = lists.find(([key]) => key === open)?.[2] ?? [];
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
      {shown.map((f) => <GoalFinding key={f.id} finding={f} of={of} />)}
    </Stack>
  );
}
