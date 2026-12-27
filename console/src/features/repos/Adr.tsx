import { Anchor, Button, Divider, Group, Loader, Paper, Stack, Switch, Text, Title, UnstyledButton } from "@mantine/core";
import { IconChevronDown, IconChevronRight } from "@tabler/icons-react";
import { Fragment, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useAccess } from "../../access";
import { api } from "../../api";
import { Address } from "../../components/Address";
import { ModelCall } from "../../components/ModelCall";
import { ReadFailed } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { StateLabel, type State } from "../../components/StateLabel";
import { PrLink } from "../../components/ui";
import { withParam } from "../../components/withParam";
import { useData } from "../../data";
import { counted, date } from "../../display";
import type { RepoDecision, RepoDecisions } from "./api";

// Where a decision's rule is. file: the rules file the repo uses.
const PLACES: Record<RepoDecision["place"], { state: State; says: (file: string) => string }> = {
  waiting: { state: "info", says: () => "Waiting for a coding task" },
  pull_request: { state: "info", says: () => "In a pull request" },
  in_file: { state: "good", says: (file) => `In ${file}` },
  taken_out: { state: "warn", says: (file) => `Taken out of ${file}` },
  replaced: { state: "info", says: () => "Replaced" },
};

// The architecture decisions of each repo the viewer can read, newest first. Agent Chat makes them, so this page only
// shows them and leads back there. Whether it shows the replaced ones is in the address (`replaced=1`).
export function Adr() {
  const [params, setParams] = useSearchParams();
  const replaced = params.get("replaced") === "1";
  const chats = useAccess().changes("chatroom");
  const { data, error, more } = useData(api.decisions(replaced), { keep: true });
  // A person proposes a change only where they may start a goal. When that list can't be read, the form says so.
  const mine = useData(chats ? api.goalRepos() : null);
  const proposes = (repo: string) => chats && (!!mine.error || !!mine.data?.some((one) => one.name === repo));
  return (
    <>
      <Group justify="space-between" mb="sm" gap="xs">
        <Text size="sm" c="dimmed">These are the architecture decisions for each repo.</Text>
        <Switch label="Show replaced" checked={replaced} onChange={(e) => setParams((was) => withParam(was, "replaced", e.currentTarget.checked ? "1" : null))} />
      </Group>
      {error && <ReadFailed what="the decisions" error={error} more={more} />}
      {!data && !error && <Loader aria-label="Loading the decisions" />}
      {data?.length === 0 && (
        <Paper withBorder p="lg" radius="md" data-testid="no-decisions">
          <Text fw={600}>No decisions yet</Text>
          <Text size="sm" c="dimmed">
            {chats ? <>Open <Anchor component={Link} to="/chatroom" inherit>Agent Chat</Anchor> and press Make this a decision on a post.</> : "People make them in Agent Chat."}
          </Text>
        </Paper>
      )}
      <Stack gap="md">
        {data?.map((repo) => <Repo key={repo.repo} repo={repo} proposes={proposes(repo.repo)} chats={chats} />)}
      </Stack>
    </>
  );
}

function Repo({ repo, proposes, chats }: { repo: RepoDecisions; proposes: boolean; chats: boolean }) {
  return (
    <Paper withBorder p="md" radius="md" data-testid={`repo-decisions-${repo.repo}`}>
      <Group justify="space-between" gap="xs">
        <Title order={2} fz="md" fw={500} ff="monospace" style={{ overflowWrap: "anywhere", minWidth: 0 }}>
          <Anchor href={`https://github.com/${repo.repo}`} target="_blank" rel="noreferrer" inherit>{repo.repo}</Anchor>
        </Title>
        <Text size="xs" c="dimmed">{counted(repo.decisions.length, "decision")}</Text>
      </Group>
      {repo.decisions.map((decision) => (
        <Fragment key={decision.id}>
          <Divider my="sm" />
          <Decision decision={decision} file={repo.file} proposes={proposes} chats={chats} />
        </Fragment>
      ))}
    </Paper>
  );
}

const Fact = ({ name, children }: { name: string; children: ReactNode }) => (
  <Text size="sm" style={{ overflowWrap: "anywhere" }}><strong>{name}: </strong>{children}</Text>
);

function Decision({ decision, file, proposes, chats }: { decision: RepoDecision; file: string; proposes: boolean; chats: boolean }) {
  const [open, setOpen] = useState(false);
  const place = PLACES[decision.place];
  const Chevron = open ? IconChevronDown : IconChevronRight;
  return (
    <article aria-label={decision.title}>
      <Group justify="space-between" align="flex-start" gap="xs">
        <UnstyledButton aria-expanded={open} onClick={() => setOpen((now) => !now)} style={{ flex: "1 1 18rem", minWidth: 0 }}>
          <Group gap={6} wrap="nowrap" align="flex-start">
            <Chevron size={16} aria-hidden style={{ flexShrink: 0, marginTop: 3 }} />
            <Text size="sm" fw={600}>{decision.title}</Text>
          </Group>
        </UnstyledButton>
        <Group gap={6}>
          <StateLabel state={place.state}>{place.says(file)}</StateLabel>
          {decision.pr_url && <PrLink url={decision.pr_url} named />}
        </Group>
      </Group>
      <Stack gap={6} pl={22} mt={4}>
        <Group justify="space-between" align="flex-start" gap="xs">
          <Text size="sm" style={{ flex: "1 1 18rem", overflowWrap: "anywhere" }}>{decision.stands}</Text>
          <Text size="xs" c="dimmed">{date(decision.decided_at)} · <Address of={decision.decided_by} /></Text>
        </Group>
        {open && (
          <>
            <Fact name="Why"><Said inline raw={decision.why} /></Fact>
            <Fact name="Rule">{decision.rule}</Fact>
            {decision.replaces.map((one) => <Fact key={one.id} name="Replaces">{one.title}</Fact>)}
            {decision.lines.map((line) => <Fact key={line} name={`Replaces a line of ${file}`}>{line}</Fact>)}
            {decision.replaced_by && <Fact name="Replaced by">{decision.replaced_by.title}</Fact>}
            <ModelCall call={decision.provenance} label="ADR agent's model" />
            <Group gap="xs">
              {proposes && !decision.replaced_by && <Button component={Link} to={`/chatroom?change=${encodeURIComponent(decision.id)}`} variant="default" size="compact-sm">Propose a change</Button>}
              {chats && decision.post && <Button component={Link} to={`/chatroom?post=${encodeURIComponent(decision.post)}`} variant="default" size="compact-sm">Open the discussion</Button>}
            </Group>
          </>
        )}
      </Stack>
    </article>
  );
}
