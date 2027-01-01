import { Anchor, Stack, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { refLabel, type Task } from "../../api";
import { IssueLink } from "../../components/ui";
import { taskName } from "../../components/TaskName";
import type { LaneRun } from "./api";
import { issuePage } from "./taskAddress";
import type { IssuePage } from "./useIssuePage";

// The planning run a page is about when it is no one issue's: a run that was given several issues, or none. Null on an
// issue's page and on any other task's.
export function runShown(page: IssuePage): LaneRun | null {
  if (page.build || page.issue) return null;
  return page.runs.find((run) => run.kind === "plan") ?? page.runs[0] ?? null;
}

// An issue's title, or its key until its title is read.
const issueName = (issue: { ref: string; title: string | null }): string => issue.title || refLabel(issue.ref);

// What a task's page is called: its build's name, or the issue's title while the issue has no build. A planning run
// with no one issue is called after what it plans. task: the one the page shows. goal: its goal's name, once read.
export function pageName(page: IssuePage, task: Task, goal: string | null): string {
  if (!page.build && page.issue) return issueName(page.issue);
  const run = runShown(page);
  if (run?.given.length) return `Plan for ${run.given.length} issues`;
  return run && goal ? `Plan for ${goal}` : taskName(task);
}

// Links a planning run's page to the page of each issue it was given, or of each one its approved plan created when it
// was given none. at: the run the address names.
export function PlannedIssues({ run, at }: { run: LaneRun; at: string }) {
  const issues = run.given.length ? run.given : run.created;
  if (!issues.length) return null;
  return (
    <Stack gap={2} data-testid="planned-issues">
      {issues.map((issue) => (
        <Text key={issue.ref} size="sm" component="div">
          <Anchor component={Link} to={issuePage(at, issue.ref)} size="sm">{issueName(issue)}</Anchor> <IssueLink issueRef={issue.ref} mono />
        </Text>
      ))}
    </Stack>
  );
}
