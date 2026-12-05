import type { TaskHold } from "../../api";
import { Said } from "../../components/Said";

// Why the scheduler holds a task, as the server says it (said.py WAITS), with the scheduler's own reason under
// Details. inline: inside a sentence or a card, with no fold.
export function HoldLine({ held, inline = true }: { held: Pick<TaskHold, "reason" | "said">; inline?: boolean }) {
  return <Said served={held.said} raw={held.reason} inline={inline} />;
}
