import { Group, Stack, Text } from "@mantine/core";
import type { UserSettings } from "../../api";
import type { Run } from "../../action";
import { InlineField } from "../../components/InlineField";
import { ModelHelp } from "../config/ModelHelp";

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
      <Group gap={4} wrap="nowrap">
        <InlineField
          kind="switch"
          label="Assertive and YOLO mode"
          switchLabel="Let apps connected via MCP use Assertive and YOLO mode"
          value={mayMerge}
          showSaved
          onCommit={(on, run) => save((s) => ({ ...s, apps_may_merge: on }), run)}
        />
        <ModelHelp about="Assertive and YOLO mode">
          <Stack gap="xs">
            <Text size="sm"><b>Off:</b> apps can create Chill and Standard goals. You merge each pull request yourself.</Text>
            <Text size="sm"><b>On:</b> apps can also create and approve Assertive and YOLO goals. Muxxy merges each pull request once its checks and review pass. If a merge deploys in that repo, the code goes live.</Text>
            <Text size="sm">This applies to every app you connect via MCP.</Text>
          </Stack>
        </ModelHelp>
      </Group>
      <Text size="xs" c="dimmed">When this is on, Muxxy makes more independent decisions, such as merging pull requests for those goals.</Text>
    </Stack>
  );
}
