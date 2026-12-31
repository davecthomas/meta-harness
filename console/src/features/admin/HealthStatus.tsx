import { Text } from "@mantine/core";
import { StateLabel } from "../../components/StateLabel";
import type { HealthProblem } from "./api";
import { active, highPriority } from "./healthQuery";

const FRESHNESS = { active: "Active", watching: "Watching", expired: "Expired", unknown: "Unknown" };
const PRIORITY = { normal: "Normal priority", high: "High priority", critical: "Critical priority" };

type Status = Pick<HealthProblem, "freshness" | "applies" | "priority" | "peak_priority"> & { attention?: boolean };

// A goal names the kind beside the priority. Older Health cards only called out high priority.
export function HealthStatus({ problem, kind }: { problem: Status; kind?: string }) {
  const { freshness, priority, peak_priority } = problem;
  const urgent = highPriority(problem);
  const tone = !urgent ? "info" : freshness && !problem.attention ? "warn" : "attention";
  return (
    <>
      {priority && active(problem) && (kind || freshness || urgent) && (
        <StateLabel state={tone}>{PRIORITY[priority]}{kind && ` ${kind}`}</StateLabel>
      )}
      {freshness && <StateLabel state={freshness === "unknown" ? "warn" : "info"}>{FRESHNESS[freshness]}</StateLabel>}
      {peak_priority && <Text size="xs" c="dimmed">Peak priority: {peak_priority}</Text>}
    </>
  );
}
