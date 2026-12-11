import { Anchor, Stack, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { api } from "../../api";
import { useData, useFirst } from "../../data";
import { ChoiceField } from "./GoalTrackerFields";

// Who a goal's issues are assigned to. It starts as the signed-in user, when the tracker's own list for this
// project or these repos has them, and they can pick someone else or empty it. Emptied, the goal's owner gets
// the issues. A new list (another project, other repos) starts it again, so it never keeps a person of the old
// one. A later read of the same list keeps what the person entered: the field marks a person the list lacks.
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
  // Each list's first answer starts the field: a person the list has stays, and anyone else gives way to the user.
  const entered = useFirst(
    found,
    (answer) => {
      const listed = (value: string) => answer.choices.some((c) => c.value === value);
      const value = props.value.trim();
      if (value && listed(value)) return;
      const mine = answer.mine && listed(answer.mine) ? answer.mine : "";
      if (mine !== value) props.onChange(mine);
    },
    `${props.scheme}:${scope}`,
  );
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
          entered();
          props.onChange(value);
        }}
        scope={props.scope}
        waiting={props.waiting}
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
