import { Anchor, Button, Group, Loader, Paper, Stack, Text, Title } from "@mantine/core";
import { useState } from "react";
import { Link } from "react-router-dom";
import { ActionButton } from "../../components/ActionButton";
import { AiTyping } from "../../components/AiWriting";
import { ConfirmButton } from "../../components/ConfirmButton";
import { ModelCall } from "../../components/ModelCall";
import { ReadFailed } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { SectionTitle } from "../../components/ui";
import type { Data } from "../../data";
import { counted, dateTimeWithZone, number } from "../../display";
import { Activity } from "./Agents";
import { chatroomApi as api, type Offer, type Room, type Written } from "./api";
import { repoLabel, subject } from "./Thread";
import { goesAgainst, Part, RestsOn, Rule, under, Weighed } from "./Written";

interface Actions {
  // Opens the thread a decision came from.
  open: (offer: Offer) => void;
  // The threads a deletion took.
  deleted: (threads: string[]) => void;
}

// What the page opens on: each decision the ADR agent wrote that waits for its owner. They approve it or delete it, and
// answer nothing.
export function Offers({ room, state, ...actions }: Actions & { room: Room; state: Data<{ offers: Offer[] }> }) {
  const { data, error, more } = state;
  const offers = data?.offers ?? [];
  return (
    <section aria-label="Decisions to approve">
      <SectionTitle right={<Anchor component={Link} to="/repos?tab=adr" size="sm">Approved decisions</Anchor>}>
        Decisions to approve{offers.length > 0 && ` (${number(offers.length)})`}
      </SectionTitle>
      {error && <ReadFailed what="the decisions to approve" error={error} more={more} />}
      {!data && !error && <Loader size="sm" aria-label="Loading the decisions to approve" />}
      {data && !offers.length && (
        <Stack gap={4}>
          <Text size="sm">Nothing to approve.</Text>
          {room.agents_available && !room.enabled
            ? <Text size="sm" c="dimmed">Turn on agents to have your architects settle design choices.</Text>
            : <Activity room={room} />}
        </Stack>
      )}
      <Stack gap="sm">
        {offers.map((offer) => <Card key={offer.entry.id} offer={offer} {...actions} />)}
      </Stack>
    </section>
  );
}

function Card({ offer, open, deleted }: Actions & { offer: Offer }) {
  const { entry, draft, writing, adds } = offer;
  const title = draft?.title ?? subject(entry);
  return (
    <Paper component="article" p="md" radius="md" className="chat-offer" aria-label={title}>
      <Stack gap="sm">
        <div>
          <Title order={3} size="h5">{title}</Title>
          <Text size="xs" c="dimmed">{repoLabel(entry)} · <time dateTime={entry.at}>{dateTimeWithZone(entry.at)}</time></Text>
        </div>
        {writing && <AiTyping>The ADR agent is writing this decision</AiTyping>}
        {draft && (
          <>
            <Text size="sm" className="chat-text"><strong>Decision: </strong>{draft.stands}</Text>
            <Text size="sm" className="chat-text"><strong>Why: </strong><Said inline raw={draft.why} /></Text>
            {!adds && <Text size="sm" c="dimmed">This decision will stay in Agent Chat. You can't add decisions to {entry.repo_name}.</Text>}
            <Detail offer={offer} draft={draft} open={open} />
          </>
        )}
        <Group gap="xs" wrap="nowrap" align="flex-start">
          {draft && !writing && <Approve key={draft.id} offer={offer} draft={draft} />}
          <ConfirmButton label="Delete" variant="default" color="red" style={{ flexShrink: 0 }} title="Delete this decision?" cancel="Cancel"
            says="This deletes the decision and its whole discussion, with any posts and drafts of yours. You can't undo this."
            onConfirm={async (run) => deleted((await run(api.deleteChatThreads([offer.thread]))).deleted)} />
        </Group>
      </Stack>
    </Paper>
  );
}

// Its own part for each draft, so a second press after a lost answer sends the same request.
function Approve({ offer, draft }: { offer: Offer; draft: Written }) {
  const [request] = useState(() => crypto.randomUUID());
  return (
    <ActionButton doing="Approving…" run={(run) => run(api.decideInChat(offer.entry.id, {
      seen: offer.seen, draft: draft.id, add: offer.adds,
      replaces: draft.decisions.filter((one) => !one.replaced).map((one) => one.id),
      lines: draft.lines.map((line) => line.number),
    }, request))}>Approve</ActionButton>
  );
}

function Detail({ offer, draft, open }: { offer: Offer; draft: Written; open: Actions["open"] }) {
  const { adds, entry, posts } = offer;
  const against = goesAgainst(draft);
  return (
    <details className="chat-evidence">
      <summary>More detail</summary>
      <Stack gap="sm" mt="xs" align="flex-start">
        <RestsOn written={draft} />
        <Rule written={draft} repo={entry.repo_name} title={adds ? `Rule for ${under(draft)}` : "Rule"} />
        <Weighed written={draft} title="Weighed" />
        {against.length > 0 && (
          <Part title={adds ? "Replaces" : "Goes against"}>
            {against.map(({ key, says }) => <Text size="sm" key={key}>{says}</Text>)}
          </Part>
        )}
        <ModelCall call={draft.provenance} label="Written by the ADR agent" />
        <Button variant="default" size="compact-sm" onClick={() => open(offer)}>Read the discussion ({counted(posts, "post")})</Button>
      </Stack>
    </details>
  );
}
