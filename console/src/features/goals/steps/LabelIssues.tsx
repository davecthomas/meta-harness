import { Anchor, Table, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { goalTitle, api } from "../../../api";
import { DataTable, IssueLink } from "../../../components/ui";
import { useData } from "../../../data";
import { holderName, isSystemHolder } from "../holder";
import type { LabeledIssue } from "./useGoalForm";

const SHOWN = 8;

// What the goal's label brings in: its open issues in the goal's repos, key first. Issues another goal holds
// follow, dimmed, with that goal named, since this goal will not get them.
export function LabelIssues({ label, issues }: { label: string; issues: LabeledIssue[] | null }) {
  const goals = useData(api.openGoals());
  if (!label.trim() || issues === null) return null;
  const free = issues.filter((i) => !i.held_by);
  const held = issues.filter((i) => i.held_by);
  // The label field already says no open issue has it; this says only what then happens.
  if (!issues.length) return <Text size="sm" c="dimmed">Issues given this label later join the goal.</Text>;
  const names = new Map((goals.data?.items ?? []).map((g) => [g.id, goalTitle(g)]));
  const holder = (id: string) => {
    if (isSystemHolder(id)) return holderName(id);
    const name = names.get(id);
    return name ? <Anchor component={Link} to={`/goals/${id}`} size="sm">{name}</Anchor> : <Anchor component={Link} to={`/goals/${id}`} size="sm" ff="monospace">{id}</Anchor>;
  };
  return (
    <div data-testid="label-issues">
      <DataTable head={["Issue", "Title", held.length ? "Already in" : ""]} minWidth={400}>
        {free.slice(0, SHOWN).map((i) => (
          <Table.Tr key={i.ref}>
            <Table.Td><IssueLink issueRef={i.ref} mono /></Table.Td>
            <Table.Td><Text size="sm">{i.title}</Text></Table.Td>
            <Table.Td />
          </Table.Tr>
        ))}
        {held.map((i) => (
          <Table.Tr key={i.ref} opacity={0.55} data-testid="label-issue-held">
            <Table.Td><IssueLink issueRef={i.ref} mono /></Table.Td>
            <Table.Td><Text size="sm">{i.title}</Text></Table.Td>
            <Table.Td>{holder(i.held_by ?? "")}</Table.Td>
          </Table.Tr>
        ))}
      </DataTable>
      {free.length > SHOWN && <Text size="xs" c="dimmed">and {free.length - SHOWN} more</Text>}
    </div>
  );
}
