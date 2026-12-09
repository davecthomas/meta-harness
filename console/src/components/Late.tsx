import { Text } from "@mantine/core";
import { DOWN_MS, useLate } from "../data";

// Above every page while the stream of changes is down: the pages still read again, on the store's one pace, so
// what a person reads is at most that old. It goes when the stream opens again.
export function Late() {
  if (!useLate()) return null;
  return (
    <Text size="xs" c="dimmed" mb="xs" role="status" data-testid="updates-late">
      Live updates are down. Pages read again every {DOWN_MS / 1000} seconds.
    </Text>
  );
}
