import { Code, Paper, Text } from "@mantine/core";
import { api } from "../../../api";
import { useData } from "../../../data";

// What the Self-healing system card sets, said in one line above the budget and the level on New goal and Change
// goal: the title, the label, the tracker and project, Muxxy's own repo, and who sees the goal. New goal shows what
// the card would set from System health's settings; Change goal, what the goal holds.
export function SelfHealingSet(props: { title: string; label: string; tracker: string; project: string; repo: string }) {
  const trackers = useData(api.trackers()).data?.trackers ?? [];
  const named = trackers.find((t) => t.scheme === props.tracker);
  const takesProject = Boolean(props.project) && Boolean(named?.goal_settings.some((s) => s.name === "project"));
  // The project by its name where the tracker lists it, as "Voltron (VL)"; by its key until then.
  const projects = useData(takesProject ? api.trackerChoiceList(props.tracker, "project") : null).data?.choices ?? [];
  const project = projects.find((c) => c.value === props.project)?.label ?? props.project;
  const place = [named?.title ?? props.tracker, project].filter(Boolean).join(", ");
  return (
    <Paper withBorder p="md" radius="md" data-testid="self-healing-sets">
      <Text size="sm">
        The card sets the rest. The goal's title is <b>{props.title}</b>. It watches the label <Code>{props.label}</Code> in <b>{place}</b>, where System health files
        its issues, and fixes them in <b>{props.repo || "Muxxy's own repo, once you register it under Repos"}</b>. Only sysadmins see it, its tasks and its costs.
      </Text>
    </Paper>
  );
}
