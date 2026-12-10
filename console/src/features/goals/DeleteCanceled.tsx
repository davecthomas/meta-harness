import { useState } from "react";
import { Alert, Button, Group, Text } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconTrash } from "@tabler/icons-react";
import { api } from "../../api";
import { errorText } from "../../components/ReadFailed";
import { changed } from "../../data";
import { notMovedSend } from "../../action";

const NOTICE = "deleted-goals";

// On the Goals page's Canceled list: deletes the canceled goals the person checked, then offers Undo for a while,
// so the lists a person reads hold the goals that matter. Their spend still counts on Performance.
export function DeleteCanceled({ ids, titles, onChanged }: { ids: string[]; titles: Record<string, string>; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Every list of goals reads again: this page's and the left pane's.
  const reread = () => {
    onChanged();
    void changed({ kinds: ["goal"] });
  };

  async function undo(ids: string[]) {
    notifications.hide(NOTICE);
    try {
      await notMovedSend(api.restoreGoals(ids));
      reread();
    } catch (err) {
      setError(`The goals were not brought back: ${errorText(err)}. Press Undo again.`);
    }
  }

  async function remove() {
    setBusy(true);
    setError(null);
    try {
      const { deleted, left } = await notMovedSend(api.deleteCanceledGoals(ids));
      reread();
      const kept = Object.entries(left ?? {});
      if (kept.length) setError(`${kept.length} ${kept.length === 1 ? "goal was" : "goals were"} not deleted: ${kept.map(([id, why]) => `${titles[id] ?? id}, ${why}`).join("; ")}.`);
      if (!deleted.length) return;
      notifications.show({
        id: NOTICE,
        color: "blue",
        autoClose: 10_000,
        message: (
          <Group justify="space-between" wrap="nowrap">
            <Text size="sm">Deleted {deleted.length} canceled {deleted.length === 1 ? "goal" : "goals"}.</Text>
            <Button size="compact-xs" variant="default" onClick={() => void undo(deleted)}>Undo</Button>
          </Group>
        ),
      });
    } catch (err) {
      setError(`The goals were not deleted: ${errorText(err)}. Press the button again.`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Button size="xs" variant="default" color="red" leftSection={<IconTrash size={14} />} loading={busy} disabled={!ids.length} onClick={() => void remove()}>
        Delete {ids.length} {ids.length === 1 ? "goal" : "goals"}
      </Button>
      {error && <Alert color="red" variant="light" mt="xs">{error}</Alert>}
    </>
  );
}
