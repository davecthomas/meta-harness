import { useState } from "react";
import { Button, Group, Text } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconTrash } from "@tabler/icons-react";
import { described } from "../../commands";
import { GOAL } from "./goalCommands";
import { ActionButton } from "../../components/ActionButton";
import { changed } from "../../data";
import { useAction, type Run } from "../../action";
import { Notice } from "../../components/Notice";

const NOTICE = "deleted-goals";

// On the Goals page's Canceled list: deletes the canceled goals the person checked, then offers Undo for a while,
// so the lists a person reads hold the goals that matter. Their spend still counts on Performance. A failed delete
// or Undo is said beside its button, with what to do next (action.ts).
export function DeleteCanceled({ ids, titles, onChanged }: { ids: string[]; titles: Record<string, string>; onChanged: () => void }) {
  const restoring = useAction();
  // The goals the last delete kept, each with why. The delete was answered, so this is no failure.
  const [kept, setKept] = useState<string | null>(null);
  // The goals the last delete took away, which Undo brings back.
  const [deleted, setDeleted] = useState<string[]>([]);
  // Every list of goals reads again: this page's and the left pane's.
  const reread = () => {
    onChanged();
    void changed({ kinds: ["goal"] });
  };

  const restore = (goals: string[]) => async (run: Run) => {
    notifications.hide(NOTICE);
    await run(described(GOAL.restore, { goals }));
    setDeleted([]);
    reread();
  };

  const remove = async (run: Run) => {
    setKept(null);
    const answer = await run(described(GOAL.delete_canceled, { goals: ids }));
    reread();
    const left = Object.entries(answer.left ?? {});
    if (left.length) setKept(`${left.length} ${left.length === 1 ? "goal was" : "goals were"} not deleted: ${left.map(([id, why]) => `${titles[id] ?? id}, ${why}`).join("; ")}.`);
    setDeleted(answer.deleted);
    if (!answer.deleted.length) return;
    notifications.show({
      id: NOTICE,
      color: "blue",
      autoClose: 10_000,
      message: (
        <Group justify="space-between" wrap="nowrap">
          <Text size="sm">Deleted {answer.deleted.length} canceled {answer.deleted.length === 1 ? "goal" : "goals"}.</Text>
          <Button size="compact-xs" variant="default" onClick={() => void restoring.act(restore(answer.deleted))}>Undo</Button>
        </Group>
      ),
    });
  };

  return (
    <>
      <ActionButton size="xs" variant="default" color="red" leftSection={<IconTrash size={14} />} disabled={!ids.length} doing="Deleting…" run={remove}>
        Delete {ids.length} {ids.length === 1 ? "goal" : "goals"}
      </ActionButton>
      {kept && <Notice tone="error" mt="xs" action={{ none: "beside" }}>{kept}</Notice>}
      {/* The notice's Undo closes as it is pressed: while that Undo runs, and after it failed, this one stands in for it. */}
      {deleted.length > 0 && (restoring.busy || restoring.failed) && (
        <span data-testid="undo-delete">
          <ActionButton size="xs" variant="default" action={restoring} doing="Bringing them back…" run={restore(deleted)}>
            Undo the delete
          </ActionButton>
        </span>
      )}
    </>
  );
}
