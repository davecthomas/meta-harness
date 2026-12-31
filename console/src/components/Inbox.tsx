import { NEEDS_YOU_ADDRESS } from "../features/overview/address";
import { useCallback, useEffect, useRef, useState, type MouseEvent } from "react";
import { READS_AGAIN, useData } from "../data";
import { Link, useNavigate } from "react-router-dom";
import { ActionIcon, Anchor, Button, Divider, Group, Indicator, Loader, Popover, Stack, Text, Tooltip } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconInbox } from "@tabler/icons-react";
import { api, goalTitle, type Task } from "../api";
import { useAction } from "../action";
import { goalsApi } from "../features/goals/api";
import { mayNotify, newlyMet, showNotice } from "./browserNotice";
import { needsYouNote, newNeeds, useNeedsYou, type InformItem, type NeedsYouItem } from "../features/overview/needsYou";
import { ActionButton } from "./ActionButton";
import { Failed } from "./Failed";
import { ReadFailed } from "./ReadFailed";
import { AwayNeedButton } from "../features/goals/needActions";
import { Said } from "./Said";
import { reviewLink, useReviewsInProgress, type ReviewRun } from "../features/tasks/reviewing";

// The header's inbox: the count of what needs the operator and the first few, from the same list the
// Overview shows in full (features/overview/needsYou.ts), so the two never disagree. Below it, and not
// counted: for a sysadmin, what happened that they should know, such as an issue Muxxy filed on its own or a
// user's first sign-in, each gone once opened; and the reviews agents have in progress, which the operator may
// join, and need not. An item the planner marks `notify` also shows as a notification on the page the moment it
// arrives, until it is opened or closed.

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
  const { items, waiting, informs, error, more } = useNeedsYou();
  const reviews = reviewNotes(useReviewsInProgress());
  // Whether the person turned notifications on. Until their settings are read, and when they cannot be, none.
  const notify = useRef(false);
  notify.current = useData(api.settings()).data?.notifications ?? false;
  const met = useData(goalsApi.goalsMet()).data;
  const seen = useRef<Set<string> | null>(null);
  // Every informing item already told of, kept for the session, so none is told twice.
  const told = useRef<Set<string> | null>(null);
  const [allInforms, setAllInforms] = useState(false);
  const metSeen = useRef<Set<string> | null>(null);
  // The met goals being told of: each is read for its title, then told.
  const [telling, setTelling] = useState<string[]>([]);
  const navigate = useNavigate();
  // Opens what a notification is about: an outside address in a new tab, an in-app path in this one.
  const open = (to: string) => (/^https?:/.test(to) ? void window.open(to, "_blank", "noopener") : navigate(to));

  const openRef = useRef(open);
  openRef.current = open;
  const openLatest = useCallback((to: string) => openRef.current(to), []);
  const toldMet = useCallback((id: string) => setTelling((now) => now.filter((other) => other !== id)), []);

  // In view or not: a goal met after the page opened notifies the person.
  useEffect(() => {
    if (!met) return;
    const found = newlyMet(met, metSeen.current);
    metSeen.current = found.seen;
    if (mayNotify(notify.current) && found.fresh.length) setTelling((now) => [...now, ...found.fresh.filter((id) => !now.includes(id))]);
  }, [met]);

  // A browser notification for each new item, when the operator turned them on and the browser allows them:
  // only for what needs them, never for a review an agent started.
  useEffect(() => {
    if (!items) return;
    if (seen.current && mayNotify(notify.current)) {
      for (const item of newNeeds(items, seen.current)) showNotice(`${item.action}: ${item.title}`, item.key, open, item.to);
    }
    seen.current = new Set(items.map((i) => i.key));
  }, [items]);

  // The same for each new item that informs, which the planner serves to a sysadmin alone. One it marks
  // `notify` also shows on the page, whether or not browser notifications are on.
  useEffect(() => {
    if (items === null) return;
    const current = new Set<string>();
    for (const item of informs) {
      // The planner names each health notification. A list key is only for displaying and marking its row.
      const notice = item.kind === "health" ? item.notification_id : item.key;
      if (!notice || current.has(notice)) continue;
      current.add(notice);
      if (!told.current || told.current.has(notice)) continue;
      if (mayNotify(notify.current)) showNotice(item.title, notice, open, item.href || item.to);
      if (item.notify) {
        const id = `inform-${notice}`;
        notifications.show({ id, autoClose: false, message: <Inform item={item} open={openLatest} opened={() => notifications.hide(id)} /> });
      }
    }
    told.current = new Set([...(told.current ?? []), ...current]);
    // One opened in the Inbox, or on another device, leaves the page too.
    for (const notice of told.current) if (!current.has(notice)) notifications.hide(`inform-${notice}`);
  }, [items, informs]);

  const count = items?.length ?? 0;
  return (
    <>
    {telling.map((id) => <MetNotice key={id} id={id} open={openLatest} done={toldMet} />)}
    <Popover position="bottom-end" width={440} shadow="md">
      <Popover.Target>
        <Tooltip label={error ? "Could not read what needs you." : count ? `${count} ${count === 1 ? "thing needs" : "things need"} you` : items ? needsYouNote(items) : "Needs you"}>
          <Indicator label={count} size={16} disabled={!count} color="red" offset={4}>
            <ActionIcon variant="default" size="lg" className="header-touch" aria-label={error ? "Needs you, list may be out of date" : `Needs you, ${count} items`}>
              <IconInbox size={18} />
            </ActionIcon>
          </Indicator>
        </Tooltip>
      </Popover.Target>
      <Popover.Dropdown maw="calc(100vw - 32px)">
        <Stack gap="sm" mah="70vh" style={{ overflowY: "auto" }}>
          {error && <ReadFailed what="what needs you" error={error} more={more} retries={`${READS_AGAIN} The list below is as it was last read.`} />}
          {items === null && !error && <Text size="sm" c="dimmed">Loading…</Text>}
          {!error && items !== null && count === 0 && <Text size="sm" c="dimmed">{needsYouNote(items)}</Text>}
          {(items ?? []).slice(0, SHOWN).map((item) => <Item key={item.key} item={item} />)}
          {count > SHOWN && (
            <Anchor component={Link} to={NEEDS_YOU_ADDRESS} size="sm" data-testid="inbox-all">
              See all {count} on the Overview
            </Anchor>
          )}
          {informs.length > 0 && (
            <>
              <Divider label="What happened, nothing needed from you" labelPosition="left" />
              {(allInforms ? informs : informs.slice(0, SHOWN)).map((item) => <Inform key={item.key} item={item} />)}
              <Group gap="sm">
                {informs.length > SHOWN && !allInforms && (
                  <Button size="compact-sm" variant="default" onClick={() => setAllInforms(true)}>
                    Show all {informs.length}
                  </Button>
                )}
                <ActionButton size="compact-sm" variant="default" doing="Marking…" run={(run) => run(api.markInformsRead(informs.map((i) => i.key)))}>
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
    </>
  );
}

// Tells the person a goal was met, by its title, then goes. A goal that cannot be read is not theirs to hear of.
function MetNotice({ id, open, done }: { id: string; open: (to: string) => void; done: (id: string) => void }) {
  const { data: goal, error } = useData(goalsApi.goal(id));
  useEffect(() => {
    if (goal) showNotice(`Goal met: ${goalTitle(goal)}`, `goal_met:${id}`, open, `/goals/${id}`);
    if (goal || error) done(id);
  }, [goal, error, id, open, done]);
  return null;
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
      <Group gap="xs"><AwayNeedButton need={item.need} onDone={() => undefined} /></Group>
    </Stack>
  );
}

// An item that informs: a link to what it is about, and no button. Opening it, in this tab or another (a middle
// click), marks it read. It shows that it is being marked until the list drops it, and a mark that failed says
// why under it. In a notification, which the page draws outside its router, an in-app link opens through `open`,
// and `opened` closes the notification.
function Inform({ item, open, opened: after }: { item: InformItem; open?: (to: string) => void; opened?: () => void }) {
  const marking = useAction();
  const opened = () => {
    void marking.act((run) => run(api.markInformsRead([item.key])));
    after?.();
  };
  // A plain click opens it here; a click with a key held, or a middle click, is the browser's, as for any link.
  const openHere = (event: MouseEvent) => {
    if (open && event.button === 0 && !(event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)) {
      event.preventDefault();
      open(item.to);
    }
    opened();
  };
  return (
    <Stack gap={2} data-testid={`${open ? "notice" : "inbox"}-informs-${item.key}`} aria-busy={marking.busy || undefined}>
      <Group gap={6} wrap="nowrap">
        {item.href ? (
          <Anchor href={item.href} target="_blank" rel="noopener noreferrer" size="sm" onClick={opened} onAuxClick={opened}>{item.title}</Anchor>
        ) : open ? (
          <Anchor href={item.to} size="sm" onClick={openHere} onAuxClick={opened}>{item.title}</Anchor>
        ) : (
          <Anchor component={Link} to={item.to} size="sm" onClick={opened} onAuxClick={opened}>{item.title}</Anchor>
        )}
        {marking.busy && <Loader size={12} aria-label="Marking it read" />}
      </Group>
      {item.what && <Text size="sm" c="dimmed"><Said served={item.said} raw={item.what} /></Text>}
      {marking.failed && <Failed failure={marking.failed} />}
    </Stack>
  );
}
