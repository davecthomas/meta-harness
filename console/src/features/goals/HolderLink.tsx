import { Anchor, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { holderName, isSystemHolder } from "./holder";

// The goal that holds an issue, as a link to its page: by its title when the page knows it, else by its id. A
// System health goal the reader may not see is named in words, with no link (holder.ts). Every place that names
// the goal holding an issue draws it with this.
export function HolderLink({ id, title, size = "sm" }: { id: string; title?: string | null; size?: "xs" | "sm" }) {
  // The planner names another person's goal as "": it is named in words, with no link.
  if (id === "") return <Text span size={size}>another person's goal</Text>;
  if (isSystemHolder(id)) return <Text span size={size}>{holderName(id)}</Text>;
  return (
    <Anchor component={Link} to={`/goals/${id}`} size={size} ff={title ? undefined : "monospace"}>
      {title || id}
    </Anchor>
  );
}
