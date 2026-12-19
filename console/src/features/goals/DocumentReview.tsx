import { useMemo } from "react";
import { Alert, Anchor, Badge, Group, Paper, Stack, Text } from "@mantine/core";
import { api, type DocumentFixShown, type Goal } from "../../api";
import { useData } from "../../data";
import { SectionTitle } from "../../components/ui";
import { AsWritten, Details } from "../../components/Said";
import { needsOfGoal, useNeedsYou } from "../overview/needsYou";
import { NeedButton } from "./needActions";
import { issueUrl } from "../trackers/refs";
import type { DocumentFinding, DocumentReviewShown } from "./api";

// The needs this part draws: a review that found something that blocks, a goal that stopped after its review or its
// improvement, and a fix of the document that ended without landing.
const DOCUMENT_NEEDS = new Set(["review_document", "improve_document", "improve_again", "plan_document"]);
// The needs that wait on a decision about the document, drawn in orange; the others are a next stage's button.
const DECIDE = new Set(["review_document", "improve_again"]);

// Where the newest fix of the document stands, in one line (planner/document_improve.py shown). Nothing for a fix
// that ended: its need says why, beside its buttons.
function fixLine(fix: DocumentFixShown): string {
  const where = fix.new ? `a new file, ${fix.path} in ${fix.repo}` : `${fix.path} in ${fix.repo}`;
  if (fix.state === "filing") return `Muxxy is filing the issue that fixes the document in ${where}.`;
  if (fix.state === "running") return fix.pr_url ? `Muxxy fixed the document in ${where}, and its pull request is open.` : `Muxxy is fixing the document in ${where}.`;
  if (fix.state === "landed") return `The fix of the document in ${where} merged.`;
  return "";
}

// The newest fix of the document: where it stands, with its pull request or its issue.
function DocumentFix({ fix }: { fix: DocumentFixShown }) {
  const line = fixLine(fix);
  if (!line) return null;
  const link = fix.pr_url ?? issueUrl(fix.ref ?? "");
  return (
    <Group gap="xs" data-testid="document-fix">
      <Text size="sm">{line}</Text>
      {link && <Anchor size="sm" href={link} target="_blank" rel="noreferrer">{fix.pr_url ? "Open the pull request" : "Open the issue"}</Anchor>}
    </Group>
  );
}

// One finding that blocks and is still open: where in the document, what is wrong, and the change that would settle it
// or the question for the author. Settled in the document itself: Review again reads it once it changes.
function FindingCard({ finding }: { finding: DocumentFinding }) {
  return (
    <Paper withBorder p="sm" radius="md" data-testid="document-finding">
      <Stack gap={4}>
        <Group gap={6}>
          <Badge variant="light" color="red" tt="none" radius="sm">Blocks</Badge>
          {finding.line ? <Badge variant="outline" tt="none" radius="sm">Line {finding.line}</Badge> : null}
        </Group>
        <Text size="sm">{finding.says}</Text>
        {finding.change && <Text size="sm">{finding.asks ? "Ask the author" : "To fix it"}: {finding.change}</Text>}
      </Stack>
    </Paper>
  );
}

// What the review found, in one line.
function summaryOf(review: DocumentReviewShown): string {
  const { counts } = review;
  if (review.standing === "running") return "Muxxy is reviewing the document now.";
  if (review.state === "failed" && !review.started) return `The review did not start: ${review.summary.replace(/\.?\s*$/, ".")}`;
  if (review.standing === "unfinished") return "The review did not finish.";
  if (counts.found === 0) return "The review looked for problems and found none.";
  const problems = `${counts.found} problem${counts.found === 1 ? "" : "s"}`;
  return `The review found ${problems}: ${counts.open} that block${counts.open === 1 ? "s" : ""}, ${counts.advice} advice, ${counts.fixed} fixed.`;
}

// The review of a goal's document, on its page: what the review found, where Muxxy read the text, each finding that
// is still open, and the buttons the goal's needs serve for it. Nothing before the goal's first review.
export function DocumentReview({ goal }: { goal: Goal }) {
  const { data } = useData(api.documentReview(goal.id));
  const { items } = useNeedsYou();
  const needs = useMemo(() => needsOfGoal(items, goal.id).filter((need) => DOCUMENT_NEEDS.has(need.action ?? "")), [items, goal.id]);
  const review = data?.review ?? null;
  if (!review && !needs.length) return null;
  // Which findings are which is the planner's (planner/document_review.py current).
  const pick = (ids: string[] | undefined) => (review?.findings ?? []).filter((f) => (ids ?? []).includes(f.id));
  const blocking = pick(review?.groups?.blocking);
  const advice = pick(review?.groups?.advice);
  const settled = pick(review?.groups?.settled);
  return (
    <div id="goal-document-review" data-testid="document-review">
      <SectionTitle>Document review</SectionTitle>
      <Stack gap="xs" mb="md">
        {review && <Text size="sm">{summaryOf(review)}</Text>}
        {review?.read_from && (
          <Text size="xs" c="dimmed">
            Read from {review.read_from}
            {review.shown_chars ? `. The document is longer than a review can read, so the review read only its first ${review.shown_chars.toLocaleString("en-US")} characters.` : ""}
          </Text>
        )}
        {review?.summary && review.started && <Details label="The reviewer's summary"><AsWritten>{review.summary}</AsWritten></Details>}
        {goal.document_fix && <DocumentFix fix={goal.document_fix} />}
        {needs.map((need) => (
          <Alert key={need.key ?? need.action} color={DECIDE.has(need.action ?? "") ? "orange" : "cyan"} variant="light" data-need-key={need.key}>
            <Stack gap="xs" align="flex-start">
              <Text size="sm">{need.what}</Text>
              <NeedButton need={need} planning={false} goalId={goal.id} label={goal.label ?? null} onDone={() => undefined} />
            </Stack>
          </Alert>
        ))}
        {blocking.map((f) => <FindingCard key={f.id} finding={f} />)}
        {advice.length > 0 && (
          <Details label={`${advice.length} advice`}>
            {advice.map((f) => `${f.says}${f.change ? ` ${f.asks ? "Ask the author" : "To fix it"}: ${f.change}` : ""}`).join("\n")}
          </Details>
        )}
        {settled.length > 0 && (
          <Details label={`${settled.length} settled`}>
            {settled.map((f) => f.says).join("\n")}
          </Details>
        )}
      </Stack>
    </div>
  );
}
