import { Group, Text } from "@mantine/core";
import { api } from "../../api";
import { InlineField } from "../../components/InlineField";
import { ActionButton } from "../../components/ActionButton";
import { useData } from "../../data";
import { NotSent, type Run } from "../../action";

// What a field does with a value: saves it, its send through `run`. A reason it gives back is a refusal, shown
// beside the field.
type Commit = (v: string | null, run: Run) => Promise<string | null | void>;

// What the signed-in user's new goals start with for a tracker, where it asks a choice of each goal: the Jira
// project. Every user shares the Jira site the sysadmin set up, and each works in a project of their own. The
// project is picked from the ones the sysadmin listed. When they cannot be read, the field says why and takes
// a typed key.
export function useTrackerDefaults(): { scheme: string; title: string; setting: string; label: string; fallback: string }[] {
  const answer = useData(api.trackers()).data;
  return (answer?.trackers ?? [])
    .filter((t) => t.configured && !t.built_in)
    .flatMap((t) => t.goal_settings.filter((s) => s.name === "project").map((s) => ({ scheme: t.scheme, title: t.title, setting: s.name, label: s.label, fallback: t.goal_defaults?.[s.name] ?? "" })));
}

export function TrackerChoice({ scheme, setting, label, value, fallback, onCommit }: { scheme: string; setting: string; label: string; value: string | null; fallback: string; onCommit: Commit }) {
  const { data: found, error: unread } = useData(api.trackerChoiceList(scheme, setting));
  const choices = found?.choices ?? null;
  const empty = fallback ? `${fallback}, the default` : "None yet";
  if (choices === null) {
    return (
      <>
        <InlineField kind="text" label={label} value={value} empty={empty} showSaved onCommit={(v, run) => onCommit(v.trim() || null, run)} />
        {unread && <Text size="xs" c="orange" data-testid={`tracker-choice-unread-${scheme}`}>{unread}</Text>}
      </>
    );
  }
  const gone = value !== null && value !== "" && !choices.some((c) => c.value === value);
  const data = [...(gone ? [{ value: value as string, label: `${value} (no longer listed)` }] : []), ...choices];
  return <InlineField kind="select" label={label} value={value} data={data} clearable searchable empty={empty} placeholder="Pick one" showSaved onCommit={onCommit} />;
}

// Who the signed-in user is in a tracker, such as their Jira account: who their goals' issues are assigned to.
// They pick it from the project's own people. The one person with their email is suggested, and saved only
// when they press the button.
export function AccountChoice({ scheme, title, project, value, onCommit }: { scheme: string; title: string; project: string; value: string | null; onCommit: Commit }) {
  const { data: found, error: unread } = useData(project ? api.trackerChoiceList(scheme, "assignee", { project }) : null);
  const label = `${title} account`;
  if (!project) return <Text size="sm">Choose the {title} project first.</Text>;
  if (unread && !found) {
    return (
      <>
        <InlineField kind="text" label={label} value={value} empty="Not chosen" showSaved onCommit={(v, run) => onCommit(v.trim() || null, run)} />
        <Text size="xs" c="orange" data-testid={`account-unread-${scheme}`}>The list could not be read, so type your account ID exactly: {unread}</Text>
      </>
    );
  }
  if (!found) return <Text size="sm">Loading…</Text>;
  const gone = !!value && !found.choices.some((c) => c.value === value);
  const data = [...(gone ? [{ value: value as string, label: `${value} (can't be assigned issues in ${project})` }] : []), ...found.choices];
  const suggested = value ? undefined : found.choices.find((c) => c.value === found.suggested);
  return (
    <>
      <InlineField kind="select" label={label} value={value} data={data} clearable searchable empty="Not chosen" placeholder="Pick your account" showSaved onCommit={onCommit} />
      {suggested && (
        <Group gap="xs" mt={4} data-testid={`account-suggested-${scheme}`}>
          <Text size="sm">{suggested.label}</Text>
          <ActionButton size="compact-sm" variant="default" doing="Saving…" run={async (run) => {
              const refused = await onCommit(suggested.value, run);
              if (refused) throw new NotSent(refused, "");
            }}
          >Use this account</ActionButton>
        </Group>
      )}
    </>
  );
}
