import { Group, Text } from "@mantine/core";
import { dateTimeWithZone } from "../display";
import { CandidateName, candidateParts } from "../features/tasks/words";
import type { CallProvenance } from "../toolCalls";
import { CopyId } from "./TaskName";

// The model call that made a plan, a review, a post or a turn: the exact version that answered, when, and the request
// ID to look the call up by. The one place a page draws them. With no call it draws nothing, its label included.
// label: whose call it is, where a page shows two.
// pair: the harness:<profile>/<engine>:<model> that ran, whose profile is said beside the version.
export function ModelCall({ call, label, pair }: { call?: CallProvenance | null; label?: string; pair?: string | null }) {
  if (!call) return null;
  // A call that failed names no model, and still has its time and request ID.
  const name = call.model_version || call.model || (pair ? candidateParts(pair).model : "");
  return (
    <Group gap="xs" style={{ rowGap: 2 }} data-testid="model-call">
      {label && <Text size="xs" c="dimmed">{label}</Text>}
      {name && (pair ? <CandidateName pair={pair} model={name} /> : <Text size="xs" c="dimmed" ff="monospace" style={BREAKS}>{name}</Text>)}
      {name && !call.model_version && <Text size="xs" c="dimmed">Version not reported</Text>}
      {call.fell_back && <Text size="xs" c="dimmed">A fallback model answered</Text>}
      {call.at && <Text size="xs" c="dimmed">{dateTimeWithZone(call.at)}</Text>}
      {call.request_id && (
        <Text size="xs" c="dimmed" component="div" style={BREAKS}>
          Request ID{" "}
          <span style={TOGETHER}>
            <Text span inherit ff="monospace" style={BREAKS}>{call.request_id}</Text>
            <CopyId id={call.request_id} what="the request ID" />
          </span>
        </Text>
      )}
    </Group>
  );
}

// A long name or ID breaks at the edge of a narrow page.
const BREAKS = { overflowWrap: "anywhere", minWidth: 0 } as const;
// The ID and its button go to the next line together.
const TOGETHER = { display: "inline-flex", alignItems: "center", gap: 4, maxWidth: "100%", verticalAlign: "middle" } as const;
