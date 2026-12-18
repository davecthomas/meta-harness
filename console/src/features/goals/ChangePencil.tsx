// Created by the meta-harness in run t-54a18beba9fa:run-3 on harness:pi-lean/claude:claude-sonnet-5-5.

import { ActionIcon } from "@mantine/core";
import { Link } from "react-router-dom";
import { IconPencil } from "@tabler/icons-react";
import { changeLink, type ChangeStep } from "./changeLink";

// The pencil that opens a goal's Change goal page at one step. The caller shows it only while the goal is open.
export function ChangePencil({ goalId, step, what, field }: { goalId: string; step: ChangeStep; what: string; field?: string }) {
  return (
    <ActionIcon component={Link} to={changeLink(goalId, step, field)} variant="subtle" size="sm" aria-label={`Change ${what}`}>
      <IconPencil size={14} />
    </ActionIcon>
  );
}
