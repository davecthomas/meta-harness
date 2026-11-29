import { useEffect, useState } from "react";
import { Text } from "@mantine/core";
import { api } from "../../api";
import { InlineField } from "../../components/InlineField";

// What the signed-in user's new goals start with for a tracker, where it asks a choice of each goal: the Jira
// project. Every user shares the Jira site the sysadmin set up, and each works in a project of their own. The
// project is picked from the ones the sysadmin listed. When they cannot be read, the field says why and takes
// a typed key.
export function useTrackerDefaults(): { scheme: string; title: string; setting: string; label: string; fallback: string }[] {
  const [found, setFound] = useState<{ scheme: string; title: string; setting: string; label: string; fallback: string }[]>([]);
  useEffect(() => {
    api.trackers().then(
      (answer) =>
        setFound(
          (answer.trackers ?? [])
            .filter((t) => t.configured && !t.built_in)
            .flatMap((t) => t.goal_settings.filter((s) => s.name === "project").map((s) => ({ scheme: t.scheme, title: t.title, setting: s.name, label: s.label, fallback: t.goal_defaults?.[s.name] ?? "" }))),
        ),
      () => setFound([]),
    );
  }, []);
  return found;
}

export function TrackerChoice({ scheme, setting, label, value, fallback, onCommit }: { scheme: string; setting: string; label: string; value: string | null; fallback: string; onCommit: (v: string | null) => Promise<string | null> }) {
  const [choices, setChoices] = useState<{ value: string; label: string }[] | null>(null);
  const [unread, setUnread] = useState<string | null>(null);
  useEffect(() => {
    api.trackerChoices(scheme, setting).then(setChoices, (err) => setUnread(err instanceof Error ? err.message : String(err)));
  }, [scheme, setting]);
  const empty = fallback ? `${fallback}, the default` : "None yet";
  if (choices === null) {
    return (
      <>
        <InlineField kind="text" label={label} value={value} empty={empty} showSaved onCommit={(v) => onCommit(v.trim() || null)} />
        {unread && <Text size="xs" c="orange" data-testid={`tracker-choice-unread-${scheme}`}>{unread}</Text>}
      </>
    );
  }
  const gone = value !== null && value !== "" && !choices.some((c) => c.value === value);
  const data = [...(gone ? [{ value: value as string, label: `${value} (no longer listed)` }] : []), ...choices];
  return <InlineField kind="select" label={label} value={value} data={data} clearable searchable empty={empty} placeholder="Pick one" showSaved onCommit={onCommit} />;
}
