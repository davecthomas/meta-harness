// Created by Muxxy in run t-246354df5e84:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Anchor } from "@mantine/core";
import { Link } from "react-router-dom";
import { useAccess } from "../access";

// A link to one configuration kind, worded by what the viewer may do there: "Change <what>" for whoever changes the
// kind, "See <what>" for whoever only reads it, and no link for anyone else. No page checks access for these links.
export function ConfigLink({ kind, what, size = "sm" }: { kind: string; what: string; size?: "xs" | "sm" | "md" }) {
  const access = useAccess();
  const verb = access.changes(kind) ? "Change" : access.reads(kind) ? "See" : null;
  if (!verb) return null;
  return (
    <Anchor component={Link} to={`/config?kind=${encodeURIComponent(kind)}`} size={size} data-testid="config-link">
      {verb} {what}
    </Anchor>
  );
}
