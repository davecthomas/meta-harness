import { useState } from "react";
import { Button, SegmentedControl, Table, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { api } from "../../api";
import { DataTable, Empty, ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { Refreshing } from "../../components/Refreshing";
import { modelName, money, share } from "../../display";
import type { ReviewerRow } from "./api";
import { useData } from "../../data";
import { useAccess } from "../../access";

// The reviewers set up for pull requests, and what became of the problems each one found (GET /v1/reviewers).
// A reviewer whose problems are often dismissed or never fixed costs fix runs for nothing, and this is where
// that shows. The page had no way to act on what it showed: the button opens where the reviewers are changed.

// When a review first judged the problems of the review before it (finding_resolved events).
const RECORDED_SINCE = "November 24, 2026";

const RANGES = [
  { value: "7", label: "7 days" },
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
];

// The counts a reviewer's row holds.
const COUNTS = ["rounds", "findings", "fixed", "not_fixed", "dismissed", "never_judged"] as const;

// One row for each review model, by its name alone (display.ts modelName), in the order the service lists them. The
// service keeps a row for each set of settings a model ran on, which only Configuration shows, so a model that ran on
// two has its counts and its cost added up.
export function byModel(rows: ReviewerRow[]): ReviewerRow[] {
  const found = new Map<string, ReviewerRow>();
  for (const row of rows) {
    const name = modelName(row.reviewer);
    const held = found.get(name);
    if (!held) found.set(name, { ...row, reviewer: name });
    else {
      for (const count of COUNTS) held[count] += row[count];
      held.cost_usd = String(Number(held.cost_usd) + Number(row.cost_usd));
    }
  }
  return [...found.values()];
}

// The share of a reviewer's judged findings that were fixed: what its findings were worth.
function fixedShare(row: ReviewerRow): string {
  const judged = row.fixed + row.not_fixed + row.dismissed;
  return judged ? share(row.fixed / judged) : "Not known yet";
}

export function ReviewersPage() {
  usePageTitle("Reviewer findings");
  const [days, setDays] = useState("30");
  const { data: found, error, refreshing } = useData(api.reviewers(Number(days)), { keep: true });
  const rows = found ? byModel(found.reviewers) : null;
  // The reviewers are set in the task policy: its link is for whoever changes that kind (a sysadmin).
  const setsReviewers = useAccess().changes("task_policy");
  return (
    <>
      <PageHeader
        title="Reviewer findings"
        actions={
          <>
            <Refreshing on={refreshing} />
            {setsReviewers && <Button component={Link} to="/config?kind=task_policy" size="xs">Change reviewers</Button>}
          </>
        }
      />
      <SegmentedControl mb="md" size="xs" value={days} onChange={setDays} data={RANGES} />
      {rows && rows.length > 0 && rows.every((row) => row.fixed + row.not_fixed + row.dismissed === 0) && (
        // Every problem reads "not checked again" when the reviews are from before outcomes were kept, which
        // looked like a fault in the reviewers. The table says why.
        <Text size="sm" c="dimmed" mb="sm" data-testid="reviewers-no-outcomes">
          Muxxy began recording whether each problem was fixed on {RECORDED_SINCE}. In these days it recorded no problem as fixed or not fixed, so every problem shows as not checked again.
        </Text>
      )}
      <ErrorAlert error={error} />
      {rows && rows.length === 0 && <Empty>No pull request was reviewed in these days. Pick a longer time above.</Empty>}
      {rows && rows.length > 0 && (
        <DataTable head={["Reviewer", "Reviews done", "Problems found", "Fixed", "Not fixed", "Dismissed by a person", "Not checked again", "Share fixed", "Cost"]}>
          {rows.map((row) => (
            <Table.Tr key={row.reviewer} data-testid="reviewer">
              <Table.Td>
                <Text size="sm">{row.reviewer}</Text>
              </Table.Td>
              <Table.Td>{row.rounds}</Table.Td>
              <Table.Td>{row.findings}</Table.Td>
              <Table.Td>{row.fixed}</Table.Td>
              <Table.Td>{row.not_fixed}</Table.Td>
              <Table.Td>{row.dismissed}</Table.Td>
              <Table.Td>{row.never_judged}</Table.Td>
              <Table.Td>{fixedShare(row)}</Table.Td>
              <Table.Td>{money(Number(row.cost_usd))}</Table.Td>
            </Table.Tr>
          ))}
        </DataTable>
      )}
    </>
  );
}
