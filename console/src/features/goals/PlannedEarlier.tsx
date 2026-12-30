import { ReadFailed } from "../../components/ReadFailed";
import { ScrollFold, SubTitle } from "../../components/ui";
import { useData } from "../../data";
import { api } from "../../api";
import { IssueDecisions } from "./PlanReview";

// Every issue the goal's plans before the one above decided on, the newest first, each with where it stands now. A goal
// that watches its label plans each batch of new issues on its own, so the plan above is only its last batch. Read
// only, and nothing for a goal with one plan.
export function PlannedEarlier({ goalId }: { goalId: string }) {
  const read = useData(api.goalPlannedEarlier(goalId));
  // Where each issue stands now: the read the goal's page shares.
  const progress = useData(api.goalIssuesChecked(goalId)).data?.issues;
  const issues = read.data?.issues ?? [];
  if (!issues.length) return read.error ? <ReadFailed what="what this goal planned earlier" error={read.error} more={read.more} /> : null;
  return (
    <div data-testid="planned-earlier">
      <SubTitle>Planned earlier ({issues.length})</SubTitle>
      <ScrollFold count={issues.length} what={`the ${issues.length} issues planned earlier`}>
        <IssueDecisions issues={issues} items={issues} drafts={[]} progress={progress} />
      </ScrollFold>
    </div>
  );
}
