// Created by the meta-harness in run t-39e677008687:run-10 on harness:pi-lean/claude:claude-opus-5-5.

import { type ReactNode } from "react";
import { ActionIcon, Popover, Tooltip, type ActionIconProps } from "@mantine/core";
import { useMayChange } from "../access";
import { useAction, type Run } from "../action";
import { Failed } from "./Failed";

// An icon button whose click sends something to a service, for a place with no room for words, such as the
// header. From the click until the page shows the result it spins and takes no second click (action.ts). An
// icon has no room under it, so a failure opens beside it, with what to do next, until it is dismissed. On a thing
// the viewer can only read (access.ts Holds), it is not drawn.
export function ActionIconButton(props: ActionIconProps & {
  // What the button sends, each send through `run`, and what the page does with the answer.
  run: (run: Run) => Promise<unknown> | unknown;
  // The tooltip: what a click does.
  label: string;
  "aria-label": string;
  className?: string;
  children: ReactNode;
}) {
  const { run, label, children, ...icon } = props;
  const action = useAction();
  const drawn = useMayChange();
  if (!drawn) return null;
  return (
    <Popover opened={action.failed !== null} onChange={(open) => open || action.clear()} position="bottom-end" withArrow width={280}>
      <Popover.Target>
        <Tooltip label={label}>
          <ActionIcon {...icon} loading={action.busy} aria-busy={action.busy || undefined} onClick={() => void action.act(run)}>
            {children}
          </ActionIcon>
        </Tooltip>
      </Popover.Target>
      <Popover.Dropdown>{action.failed && <Failed failure={action.failed} />}</Popover.Dropdown>
    </Popover>
  );
}
