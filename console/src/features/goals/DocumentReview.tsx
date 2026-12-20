import { useMemo } from "react";
import { Alert, Anchor, Group, Stack, Text } from "@mantine/core";
import { api, type DocumentFixShown, type Goal, type ReviewShown } from "../../api";
import { drawnBy } from "./needOwners";
import { useData } from "../../data";
import { SectionTitle } from "../../components/ui";
import { AsWritten, Details } from "../../components/Said";
import { needsOfGoal, useNeedsYou } from "../overview/needsYou";
import { NeedButton } from "./needActions";
import { issueUrl } from "../trackers/refs";
import { ReviewFindings } from "../plan/ReviewFindings";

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

// The review with its fixed findings left out of its counts, when the story says what Muxxy fixed: a lone "5 fixed"
// beside the story said it twice, and less plainly.
function toldOnce(review: ReviewShown): ReviewShown {
  return review.groups ? { ...review, groups: { ...review.groups, fixed: [] } } : review;
}

// The review of a goal's document, on its page: what each review found and what Muxxy did about it, with a link to
// each fix's pull request, where Muxxy read the text, each finding that is still open, and the buttons of the needs
// this part draws. Nothing before the goal's first review.
export function DocumentReview({ goal }: { goal: Goal }) {
  const { data } = useData(api.documentReview(goal.id));
  const { items } = useNeedsYou();
  // The needs this part draws (needOwners.ts): a review that found something that blocks, and a fix of the document
  // that ended without landing. A goal that stopped after a stage has its buttons at the top of the page.
  const needs = useMemo(() => needsOfGoal(items, goal.id).filter((need) => drawnBy(need.action) === "document"), [items, goal.id]);
  const review = data?.review ?? null;
  // What each review found and what Muxxy did about it, with the fix's pull requests (document_story.py); absent
  // from an older planner, whose review line and fix line say it instead.
  const story = data?.story ?? null;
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
      {story && story.pulls.length > 0 && (
        <Group gap="md" data-testid="document-pulls">
          {story.pulls.map((pull) => <Anchor key={pull.url} size="sm" href={pull.url} target="_blank" rel="noreferrer">Open pull request #{pull.number}</Anchor>)}
        </Group>
      )}
      {review?.summary && review.started && <Details label="The reviewer's summary"><AsWritten>{review.summary}</AsWritten></Details>}
      {!story && goal.document_fix && <DocumentFix fix={goal.document_fix} />}
      {needButtons}
    </>
  );
  // What the review found is drawn as every review's is (ReviewFindings); which findings are which is the planner's.
  return (
    <div id="goal-document-review" data-testid="document-review">
      <SectionTitle>Document review</SectionTitle>
      <Stack gap="xs" mb="md">
        {review ? <ReviewFindings review={story ? toldOnce(review) : review} says={story?.says}>{around}</ReviewFindings> : around}
      </Stack>
    </div>
  );
}
