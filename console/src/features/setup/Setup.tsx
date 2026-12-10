import { useEffect, useState, type ReactNode } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { Button, Center, Grid, Group, Loader, Paper, Stack, Text, ThemeIcon, Title, UnstyledButton } from "@mantine/core";
import { IconArrowLeft, IconArrowRight, IconCheck } from "@tabler/icons-react";
import { api, type UserSettings } from "../../api";
import { errorText, ReadFailed } from "../../components/ReadFailed";
import { ErrorAlert, usePageTitle } from "../../components/ui";
import { ConnectButton } from "../github/GitHubConnect";
import { RepoPick } from "../goals/RepoPick";
import { ModelKeysSection } from "../keys/ModelKeys";
import { AccountChoice, TrackerChoice } from "../settings/TrackerDefaults";
import { finishLater, useSetup, type Place, type Setup as Found, type SetupStep, type StepKey } from "./state";
import { notMoved } from "../../client";
import { notMovedSend } from "../../action";

// What a goal can start from, each with the New goal address that has it chosen.
export const STARTS = [
  { key: "label", title: "A label", says: "Muxxy works on the open issues with that label.", to: "/goals/new?from=issues&step=2" },
  { key: "epic", title: "An epic", says: "Pick an epic. A planner splits it into tasks.", to: "/goals/new?from=spec&step=2&spec=issue" },
  { key: "spec", title: "A spec", says: "Upload a document or pick one from a repo. A planner splits it into tasks.", to: "/goals/new?from=spec&step=2&spec=repo" },
  { key: "prompt", title: "A prompt", says: "Say what you want built or fixed. A planner splits it into tasks.", to: "/goals/new?from=describe&step=2" },
] as const;

function Heading({ children }: { children: string }) {
  return <Title order={2} fz="xl" mb="md">{children}</Title>;
}

function GitHubStep({ found }: { found: Found }) {
  const github = found.github!;
  return (
    <>
      <Heading>Connect GitHub</Heading>
      <Text mb="md">Muxxy works as you, in the repositories you can push to.</Text>
      {github.connected ? (
        <Text fw={600}>Connected as {github.login}</Text>
      ) : (
        <ConnectButton label={github.state === "broken" ? "Reconnect GitHub" : "Connect GitHub"} />
      )}
    </>
  );
}

function names(list: string[]): string {
  return list.length < 2 ? list.join("") : `${list.slice(0, -1).join(", ")} and ${list[list.length - 1]}`;
}

function KeyStep({ found, onChanged }: { found: Found; onChanged: () => void }) {
  const needed = found.keys!.keys.filter((key) => key.needed).map((key) => key.name);
  return (
    <>
      <Heading>Add your model keys</Heading>
      {found.keys!.deployment_keys ? (
        <Text mb="md">Your work uses the deployment's keys, so this step is done.</Text>
      ) : (
        <Text mb="md">{needed.length ? `Add a key for ${names(needed)}. Your keys pay for your work${needed.length > 1 ? ", and Muxxy's models need one from each" : ""}.` : "Add a key. Your keys pay for your work."}</Text>
      )}
      <ModelKeysSection embedded onChanged={onChanged} />
    </>
  );
}

// The repositories, and the Jira project and account, a new goal starts with. Each change saves at once.
function WorkspaceStep({ found, place, onChanged }: { found: Found; place: Place | null; onChanged: () => Promise<void> }) {
  const [offered, setOffered] = useState<string[] | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const planner = found.settings.planner;
  const [repos, setRepos] = useState(planner.repos);
  useEffect(() => {
    notMoved(api.goalRepos()).then((all) => setOffered(all.map((repo) => repo.name)), (err) => {
      setOffered([]);
      setFailed(errorText(err));
    });
  }, []);

  // From the settings as they are now, so nothing saved elsewhere meanwhile is put back. Null when it saved.
  async function save(change: (planner: UserSettings["planner"]) => UserSettings["planner"]): Promise<string | null> {
    try {
      const now = await notMoved(api.settings());
      await notMovedSend(api.saveSettings({ ...now, planner: change(now.planner) }));
      await onChanged();
      return null;
    } catch (err) {
      return errorText(err);
    }
  }
  const saveRepos = (next: string[]) => {
    const before = repos;
    setRepos(next);
    setError(null);
    void save((now) => ({ ...now, repos: next })).then((refused) => {
      if (!refused) return;
      setRepos(before);
      setError(`${refused}. Choose the repositories again.`);
    });
  };
  const saveTracker = (name: string) => (value: string | null) =>
    save((now) => {
      const all = now.tracker_settings ?? {};
      const { [name]: _old, ...rest } = all[place!.scheme] ?? {};
      return { ...now, tracker_settings: { ...all, [place!.scheme]: value ? { ...rest, [name]: value } : rest } };
    });
  const mine = place ? planner.tracker_settings?.[place.scheme] : undefined;

  return (
    <>
      <Heading>Choose where you work</Heading>
      <Text mb="md">New goals start with these. You can change them for each goal.</Text>
      <Stack gap="lg">
        {failed ? <ReadFailed what="your repositories" error={failed} /> : <RepoPick offered={offered} value={repos} onChange={saveRepos} label="Repositories" />}
        <ErrorAlert error={error} />
        {place && (
          <>
            <div>
              <Text size="sm" fw={500} mb={4}>{place.title} project</Text>
              <TrackerChoice scheme={place.scheme} setting="project" label={`${place.title} project`} value={mine?.project ?? null} fallback={place.fallback} onCommit={saveTracker("project")} />
            </div>
            <div>
              <Text size="sm" fw={500} mb={4}>Your {place.title} account</Text>
              <AccountChoice scheme={place.scheme} title={place.title} project={mine?.project || place.fallback} value={mine?.assignee ?? null} onCommit={saveTracker("assignee")} />
            </div>
          </>
        )}
      </Stack>
    </>
  );
}

function GoalStep() {
  return (
    <>
      <Heading>What does your first goal start from?</Heading>
      <Stack gap="md">
        {STARTS.map((start) => (
          <UnstyledButton key={start.key} component={Link} to={start.to} data-testid={`start-${start.key}`}>
            <Paper withBorder p="md" radius="md" className="mh-choice">
              <Text fw={600}>{start.title}</Text>
              <Text size="sm">{start.says}</Text>
            </Paper>
          </UnstyledButton>
        ))}
      </Stack>
    </>
  );
}

function StepList({ steps, open, onOpen }: { steps: SetupStep[]; open: StepKey; onOpen: (step: StepKey) => void }) {
  return (
    <Stack gap="sm" component="nav" aria-label="Setup steps">
      {steps.map((step, i) => (
        <UnstyledButton key={step.key} onClick={() => onOpen(step.key)} aria-current={step.key === open ? "step" : undefined} data-testid={`setup-step-${step.key}`} data-done={step.done}>
          <Group gap="sm" wrap="nowrap">
            <ThemeIcon radius="xl" role="img" size={28} color={step.done ? "teal" : step.key === open ? "indigo" : "gray"} variant={step.done || step.key === open ? "filled" : "light"} aria-label={step.done ? "Done" : `Step ${i + 1}`}>
              {step.done ? <IconCheck size={16} /> : <Text size="sm" fw={700}>{i + 1}</Text>}
            </ThemeIcon>
            <Text fw={step.key === open ? 700 : undefined}>{step.title}</Text>
          </Group>
        </UnstyledButton>
      ))}
    </Stack>
  );
}

// New user setup: what a person needs before their first goal, a step at a time. It opens at the first step not
// done, or at the one its address names (?step=1 for the first), so it can be looked at again at any time.
// Opening a step changes nothing: only what is saved in it does.
export function SetupPage() {
  usePageTitle("Set up Muxxy");
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const { setup, error, reload } = useSetup();
  // The step it opened at, kept while it is done: finishing a step shows it done, and Continue goes on.
  const [first, setFirst] = useState<StepKey | null>(null);
  useEffect(() => {
    if (setup && !first) setFirst((setup.steps.find((step) => !step.done) ?? setup.steps[setup.steps.length - 1]).key);
  }, [setup, first]);
  if (error && !setup) return <ReadFailed what="your setup" error={error} />;
  if (!setup || !first) return <Center h={240}><Loader aria-label="Loading your setup" /></Center>;

  const steps = setup.steps;
  const asked = params.get("step");
  const open = steps.find((step) => step.key === asked)?.key ?? (asked === "1" ? steps[0].key : first);
  const at = steps.findIndex((step) => step.key === open);
  const go = (step: StepKey) => setParams({ step });
  const changed = () => reload();
  const panels: Record<StepKey, () => ReactNode> = {
    github: () => <GitHubStep found={setup} />,
    key: () => <KeyStep found={setup} onChanged={() => void changed()} />,
    workspace: () => <WorkspaceStep found={setup} place={setup.place} onChanged={changed} />,
    goal: () => <GoalStep />,
  };
  return (
    <div data-testid="setup">
      <Group justify="space-between" mb="xl">
        <Title order={1}>Set up Muxxy</Title>
        <Button
          variant="default"
          onClick={() => {
            finishLater();
            navigate("/");
          }}
        >
          Finish later
        </Button>
      </Group>
      {error && <ReadFailed what="your setup" error={error} />}
      <Grid gap="xl">
        <Grid.Col span={{ base: 12, md: 4 }}><StepList steps={steps} open={open} onOpen={go} /></Grid.Col>
        <Grid.Col span={{ base: 12, md: 8 }}>
          <Paper withBorder p="xl" radius="md" data-testid={`setup-panel-${open}`}>
            {panels[open]()}
            {(at > 0 || at < steps.length - 1) && (
              <Group justify="space-between" mt="xl">
                {at > 0 ? <Button variant="default" leftSection={<IconArrowLeft size={16} />} onClick={() => go(steps[at - 1].key)}>Back</Button> : <span />}
                {at < steps.length - 1 && <Button rightSection={<IconArrowRight size={16} />} onClick={() => go(steps[at + 1].key)}>Continue</Button>}
              </Group>
            )}
          </Paper>
        </Grid.Col>
      </Grid>
    </div>
  );
}
