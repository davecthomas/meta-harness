import { useMemo } from "react";
import { Alert, Anchor, Group, Stack, Text } from "@mantine/core";
import { api, type DocumentFixShown, type Goal } from "../../api";
import { useData } from "../../data";
import { SectionTitle } from "../../components/ui";
import { AsWritten, Details } from "../../components/Said";
import { needsOfGoal, useNeedsYou } from "../overview/needsYou";
import { NeedButton } from "./needActions";
import { issueUrl } from "../trackers/refs";
import { ReviewFindings } from "../plan/ReviewFindings";

// The needs this part draws: a review that found something that blocks, a goal that stopped after its review or its
// improvement, and a fix of the document that ended without landing.
const DOCUMENT_NEEDS = new Set(["review_document", "improve_document", "improve_again", "plan_document"]);
// The needs that wait on a decision about the document, drawn in orange; the others are a next stage's button.
const DECIDE = new Set(["review_document", "improve_again"]);

// What each button of a review that blocks does, in the order the buttons stand (the server's words: said.review_buttons).
const BUTTON_LINES: ["improve" | "review" | "accept", string][] = [["improve", "Improve the document"], ["review", "Review again"], ["accept", "Accept as it is"]];

// The newest fix of the document: where it stands, in the planner's words (said.fix_line), with its pull request or
// its issue. Nothing for a fix that ended: its need says why, beside its buttons.
function DocumentFix({ fix }: { fix: DocumentFixShown }) {
  if (!fix.says) return null;
  const link = fix.pr_url ?? issueUrl(fix.ref ?? "");
  return (
    <Group gap="xs" data-testid="document-fix">
      <Text size="sm">{fix.says}</Text>
      {link && <Anchor size="sm" href={link} target="_blank" rel="noreferrer">{fix.pr_url ? "Open the pull request" : "Open the issue"}</Anchor>}
    </Group>
  );
}

// The review of a goal's document, on its page: what the review found, where Muxxy read the text, each finding that
// is still open, and the buttons the goal's needs serve for it. Nothing before the goal's first review.
export function DocumentReview({ goal }: { goal: Goal }) {
  const { data } = useData(api.documentReview(goal.id));
  const { items } = useNeedsYou();
  const needs = useMemo(() => needsOfGoal(items, goal.id).filter((need) => DOCUMENT_NEEDS.has(need.action ?? "")), [items, goal.id]);
  const review = data?.review ?? null;
  if (!review && !needs.length) return null;
  const needButtons = needs.map((need) => (
    <Alert key={need.key ?? need.action} color={DECIDE.has(need.action ?? "") ? "orange" : "cyan"} variant="light" data-need-key={need.key}>
      <Stack gap="xs" align="flex-start">
        <Text size="sm">{need.what}</Text>
        {need.buttons && (
          <Stack gap={2} data-testid="button-lines">
            {BUTTON_LINES.filter(([key]) => need.buttons?.[key]).map(([key, label]) => (
              <Text key={key} size="xs" c="dimmed"><Text span fw={600}>{label}</Text>: {need.buttons?.[key]}</Text>
            ))}
          </Stack>
        )}
        <NeedButton need={need} planning={false} goalId={goal.id} label={goal.label ?? null} onDone={() => undefined} />
      </Stack>
    </Alert>
  ));
  const around = (
    <>
      {review?.read_from && (
        <Text size="xs" c="dimmed">
          Read from {review.read_from}
          {review.shown_chars ? `. The document is longer than a review can read, so the review read only its first ${review.shown_chars.toLocaleString("en-US")} characters.` : ""}
        </Text>
      )}
      {review?.summary && review.started && <Details label="The reviewer's summary"><AsWritten>{review.summary}</AsWritten></Details>}
      {goal.document_fix && <DocumentFix fix={goal.document_fix} />}
      {needButtons}
    </>
  );
  // What the review found is drawn as every review's is (ReviewFindings); which findings are which is the planner's.
  return (
    <div id="goal-document-review" data-testid="document-review">
      <SectionTitle>Document review</SectionTitle>
      <Stack gap="xs" mb="md">
        {review ? <ReviewFindings review={review}>{around}</ReviewFindings> : around}
      </Stack>
    </div>
  );
}
