import { notifications } from "@mantine/notifications";

// Says each sentence the planner sent about what it did to an issue another goal had, as a notice that stays
// on screen across the move to the goal's page.
export function sayEach(lines: string[] | undefined): void {
  for (const line of lines ?? []) notifications.show({ color: "blue", message: line, autoClose: 10_000 });
}
