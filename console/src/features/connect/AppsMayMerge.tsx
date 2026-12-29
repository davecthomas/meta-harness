import { Stack, Text } from "@mantine/core";
import type { UserSettings } from "../../api";
import type { Run } from "../../action";
import { InlineField } from "../../components/InlineField";

// Whether the person's apps may create and approve goals that merge themselves. One setting for every app they connect,
// which the apps' tools hold (edge/connect_goals.py). Settings shows it, and so does the page where a person connects an
// app, since Assertive and YOLO do nothing from an app until it is on.
export function AppsMayMerge({ mayMerge, save }: {
  mayMerge: boolean;
  // Saves one change to the person's settings, its send through the field's `run`.
  save: (change: (s: UserSettings) => UserSettings, run: Run) => Promise<void>;
}) {
  return (
    <Stack gap={2} data-testid="apps-may-merge">
      <InlineField
        kind="switch"
        label="Goals that merge themselves"
        switchLabel="Let connected apps create and approve goals that merge themselves"
        value={mayMerge}
        showSaved
        onCommit={(on, run) => save((s) => ({ ...s, apps_may_merge: on }), run)}
      />
      <Text size="xs" c="dimmed">These are Assertive and YOLO goals. Code an app asks for can then merge, and deploy where a merge deploys, with nobody asked. Each goal still needs a budget.</Text>
    </Stack>
  );
}
