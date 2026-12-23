import { Link } from "react-router-dom";
import { Anchor, Text } from "@mantine/core";
import type { VmMemory } from "../../api";
import { counted, gigabytes, number } from "../../display";

// How much of the memory kept for a run its runs used, in one line, and where a sandbox's limit is set.

export function ScaleMemory({ memory, days }: { memory: VmMemory; days: number }) {
  if (!memory.runs || memory.most_bytes === null) return <Text data-testid="scale-memory">No run's memory is recorded yet.</Text>;
  const reached = memory.at_limit === 0 ? "None reached its limit." : memory.at_limit === 1 ? "1 reached its limit." : `${number(memory.at_limit)} reached their limit.`;
  return (
    <Text data-testid="scale-memory">
      A run used at most {gigabytes(memory.most_bytes)} of the {gigabytes(memory.kept_bytes)} kept for it, in {counted(memory.runs, "run")} over {counted(days, "day")}. {reached}{" "}
      Set the limit in <Anchor component={Link} to="/config?kind=profiles">Configuration, Harness profiles</Anchor>.
    </Text>
  );
}
