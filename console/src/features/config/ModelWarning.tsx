import { Button, Text } from "@mantine/core";
import { ActionButton } from "../../components/ActionButton";
import { Notice } from "../../components/Notice";
import type { ModelWarning as Warning } from "./api";
import type { ModelsDraft } from "./modelsDraft";

// One thing the sysadmin should know about the models shown, with the button that fixes it. The button stages the
// version the service made with the fix applied. When the service made none, it opens the menu of the place the warning
// is about. A reader has no button: a sysadmin changes the models. onPick: what the caller does before the menu opens,
// such as closing its dialog. small: under the place it is about, not at the top of the page.
export function ModelWarning({ warning, draft, onPick, small = false }: { warning: Warning; draft: ModelsDraft; onPick?: () => void; small?: boolean }) {
  const { label, document } = warning.fix;
  return (
    <Notice
      tone="warning"
      {...(small ? { p: "xs" } : { mb: "md", "data-testid": "model-warning" })}
      action={draft.readOnly ? { none: "elsewhere" } : document ? (
        <ActionButton size="xs" variant="default" doing="Checking…" run={() => draft.change(document)}>{label}</ActionButton>
      ) : (
        <Button size="xs" variant="default" onClick={() => {
          onPick?.();
          draft.pick(warning.at);
        }}>{label}</Button>
      )}
    >
      <Text size={small ? "xs" : "sm"}>{warning.says}</Text>
    </Notice>
  );
}
