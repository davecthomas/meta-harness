import { LOCKED_SENTENCE } from "./steps/locked";
import { Button, Group, Stack, Text, TextInput } from "@mantine/core";
import { Link } from "react-router-dom";
import { IconSparkles } from "@tabler/icons-react";
import { ChangePencil } from "./ChangePencil";
import { changeLink, type ChangeStep } from "./changeLink";
import { valuesOf } from "./steps/useGoalForm";
import { api, goalTitle, type Goal } from "../../api";
import { OWN, trackerTitle } from "../trackers/refs";
import { InlineEdit, InlineSwitch } from "./InlineEdit";
import { READS_AGAIN, useData } from "../../data";
import { openText } from "../../components/ReadFailed";

// Each field an operator set on a goal, edited where the goal page shows it. A save sends only that field.
export interface FieldProps {
  // picked: an operator picked the issue by ref, rather than the goal's label sweeping it in.
  goal: Goal & { issues?: { ref: string; picked?: boolean }[] };
  // A met or canceled goal shows its fields read-only until it is reopened.
  readOnly: boolean;
  save: (fields: Partial<Goal>) => Promise<unknown>;
}

const sameText = (a: string, b: string) => a.trim() === b.trim();

export function TitleField({ goal, readOnly, save }: FieldProps) {
  return (
    <InlineEdit<string>
      label="title"
      heading
      readOnly={readOnly}
      value={goal.title ?? ""}
      display={goalTitle(goal)}
      same={sameText}
      check={(v) => (v.trim() ? null : "Give the goal a title.")}
      save={(v) => save({ title: v.trim() })}
      input={({ value, onChange, invalid }) => (
        <TextInput aria-label="Title" size="md" maxLength={80} value={value} error={invalid} onChange={(e) => onChange(e.currentTarget.value)} />
      )}
    />
  );
}

// The step of the Change goal page that holds the description: step 3 for a goal described in words, else step 4.
export function descriptionStep(goal: Goal): ChangeStep {
  const source = valuesOf(goal).source;
  return source === "describe" || source === "pull_request" ? 3 : 4;
}

// The description, read-only. Its pencil opens Change goal at the step that holds it, so a new description plans
// the goal again like any other change. An ended goal has no pencil.
export function DescriptionField({ goal, readOnly }: Pick<FieldProps, "goal" | "readOnly">) {
  return (
    <Group gap="xs" wrap="nowrap" align="flex-start" justify="space-between">
      <Text size="sm" style={{ whiteSpace: "pre-wrap", minWidth: 0 }}>{goal.statement}</Text>
      {/* A pull request goal plans nothing, so its words are not changed by planning again. */}
      {!readOnly && !goal.pull_request && <ChangePencil goalId={goal.id} step={descriptionStep(goal)} what="description" />}
    </Group>
  );
}

// Improve with AI on the goal's page: it opens Change goal at the description's step, where the rewrite is saved
// with the rest of the change. An ended goal has none.
export function ImproveLink({ goal }: { goal: Goal }) {
  return (
    <Button component={Link} to={changeLink(goal.id, descriptionStep(goal))} size="compact-sm" variant="light" leftSection={<IconSparkles size={14} />} style={{ alignSelf: "flex-start" }}>
      Improve with AI
    </Button>
  );
}

// Who the goal's issues are assigned to: its tracker setting `assignee`, picked on the New goal form from the
// tracker's people and fixed then. The person is named as the tracker lists them, and one the tracker no longer
// lists is marked, since its issues then stay unassigned.
export function AssigneeField({ goal }: { goal: FieldProps["goal"] }) {
  const scheme = goal.tracker ?? "github";
  const named = (goal.tracker_settings?.assignee ?? "").trim();
  const project = (goal.tracker_settings?.project ?? "").trim();
  const repos = goal.repos.join(",");
  const read = useData(named ? api.trackerChoiceList(scheme, "assignee", { ...(project ? { project } : {}), ...(repos ? { repos } : {}) }) : null);
  const people = read.data?.choices ?? null;
  const error = read.error;
  if (!named) {
    return <Text size="sm">{scheme === "github" ? "The goal's owner, once they connect GitHub." : scheme === OWN ? "The goal's owner." : `The goal's owner, once they choose their ${trackerTitle(scheme)} account in Settings.`}</Text>;
  }
  const found = people?.find((p) => p.value === named);
  return (
    <Stack gap={0} data-testid="goal-assignee">
      <Text size="sm">{found ? found.label : named}</Text>
      {error && <Text size="xs" c="orange">The tracker's people could not be read: {openText(error)}. The assignee shows as saved. {READS_AGAIN}</Text>}
      {people !== null && !found && (
        <Text size="xs" c="orange">
          {named} is not one of the people the tracker can assign now, so the goal's issues stay unassigned. Add them to the tracker, or start a new goal that names another assignee.
        </Text>
      )}
      <Text size="sm" c="dimmed">{LOCKED_SENTENCE}</Text>
    </Stack>
  );
}

// The issue a Jira goal's plan's issues are created under: its tracker setting `parent`, picked on the New goal
// form from the project's open epics and fixed then. It is named as the tracker lists it. One the tracker no
// longer lists is marked, since Jira may refuse it: each issue is then created without it, and the goal says so.
export function ParentField({ goal }: { goal: FieldProps["goal"] }) {
  const scheme = goal.tracker ?? "github";
  const named = (goal.tracker_settings?.parent ?? "").trim();
  const project = (goal.tracker_settings?.project ?? "").trim();
  const read = useData(named && project ? api.trackerChoiceList(scheme, "parent", { project }) : null);
  const epics = read.data?.choices ?? null;
  const error = read.error;
  if (!named) {
    return <Text size="sm">None: the issues its plan creates have no parent.</Text>;
  }
  const found = epics?.find((e) => e.value === named);
  return (
    <Stack gap={0} data-testid="goal-parent">
      <Text size="sm">{found ? found.label : named.replace(/^jira:/, "")}</Text>
      {error && <Text size="xs" c="orange">The project's epics could not be read: {openText(error)}. The parent shows as saved. {READS_AGAIN}</Text>}
      {epics !== null && !found && (
        <Text size="xs" c="orange">
          {named} is not one of the project's open epics now, so Jira may refuse it as a parent. Muxxy then creates the issue without a parent, and the goal says which. Reopen the epic, or set each issue's parent in Jira.
        </Text>
      )}
      <Text size="sm" c="dimmed">The issues its plan creates go under it. {LOCKED_SENTENCE}</Text>
    </Stack>
  );
}

export function AutoMergeEdit({ goal, readOnly, save }: FieldProps) {
  return (
    <InlineSwitch
      label="Auto-merge"
      checked={goal.auto_merge}
      onText="On"
      offText="Off: you merge pull requests yourself"
      readOnly={readOnly}
      save={(on) => save({ auto_merge: on })}
    />
  );
}
