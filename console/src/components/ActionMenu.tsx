import { type ReactElement, type ReactNode } from "react";
import { Menu, Stack, type MenuProps } from "@mantine/core";
import { useAction, type Run } from "../action";
import { Failed } from "./Failed";

// A menu whose items send something to a service. The menu closes at the pick, so its own button shows that the
// pick is being carried out, from the pick until the page shows the result, and takes no second pick meanwhile
// (action.ts). A failure shows under the button with what to do next.
export function ActionMenu(props: Omit<MenuProps, "children"> & {
  // The menu's button, given whether a pick is being carried out.
  target: (busy: boolean) => ReactElement;
  // The items, given `pick`, which carries out an item's sends, each through `run`.
  children: (pick: (handler: (run: Run) => Promise<unknown> | unknown) => void) => ReactNode;
}) {
  const { target, children, ...menu } = props;
  const action = useAction();
  const drawn = (
    <Menu {...menu}>
      <Menu.Target>{target(action.busy)}</Menu.Target>
      <Menu.Dropdown>{children((handler) => void action.act(handler))}</Menu.Dropdown>
    </Menu>
  );
  if (!action.failed) return drawn;
  return (
    <Stack gap={4} align="flex-end">
      {drawn}
      <Failed failure={action.failed} />
    </Stack>
  );
}
