import { useMemo } from "react";
import { Alert, Badge, Group, Paper, Stack, Text } from "@mantine/core";
import { api, type Goal } from "../../api";
import { useData } from "../../data";
import { SectionTitle } from "../../components/ui";
import { AsWritten, Details } from "../../components/Said";
import { needsOfGoal, useNeedsYou } from "../overview/needsYou";
import { NeedButton } from "./needActions";
import type { DocumentFinding, DocumentReviewShown } from "./api";

// The needs this part draws: a review that found something that blocks, and a goal that stopped after its review.
const DOCUMENT_NEEDS = new Set(["review_document", "plan_document"]);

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
        {needs.map((need) => (
          <Alert key={need.key ?? need.action} color={need.action === "review_document" ? "orange" : "cyan"} variant="light" data-need-key={need.key}>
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
