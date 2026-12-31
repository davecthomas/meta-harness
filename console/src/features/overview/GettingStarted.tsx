import { Link } from "react-router-dom";
import { Anchor, Button, Group, Paper, Stack, Text, ThemeIcon } from "@mantine/core";
import { IconCheck } from "@tabler/icons-react";
import { api } from "../../api";
import { useData } from "../../data";
import { useAccess } from "../../access";
import { SectionTitle } from "../../components/ui";
import { SetupReminder } from "../setup/Reminder";

// What a new deployment needs before any work runs, in order, each step ticked once it is done and linking to
// where it is done. A sysadmin sees the deployment's steps and their own. It shows on the Overview until every step is done, then never again. Nothing else in the
// console says the order: a goal needs a repository, a repository needs the GitHub App, and an issue needs
// the goal's label.

interface Step {
  key: string;
  done: boolean;
  title: string;
  // What to do, and why it comes here in the order.
  says: string;
  to: string;
  button: string;
}

export function GettingStarted() {
  // A user has their own setup, a step at a time (features/setup). This list is for whoever reads the deployment's
  // steps (the access table's getting_started area): the sysadmin.
  return useAccess().reads("getting_started") ? <DeploymentSteps /> : <SetupReminder />;
}

function DeploymentSteps() {
  // Read only to decide whether to show: a failure leaves the checklist out, since each page it would link to
  // says for itself what is missing.
  const repos = useData(api.repos());
  const trackers = useData(api.trackers());
  const goals = useData(api.goals([], 0, 1));
  const tasks = useData(api.tasks({}, 0, 1));
  // The user's own connection and keys: a deployment without either feature has no step for it, and one that
  // cannot be read leaves its step out.
  const connection = useData(api.githubConnection());
  const keyList = useData(api.modelKeys());
  const settled = [connection, keyList].every((read) => read.data || read.error);
  if (!repos.data || !trackers.data || !goals.data || !tasks.data || !settled) return null;
  const github = connection.data;
  const keys = keyList.data;
  const own: Step[] = [
    ...(github?.enabled
      ? [{
          key: "github",
          done: !!github.connected,
          title: "Connect GitHub",
          says: "Your goals can then work in every repo you can push to. Muxxy works there as you.",
          to: "/settings",
          button: "Open Settings",
        }]
      : []),
    ...(keys?.enabled
      ? [{
          key: "key",
          done: !!keys.deployment_keys || (keys.keys ?? []).some((k) => k.set),
          title: "Add a model key",
          says: "Your keys pay for the model calls made for your work. A goal cannot start without one.",
          to: "/settings",
          button: "Open Settings",
        }]
      : []),
  ];
  const listed = trackers.data;
  const tracker = listed.trackers.find((t) => t.scheme === listed.default);
  const signedIn = !!tracker?.configured && tracker.signed_in;
  const steps: Step[] = [
    {
      key: "repo",
      done: repos.data.length > 0,
      title: "Add a repository",
      says: "Add each repository your goals will change. You choose from the repositories the GitHub App is installed on.",
      to: "/config?kind=repos",
      button: "Add a repository",
    },
    {
      key: "tracker",
      done: signedIn,
      title: `Check the issue tracker${tracker ? `: ${tracker.title}` : ""}`,
      says: tracker && !signedIn
        ? `${tracker.title} is the default for new goals and its sign-in is missing. Set it up, or make another tracker the default.`
        : "Muxxy reads a goal's issues from an issue tracker. GitHub Issues works with no setup. Jira needs its site address and a sign-in.",
      to: "/config?kind=trackers",
      button: "Open issue trackers",
    },
    ...own,
    {
      key: "goal",
      done: (goals.data.total ?? 0) > 0,
      title: "Create a goal",
      says: "Start from existing issues, which you pick one by one or by label. Or start from a document. Muxxy reviews it, fixes it when the review asks, plans it into tasks and builds them.",
      to: "/goals/new",
      button: "New goal",
    },
    {
      key: "issue",
      done: (tasks.data.total ?? 0) > 0,
      title: "Give it an issue",
      says: "Put the goal's label on an open issue, or pick issues on the goal's page. Each becomes a task: an agent works on it and opens a pull request.",
      to: "/goals",
      button: "Open goals",
    },
  ];

  if (steps.every((s) => s.done)) return null;
  const next = steps.find((s) => !s.done)!;
  return (
    <Paper p="lg" mb="lg" data-testid="getting-started" style={{ borderColor: "var(--mantine-primary-color-filled)" }}>
      <SectionTitle>Getting started</SectionTitle>
      <Text size="sm" c="dimmed" mb="md">
        {steps.filter((s) => s.done).length} of {steps.length} done. Do these in order. Nothing runs until they are all done.
      </Text>
      <Stack gap="md">
        {steps.map((step, i) => (
          <Group key={step.key} align="flex-start" wrap="nowrap" gap="sm" data-testid={`step-${step.key}`} data-done={step.done}>
            <ThemeIcon radius="xl" role="img" size={26} color={step.done ? "teal" : step === next ? "indigo" : "gray"} variant={step.done ? "filled" : "light"} aria-label={step.done ? "Done" : `Step ${i + 1}`}>
              {step.done ? <IconCheck size={15} /> : <Text size="xs" fw={700}>{i + 1}</Text>}
            </ThemeIcon>
            <Stack gap={2} style={{ flex: 1, minWidth: 0 }}>
              <Text size="sm" fw={600} td={step.done ? "line-through" : undefined} c={step.done ? "dimmed" : undefined}>{step.title}</Text>
              {!step.done && <Text size="sm" c="dimmed">{step.says}</Text>}
              {!step.done && step === next && (
                <div><Button component={Link} to={step.to} size="xs" mt={4}>{step.button}</Button></div>
              )}
              {!step.done && step !== next && <Anchor component={Link} to={step.to} size="xs">{step.button}</Anchor>}
            </Stack>
          </Group>
        ))}
      </Stack>
    </Paper>
  );
}
