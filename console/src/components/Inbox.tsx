import { useEffect, useRef, useState } from "react";
import { useReread } from "../data";
import { Link, useNavigate } from "react-router-dom";
import { ActionIcon, Anchor, Button, Divider, Group, Indicator, Popover, Stack, Text, Tooltip } from "@mantine/core";
import { IconInbox } from "@tabler/icons-react";
import { api, goalTitle, type Task } from "../api";
import { goalsApi } from "../features/goals/api";
import { mayNotify, newlyMet, showNotice } from "./browserNotice";
import { NEEDS_YOU_POLL_MS, readInforms, reloadNeeds, useNeedsYou, type InformItem, type NeedsYouItem } from "../features/overview/needsYou";
import { ActionButton } from "./ActionButton";
import { AwayNeedButton } from "../features/goals/needActions";
import { Said } from "./Said";
import { reviewLink, reviewsInProgress, type ReviewRun } from "../features/tasks/reviewing";
import { notMoved } from "../client";

// The header's inbox: the count of what needs the operator and the first few, from the same list the
// Overview shows in full (features/overview/needsYou.ts), so the two never disagree. Below it, and not
// counted: for a sysadmin, what Muxxy did on its own, each gone once opened; and the reviews agents have in
// progress, which the operator may join, and need not.

// How many of the list the popover shows before it sends the reader to all of it.
const SHOWN = 6;

export interface ReviewNote {
  key: string;
  text: string;
  to: string;
}

// Each review an agent has in progress, with the way into it. Keyed by the run, so each is one line.
export function reviewNotes(reviews: { review: ReviewRun; task: Task }[]): ReviewNote[] {
  return reviews.map(({ review, task }) => ({ key: `review-${review.run_id}`, text: `An agent is reviewing: ${task.title}`, to: reviewLink(task.id) }));
}

export function Inbox() {
  const { items, waiting, informs, error } = useNeedsYou();
  const [reviews, setReviews] = useState<ReviewNote[]>([]);
  const seen = useRef<Set<string> | null>(null);
  // Every informing item already told of, kept for the session: an item listed again after a failed read mark,
  // or after a read that crossed it, is never told twice.
  const told = useRef<Set<string> | null>(null);
  const [allInforms, setAllInforms] = useState(false);
  const notify = useRef(false);
  const metSeen = useRef<Set<string> | null>(null);
  const navigate = useNavigate();
  // Opens what a notification is about: an outside address in a new tab, an in-app path in this one.
  const open = (to: string) => (/^https?:/.test(to) ? void window.open(to, "_blank", "noopener") : navigate(to));

  const openRef = useRef(open);
  openRef.current = open;
  const readRef = useRef<() => Promise<void>>(async () => undefined);

  useEffect(() => {
    notMoved(api.settings()).then((s) => (notify.current = s.notifications), () => (notify.current = false));
    const read = async () => {
      try {
        const [events, running] = await Promise.all([notMoved(api.recentEvents(["run_prompt", "attempt_finished", "goal_met"], 500)), notMoved(api.tasks({ statuses: ["running"] }, 0, 200))]);
        const byId = new Map(running.items.map((t) => [t.id, t]));
        const met = newlyMet(events, metSeen.current);
        metSeen.current = met.seen;
        if (mayNotify(notify.current)) for (const id of met.fresh) void tellMet(id);
        setReviews(reviewNotes(reviewsInProgress(events).flatMap((review) => (byId.has(review.task_id) ? [{ review, task: byId.get(review.task_id)! }] : []))));
      } catch {
        // The reviews are an extra: each task's page shows its own. What needs the operator says when it fails.
      }
    };
    // A met goal the person can read: its title says which. A goal that cannot be read is not theirs to hear of.
    const tellMet = async (id: string) => {
      try {
        const goal = await notMoved(goalsApi.goal(id));
        showNotice(`Goal met: ${goalTitle(goal)}`, `goal_met:${id}`, openRef.current, `/goals/${id}`);
      } catch {
        // No notice: the goal is out of reach.
      }
    };
    readRef.current = read;
    void read();
  }, []);
  // In view or not: a goal that was met notifies the person.
  useReread(() => void readRef.current(), NEEDS_YOU_POLL_MS, true, true);

  // A browser notification for each new item, when the operator turned them on and the browser allows them:
  // only for what needs them, never for a review an agent started.
  useEffect(() => {
    if (!items) return;
    if (seen.current && mayNotify(notify.current)) {
      for (const item of items) if (!seen.current.has(item.key)) showNotice(`${item.action}: ${item.title}`, item.key, open, item.to);
    }
    seen.current = new Set(items.map((i) => i.key));
  }, [items]);

  // The same for each new item that informs, which the planner serves to a sysadmin alone.
  useEffect(() => {
    if (items === null) return;
    if (told.current && mayNotify(notify.current)) {
      for (const item of informs) if (!told.current.has(item.key)) showNotice(item.title, item.key, open, item.href || item.to);
    }
    told.current = new Set([...(told.current ?? []), ...informs.map((i) => i.key)]);
  }, [items, informs]);

  const count = items?.length ?? 0;
  return (
    <Popover position="bottom-end" width={440} shadow="md">
      <Popover.Target>
        <Tooltip label={count ? `${count} ${count === 1 ? "thing needs" : "things need"} you` : "Nothing needs you"}>
          <Indicator label={count} size={16} disabled={!count} color="red" offset={4}>
            <ActionIcon variant="default" size="lg" className="header-touch" aria-label={`Needs you, ${count} items`}>
              <IconInbox size={18} />
            </ActionIcon>
          </Indicator>
        </Tooltip>
      </Popover.Target>
      <Popover.Dropdown maw="calc(100vw - 32px)">
        <Stack gap="sm" mah="70vh" style={{ overflowY: "auto" }}>
          {error && (
            <Text size="sm" c="red" data-testid="inbox-error">
              Could not read what needs you: {error}. It tries again in 30 seconds; the list below is as it was last read.
            </Text>
          )}
          {items === null && !error && <Text size="sm" c="dimmed">Loading…</Text>}
          {items !== null && count === 0 && <Text size="sm" c="dimmed">Nothing needs you.</Text>}
          {(items ?? []).slice(0, SHOWN).map((item) => <Item key={item.key} item={item} />)}
          {count > SHOWN && (
            <Anchor component={Link} to="/" size="sm" data-testid="inbox-all">
              See all {count} on the Overview
            </Anchor>
          )}
          {informs.length > 0 && (
            <>
              <Divider label="What Muxxy did, nothing needed from you" labelPosition="left" />
              {(allInforms ? informs : informs.slice(0, SHOWN)).map((item) => <Inform key={item.key} item={item} />)}
              <Group gap="sm">
                {informs.length > SHOWN && !allInforms && (
                  <Button size="compact-sm" variant="default" onClick={() => setAllInforms(true)}>
                    Show all {informs.length}
                  </Button>
                )}
                <ActionButton size="compact-sm" variant="default" doing="Marking…" run={() => readInforms(informs.map((i) => i.key))}>
                  Mark all read
                </ActionButton>
              </Group>
            </>
          )}
          {waiting.length > 0 && (
            <>
              <Divider label="Waiting on an outside service, nothing needed from you" labelPosition="left" />
              {waiting.slice(0, SHOWN).map((w) => (
                <Anchor key={w.key} component={Link} to={w.to} size="sm" c="dimmed" data-testid={`inbox-waiting-${w.key}`}>{w.title}</Anchor>
              ))}
            </>
          )}
          {reviews.length > 0 && (
            <>
              <Divider label="Reviews running now, nothing needed from you" labelPosition="left" />
              {reviews.map((r) => (
                <Anchor key={r.key} component={Link} to={r.to} size="sm" c="dimmed" data-testid={`inbox-${r.key}`}>{r.text}</Anchor>
              ))}
            </>
          )}
        </Stack>
      </Popover.Dropdown>
    </Popover>
  );
}

function Item({ item }: { item: NeedsYouItem }) {
  return (
    <Stack gap={2} data-testid={`inbox-${item.key}`}>
      <Anchor component={Link} to={item.to} size="sm" fw={500}>
        {item.action}: {item.title}
      </Anchor>
      <Text size="sm" c="dimmed"><Said served={item.said} raw={item.detail} /></Text>
      {item.href && <Anchor href={item.href} target="_blank" size="xs">{item.hrefLabel ?? "Open"}</Anchor>}
      {/* The button that does what the need asks, as the Overview's row has it. */}
      <Group gap="xs"><AwayNeedButton need={item.need} onDone={() => void reloadNeeds()} /></Group>
    </Stack>
  );
}

// An item that informs: a link to what it is about, and no button. Opening it, in this tab or another (a middle
// click), marks it read.
function Inform({ item }: { item: InformItem }) {
  const opened = () => void readInforms([item.key]);
  return (
    <Stack gap={2} data-testid={`inbox-informs-${item.key}`}>
      {item.href ? (
        <Anchor href={item.href} target="_blank" rel="noopener noreferrer" size="sm" onClick={opened} onAuxClick={opened}>{item.title}</Anchor>
      ) : (
        <Anchor component={Link} to={item.to} size="sm" onClick={opened} onAuxClick={opened}>{item.title}</Anchor>
      )}
      <Text size="sm" c="dimmed"><Said served={item.said} raw={item.what} /></Text>
    </Stack>
  );
}
