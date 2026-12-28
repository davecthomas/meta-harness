import { useCallback, useEffect, useMemo, useSyncExternalStore } from "react";
import { matchPath, useLocation, useNavigate } from "react-router-dom";
import { ActionIcon, Popover, Tooltip } from "@mantine/core";
import { useAccess } from "../../access";
import { unsent } from "../../action";
import { api } from "../../api";
import { givenBy, keysShown, type Command, type Given } from "../../commands";
import { fresh, useData } from "../../data";
import { useCommandRunner } from "../../runCommand";
import { COMMANDS, FEATURES } from "../index";
import { approvedOnItsPage } from "../tasks/shownChange";
import { APPROVE_CHANGE } from "../tasks/taskCommands";
import { speechApi } from "./api";
import { pagesOf } from "./pages";
import { talkCommand } from "./commands";
import type { Conversation } from "./conversation";
import { spoken } from "./spoken";
import { talk, whyNot } from "./talk";
import { TalkPanel } from "./TalkPanel";

// The header's Talk button. One press turns a spoken conversation with Muxxy on, and it stays on until a second
// press: nothing is held down. The conversation itself is conversation.ts; this draws it, and tells it the open page
// and what the console can do for this person.

// How faint the side that is not speaking is drawn, and the whole picture for a person who cannot talk.
const FAINT = 0.35;

// The picture on the button: a person and a robot face to face, both speaking. Each head is a group of its own,
// so that it can dim by itself. The paths' numbers are joined by commas, which a path reads as it reads spaces: the
// check of the console's wording (tests/outbound/test_fixed_strings.py) takes a long run of spaced numbers for a
// long sentence.
export function TalkPicture({ faint, height = 20 }: { faint: "person" | "robot" | "both" | null; height?: number }) {
  const shown = (side: "person" | "robot") => (faint === side || faint === "both" ? FAINT : 1);
  return (
    <svg width={(58 / 24) * height} height={height} viewBox="0 0 58 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <g opacity={shown("person")} data-testid="talk-person">
        <path d="M4.5,22v-4.2C3,16.4,2,14.3,2,12,2,7.6,5.4,4,9.6,4c3.3,0,5.4,2.2,5.4,5.2,0,.5-.1,1-.2,1.4l1.9,3H15v2.2c0,1.2-1,2.2-2.2,2.2H11V22" />
        <path d="M11.4,9.3v.01" />
        <path d="M19.6,12.4c1.1,1.3,1.1,3.1,0,4.4" />
        <path d="M22.6,10.4c2.1,2.5,2.1,5.9,0,8.4" />
      </g>
      <g opacity={shown("robot")} data-testid="talk-robot">
        <path d="M38.4,12.4c-1.1,1.3-1.1,3.1,0,4.4" />
        <path d="M35.4,10.4c-2.1,2.5-2.1,5.9,0,8.4" />
        <rect x="44" y="6" width="12" height="11" rx="2" />
        <path d="M44,12.6h-2.2v3.2H44" />
        <path d="M50,6V3.8" />
        <circle cx="50" cy="2.8" r=".9" fill="currentColor" />
        <path d="M47.4,10v.01" />
        <path d="M48,17v2.8h4.4V17" />
        <path d="M46,22h8.4" />
      </g>
    </svg>
  );
}

const NOT_READ = unsent("Muxxy could not read the task, so it did not merge it.", "Ask again.");
const ON_ITS_PAGE = unsent("A change to Muxxy is approved on its task's page, which is open now.", "Read the change there.");

// conversation: the console's one, unless a test holds another.
export function TalkButton({ conversation = talk }: { conversation?: Conversation }) {
  const now = useSyncExternalStore(conversation.watch, conversation.shown);
  // Both stay on show, so a press reads them as they are now (talk.ts).
  useData(api.me());
  const may = useData(speechApi.talk()).data;
  const { pathname } = useLocation();
  const access = useAccess();

  // Muxxy is told the commands this person can run, and has the console run them as the palette does. A send under
  // way shows as its line in the panel. No press makes these runs.
  const { runCommand } = useCommandRunner({ pressed: false });
  const commands = useMemo(() => spoken(COMMANDS, access), [access]);
  // A person approves a change on its task's page, where they read it, so asking for its merge aloud opens the page.
  const run = useCallback(
    async (command: Command, given: Given) => {
      if (!command.merges || !given.task) return runCommand(command, given);
      const task = await fresh(api.task(given.task)).catch(() => null);
      if (!task) return NOT_READ;
      return approvedOnItsPage(task) ? ((await runCommand(APPROVE_CHANGE, given)) ?? ON_ITS_PAGE) : runCommand(command, given);
    },
    [runCommand],
  );
  // Muxxy is told the pages this person may open, and opens one by its address as a link does, keeping `?tab=`.
  const navigate = useNavigate();
  const pages = useMemo(() => pagesOf(FEATURES, access), [access]);
  const openPage = useCallback(
    async (address: string) => {
      const [path, query = ""] = address.split("?");
      const route = FEATURES.flatMap((f) => f.routes).find((r) => matchPath({ path: r.path, end: true }, path));
      if (!route || (route.area && !access.reads(route.area))) return false;
      navigate(query ? `${path}?${query}` : path);
      return true;
    },
    [access, navigate],
  );
  useEffect(() => conversation.can({ commands, run, pages, open: openPage }), [conversation, commands, run, pages, openPage]);

  // Muxxy is told the open page, and told again when the page or its title changes: a goal's page takes its
  // title once the goal is read.
  useEffect(() => {
    const tell = () => conversation.page({ title: document.title.replace(/ · Muxxy$/, ""), ...givenBy(FEATURES, pathname) });
    tell();
    const title = document.querySelector("title");
    if (!title) return;
    const changed = new MutationObserver(tell);
    changed.observe(title, { childList: true, characterData: true, subtree: true });
    return () => changed.disconnect();
  }, [conversation, pathname]);

  // The conversation ends when the page closes, and when this button goes, as it does at sign-out.
  useEffect(() => {
    const leave = () => conversation.dismiss();
    window.addEventListener("pagehide", leave);
    return () => {
      window.removeEventListener("pagehide", leave);
      leave();
    };
  }, [conversation]);

  const on = now.state === "opening" || now.state === "listening" || now.state === "speaking";
  const open = now.state !== "off";
  // What keeps this person from talking. A conversation that is on is ended by a press whatever it says.
  const barred = on ? null : whyNot(may, access.changes("ai_models"));
  const label = barred ? barred.tip : on ? "End the conversation" : talkCommand.label;
  const tip = barred || !talkCommand.keys ? label : `${label} (${keysShown(talkCommand.keys)})`;
  // The robot dims while the person speaks, and the person while Muxxy does.
  const faint = barred ? "both" : now.state === "speaking" && !now.you ? "person" : now.state === "listening" && now.you ? "robot" : null;

  // What keeps them from talking is nothing they can put right, as when no model is chosen and they are no admin:
  // they have no button. The shortcut and the palette still say why, under it.
  if (barred && !barred.fix && !open) return null;

  return (
    <Popover
      opened={open}
      onChange={(opened) => opened || conversation.dismiss()}
      position="bottom-end"
      width={380}
      shadow="md"
      trapFocus={false}
      returnFocus={false}
      // While a conversation is on, the panel stays whatever else is pressed.
      closeOnClickOutside={now.state === "ended"}
      closeOnEscape={now.state === "ended"}
    >
      <Popover.Target>
        <Tooltip label={tip} events={{ hover: true, focus: true, touch: false }} position={open ? "left" : "bottom"} withArrow>
          <ActionIcon
            variant={on ? "light" : "default"}
            size="lg"
            className="header-touch"
            aria-label={label}
            aria-disabled={barred ? true : undefined}
            aria-busy={now.state === "opening" || undefined}
            onClick={() => conversation.press()}
            style={{ width: "auto", paddingInline: 8 }}
            data-testid="talk"
            data-state={barred ? "barred" : now.state}
          >
            <TalkPicture faint={faint} />
          </ActionIcon>
        </Tooltip>
      </Popover.Target>
      <Popover.Dropdown maw="calc(100vw - 32px)" aria-label={talkCommand.label}>
        <TalkPanel talk={now} say={conversation.say} close={conversation.dismiss} />
      </Popover.Dropdown>
    </Popover>
  );
}
