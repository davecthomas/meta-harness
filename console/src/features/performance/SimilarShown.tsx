import { ConfigLink } from "../../components/ConfigLink";
import { Anchor, Badge, Table, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { api } from "../../api";
import { useData } from "../../data";
import { ReadFailed } from "../../components/ReadFailed";
import { SectionTitle } from "../../components/ui";
import { dateTimeWithZone, share } from "../../display";

// Each goal New goal showed as similar to one being written, with its score and what the operator said of it
// (docs/technical-design.md). It is what the cut-off is set from: where "same work" and "different" part is
// the number to use.

// What an operator said, in the page's words, and how it counts toward the cut-off.
const ANSWERS: Record<string, { label: string; color: string }> = {
  same_work: { label: "Same work", color: "teal" },
  opened: { label: "Opened it", color: "blue" },
  different: { label: "Different", color: "orange" },
  not_duplicate: { label: "Not a duplicate", color: "orange" },
  shown: { label: "No answer", color: "gray" },
};

// The rows shown before the table says how many more there are.
export const ROWS_SHOWN = 25;

export function SimilarShown() {
  const { data: found, error, more } = useData(api.similarShown());
  // A failed read says so, and never passes for a table with nothing in it.
  if (!found && error) return <ReadFailed what="the similar goals shown" error={error} more={more} />;
  // A page with nothing recorded yet says nothing: the table is for tuning, once there is something to tune by.
  if (!found || !Array.isArray(found.shown) || found.shown.length === 0) return null;
  const rows = found.shown.slice(0, ROWS_SHOWN);
  return (
    <div data-testid="similar-shown">
      <SectionTitle>Similar goals shown</SectionTitle>
      <Text size="sm" c="dimmed" mb="sm">
        When someone writes a new goal, Muxxy shows them existing goals that are at least {share(found.cutoff)} similar. This table lists each goal
        shown and what the person answered. The planning configuration holds this percentage.{" "}
        <ConfigLink kind="planning" what="the percentage" />
      </Text>
      <Table>
        <Table.Thead>
          <Table.Tr>
            <Table.Th>Goal shown</Table.Th>
            <Table.Th>Similarity</Table.Th>
            <Table.Th>Answer</Table.Th>
            <Table.Th>When</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {rows.map((row, i) => {
            const said = ANSWERS[row.answer] ?? { label: row.answer, color: "gray" };
            return (
              <Table.Tr key={`${row.goal_id}-${row.at}-${i}`}>
                <Table.Td><Anchor component={Link} to={`/goals/${row.goal_id}`} size="sm">{row.title || row.goal_id}</Anchor></Table.Td>
                <Table.Td>{row.score === null ? "" : share(row.score)}</Table.Td>
                <Table.Td><Badge variant="light" color={said.color} tt="none" radius="sm">{said.label}</Badge></Table.Td>
                <Table.Td><Text size="sm" c="dimmed">{row.at ? dateTimeWithZone(row.at) : ""}</Text></Table.Td>
              </Table.Tr>
            );
          })}
        </Table.Tbody>
      </Table>
      {found.shown.length > rows.length && <Text size="sm" c="dimmed" mt="xs">{found.shown.length - rows.length} earlier ones are not shown.</Text>}
    </div>
  );
}
