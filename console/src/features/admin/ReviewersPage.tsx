import { useEffect, useState } from "react";
import { Button, SegmentedControl, Table, Text, Tooltip } from "@mantine/core";
import { Link } from "react-router-dom";
import { api } from "../../api";
import { DataTable, Empty, ErrorAlert, PageHeader } from "../../components/ui";
import { usd } from "../../money";
import { candidateName } from "../tasks/path";
import type { ReviewerRow } from "./api";

// The reviewers set up for pull requests, and what became of the problems each one found (GET /v1/reviewers).
// A reviewer whose problems are often dismissed or never fixed costs fix runs for nothing, and this is where
// that shows. The page had no way to act on what it showed: the button opens where the reviewers are changed.

const RANGES = [
  { value: "7", label: "7 days" },
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
];

// The share of a reviewer's judged findings that were fixed: what its findings were worth.
function fixedShare(row: ReviewerRow): string {
  const judged = row.fixed + row.not_fixed + row.dismissed;
  return judged ? `${Math.round((100 * row.fixed) / judged)}%` : "Not known yet";
}

export function ReviewersPage() {
  const [days, setDays] = useState("30");
  const [rows, setRows] = useState<ReviewerRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    setRows(null);
    setError(null);
    api.reviewers(Number(days)).then((found) => setRows(found.reviewers), (err) => setError(err instanceof Error ? err.message : String(err)));
  }, [days]);
  return (
    <>
      <PageHeader
        title="Reviewers"
        description="These are the reviewers set up for pull requests, and what happened to the problems each one found."
        actions={<Button component={Link} to="/config?kind=task_policy" size="xs">Change reviewers</Button>}
      />
      <SegmentedControl mb="md" size="xs" value={days} onChange={setDays} data={RANGES} />
      <ErrorAlert error={error} />
      {rows && rows.length === 0 && <Empty>No pull request was reviewed in these days. Pick a longer time above.</Empty>}
      {rows && rows.length > 0 && (
        <DataTable head={["Reviewer", "Reviews done", "Problems found", "Fixed", "Not fixed", "Dismissed by a person", "Not checked again", "Share fixed", "Cost"]}>
          {rows.map((row) => (
            <Table.Tr key={row.reviewer} data-testid="reviewer">
              <Table.Td>
                <Tooltip label={row.reviewer}><Text size="sm">{candidateName(row.reviewer)}</Text></Tooltip>
              </Table.Td>
              <Table.Td>{row.rounds}</Table.Td>
              <Table.Td>{row.findings}</Table.Td>
              <Table.Td>{row.fixed}</Table.Td>
              <Table.Td>{row.not_fixed}</Table.Td>
              <Table.Td>{row.dismissed}</Table.Td>
              <Table.Td>{row.never_judged}</Table.Td>
              <Table.Td>{fixedShare(row)}</Table.Td>
              <Table.Td>{usd(Number(row.cost_usd))}</Table.Td>
            </Table.Tr>
          ))}
        </DataTable>
      )}
    </>
  );
}
