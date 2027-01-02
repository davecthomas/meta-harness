import { useEffect, useState, type ReactNode } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { Button, Center, Grid, Group, Loader, Paper, Stack, Text, ThemeIcon, Title, UnstyledButton } from "@mantine/core";
import { IconArrowLeft, IconArrowRight, IconCheck } from "@tabler/icons-react";
import { useAccess } from "../../access";
import { api, type UserSettings } from "../../api";
import { ReadFailed } from "../../components/ReadFailed";
import { usePageTitle } from "../../components/ui";
import { Failed, ISSUE_TRACKERS } from "../../components/Failed";
import { Refreshing } from "../../components/Refreshing";
import { ConnectButton } from "../github/GitHubConnect";
import { RepoPick } from "../goals/RepoPick";
import { ModelKeysSection } from "../keys/ModelKeys";
import { AccountChoice, TrackerChoice } from "../settings/TrackerDefaults";
import { finishLater, usePickup, useSetup, type Place, type Setup as Found, type SetupStep, type StepKey } from "./state";
import { fresh, useData } from "../../data";
import type { Pickup } from "./api";
import { NotSent, useAction, type Run } from "../../action";
import { Notice } from "../../components/Notice";

// What a goal can start from, each with the New goal address that has it chosen.
export const STARTS = [
  { key: "label", title: "A label", says: "Muxxy works on the open issues with that label.", to: "/goals/new?from=issues&step=2" },
  { key: "document", title: "A document", says: "Pick a file in a repo, an epic or an issue, or upload one. Muxxy reviews it, fixes it when the review asks, plans it into tasks and builds them.", to: "/goals/new?from=spec&step=2" },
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

function KeyStep({ found }: { found: Found }) {
  const needed = found.keys!.keys.filter((key) => key.needed).map((key) => key.name);
  return (
    <>
      <Heading>Add your model keys</Heading>
      {found.keys!.deployment_keys ? (
        <Text mb="md">Your work uses the deployment's keys, so this step is done.</Text>
      ) : (
        <Text mb="md">{needed.length ? `Add a key for ${names(needed)}. Your keys pay for your work${needed.length > 1 ? ", and Muxxy's models need one from each" : ""}.` : "Add a key. Your keys pay for your work."}</Text>
      )}
      <ModelKeysSection embedded />
    </>
  );
}

// The repositories, and the Jira project and account, a new goal starts with. Each change saves at once.
function WorkspaceStep({ found, place }: { found: Found; place: Place | null }) {
  const reachable = useData(api.goalRepos());
  const offered = reachable.data?.map((repo) => repo.name) ?? (reachable.error ? [] : null);
  const failed = reachable.data ? null : reachable.error;
  // The repositories as saved: a save's answer shows here at once (settings `shows`), and the field waits while
  // the save is out.
  const planner = found.settings.planner;
  const picks = useAction();

  // From the settings as they are now, so nothing saved elsewhere meanwhile is put back.
  async function save(change: (planner: UserSettings["planner"]) => UserSettings["planner"], run: Run): Promise<void> {
    let now: UserSettings;
    try {
      now = await fresh(api.settings());
    } catch {
      throw new NotSent("Muxxy could not read your settings, so it saved nothing. Try again.", "");
    }
    await run(api.saveSettings({ ...now, planner: change(now.planner) }));
  }
  const saveRepos = (next: string[]) => void picks.act((run) => save((now) => ({ ...now, repos: next }), run));
  const saveTracker = (name: string) => (value: string | null, run: Run) =>
    save((now) => {
      const all = now.tracker_settings ?? {};
      const { [name]: _old, ...rest } = all[place!.scheme] ?? {};
      return { ...now, tracker_settings: { ...all, [place!.scheme]: value ? { ...rest, [name]: value } : rest } };
    }, run);
  const mine = place ? planner.tracker_settings?.[place.scheme] : undefined;
  const pickup = usePickup(place, found.settings);
  const choosesPickup = useAccess().changes("trackers");

  return (
    <>
      <Heading>Choose where you work</Heading>
      <Text mb="md">New goals start with these. You can change them for each goal.</Text>
      <Stack gap="lg">
        {failed ? (
          <ReadFailed what="your repositories" error={failed} more={reachable.more} />
        ) : (
          <Stack gap={4}>
            <RepoPick offered={offered} value={planner.repos} onChange={saveRepos} label="Repositories" disabled={picks.busy} />
            {picks.busy && (
              <Group gap="xs" role="status" data-testid="repos-saving">
                <Loader size="xs" />
                <Text size="sm" c="dimmed">Saving your repositories.</Text>
              </Group>
            )}
            {picks.failed && <Failed failure={picks.failed} />}
          </Stack>
        )}
        {place && (
          <>
            <div>
              <Text size="sm" fw={500} mb={4}>{place.title} project</Text>
              <TrackerChoice scheme={place.scheme} setting="project" label={`${place.title} project`} value={mine?.project ?? null} fallback={place.fallback} onCommit={saveTracker("project")} />
              {pickup?.state === "unset" && (
                <Notice
                  tone="warning"
                  mt="xs"
                  data-testid="no-pickup-status"
                  action={choosesPickup ? <Button size="xs" variant="default" component={Link} to={ISSUE_TRACKERS.to}>{ISSUE_TRACKERS.label}</Button> : { none: "elsewhere" }}
                >
                  <Text size="sm">{pickup.said}</Text>
                  {!choosesPickup && <Text size="sm">Ask a sysadmin to choose one.</Text>}
                </Notice>
              )}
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

// What the label card adds where the tracker has statuses: Muxxy picks up only issues in the project's pick-up status.
function pickupSaid(pickup: Pickup | null): string {
  if (!pickup || pickup.state === "no_status") return "";
  if (pickup.state === "chosen") return ` The issue must also be in the project's pick-up status, ${pickup.status}.`;
  return " The issue must also be in the project's pick-up status. This project has none yet.";
}

function GoalStep({ found }: { found: Found }) {
  const pickup = usePickup(found.place, found.settings);
  return (
    <>
      <Heading>What does your first goal start from?</Heading>
      <Stack gap="md">
        {STARTS.map((start) => (
          <UnstyledButton key={start.key} component={Link} to={start.to} data-testid={`start-${start.key}`}>
            <Paper withBorder p="md" radius="md" className="mh-choice">
              <Text fw={600}>{start.title}</Text>
              <Text size="sm">{start.says}{start.key === "label" ? pickupSaid(pickup) : ""}</Text>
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
  const { setup, error, more, refreshing } = useSetup();
  // The step it opened at, kept while it is done: finishing a step shows it done, and Continue goes on.
  const [first, setFirst] = useState<StepKey | null>(null);
  useEffect(() => {
    if (setup && !first) setFirst((setup.steps.find((step) => !step.done) ?? setup.steps[setup.steps.length - 1]).key);
  }, [setup, first]);
  if (error && !setup) return <ReadFailed what="your setup" error={error} more={more} />;
  if (!setup || !first) return <Center h={240}><Loader aria-label="Loading your setup" /></Center>;

  const steps = setup.steps;
  const asked = params.get("step");
  const open = steps.find((step) => step.key === asked)?.key ?? (asked === "1" ? steps[0].key : first);
  const at = steps.findIndex((step) => step.key === open);
  const go = (step: StepKey) => setParams({ step });
  const panels: Record<StepKey, () => ReactNode> = {
    github: () => <GitHubStep found={setup} />,
    // The keys section saves by itself, and its answer is the keys the step shows whether it is done from.
    key: () => <KeyStep found={setup} />,
    workspace: () => <WorkspaceStep found={setup} place={setup.place} />,
    goal: () => <GoalStep found={setup} />,
  };
  return (
    <div data-testid="setup">
      <Group justify="space-between" mb="xl">
        <Group gap="sm">
          <Title order={1}>Set up Muxxy</Title>
          <Refreshing on={refreshing} />
        </Group>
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
      {error && <ReadFailed what="your setup" error={error} more={more} />}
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
