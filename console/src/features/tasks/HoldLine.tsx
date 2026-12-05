import type { TaskHold } from "../../api";
import { Said } from "../../components/Said";
import { holdWords } from "./hold";

// Why the scheduler holds a task, as a sentence: the words for its kind, and for a kind this table lacks the
// scheduler's reason through Said.
export function HoldLine({ held }: { held: Pick<TaskHold, "kind" | "reason" | "detail" | "restarting"> }) {
  const line = holdWords(held).line;
  return line ? <>{line}</> : <Said raw={held.reason} inline />;
}
