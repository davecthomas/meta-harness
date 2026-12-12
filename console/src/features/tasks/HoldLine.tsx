import type { TaskHold } from "../../api";
import { Said } from "../../components/Said";

// Why the scheduler holds a task, as the server says it (said.py WAITS), with the scheduler's own reason under
// Details. inline: inside a sentence or a card, with no fold. lines: the most lines its words take on a short line;
// Said cuts them and keeps the button to the reason after them.
export function HoldLine({ held, inline = true, lines }: { held: Pick<TaskHold, "reason" | "said">; inline?: boolean; lines?: number }) {
  return <Said served={held.said} raw={held.reason} inline={inline} lines={lines} />;
}
