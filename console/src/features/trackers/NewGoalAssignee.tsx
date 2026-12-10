import { useRef } from "react";
import { Anchor, Stack, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { api, type TrackerChoices } from "../../api";
import { useData } from "../../data";
import { ChoiceField } from "./GoalTrackerFields";

// Who a goal's issues are assigned to. It starts as the signed-in user, when the tracker's own list for this
// project or these repos has them, and they can pick someone else or empty it. Emptied, the goal's owner gets
// the issues. A new list (another project, other repos) starts it again, so it never keeps a person of the old
// one.
export function NewGoalAssignee(props: {
  scheme: string;
  title: string;
  label: string;
  help: string;
  value: string;
  onChange: (value: string) => void;
  scope: Record<string, string>;
  waiting?: string;
}) {
  const scope = JSON.stringify(props.scope);
  // The same read the field makes: shared, so asked once.
  const found = useData(props.waiting ? null : api.trackerChoiceList(props.scheme, "assignee", props.scope)).data;
  // As they are now, for an answer that comes after a render it was not asked in.
  const now = useRef(props);
  now.current = props;
  // The list the person emptied the field of. Another list (project, repos) starts it again.
  const emptied = useRef<string | null>(null);
  const list = `${props.scheme}:${scope}`;

  function loaded(answer: TrackerChoices) {
    const listed = (value: string) => answer.choices.some((c) => c.value === value);
    const value = now.current.value.trim();
    if (value ? listed(value) : emptied.current === list) return;
    const mine = answer.mine && listed(answer.mine) ? answer.mine : "";
    if (mine !== value) now.current.onChange(mine);
  }
  const mine = found?.mine ?? "";
  const unlisted = found !== null && !!mine && !found.choices.some((c) => c.value === mine);
  return (
    <Stack gap={4}>
      <ChoiceField
        scheme={props.scheme}
        name="assignee"
        label={props.label}
        help={props.help}
        required={false}
        value={props.value}
        onChange={(value) => {
          emptied.current = value ? null : list;
          props.onChange(value);
        }}
        scope={props.scope}
        waiting={props.waiting}
        onLoaded={loaded}
      />
      {found !== null && !mine && (
        <Text size="sm" data-testid="assignee-not-set">
          <Anchor component={Link} to="/settings">{props.scheme === "github" ? "Connect GitHub" : `Choose your ${props.title} account`}</Anchor> in Settings to start here as yourself.
        </Text>
      )}
      {unlisted && !props.value && (
        <Text size="sm" c="orange" data-testid="assignee-not-listed">
          This is empty because {props.title} can't assign you issues {props.scope.project ? `in ${props.scope.project}` : "in every repo of this goal"}. Pick someone else, or ask for access there.
        </Text>
      )}
    </Stack>
  );
}
