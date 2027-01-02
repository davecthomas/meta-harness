import { useCallback, useEffect, useMemo, useSyncExternalStore } from "react";
import { matchPath, useLocation, useNavigate } from "react-router-dom";
import { ActionIcon, Popover, Tooltip } from "@mantine/core";
import { useAccess } from "../../access";
import { api } from "../../api";
import { givenBy, keysShown } from "../../commands";
import { anyUnsaved } from "../../components/UnsavedChanges";
import { useData } from "../../data";
import { FEATURES } from "../index";
import { speechApi } from "./api";
import { addressOf, pagesOf } from "./pages";
import { talkCommand } from "./commands";
import type { Conversation } from "./conversation";
import { talk, whyNot } from "./talk";
import { TalkPanel } from "./TalkPanel";
import { TalkPicture } from "./TalkPicture";

// The header's Talk button. One press turns a spoken conversation with Muxxy on, and it stays on until a second
// press: nothing is held down. The conversation itself is conversation.ts; this draws it, and tells it the open page
// and what the console can do for this person.

// conversation: the console's one, unless a test holds another.
export function TalkButton({ conversation = talk }: { conversation?: Conversation }) {
  const now = useSyncExternalStore(conversation.watch, conversation.shown);
  // Both stay on show, so a press reads them as they are now (talk.ts).
  useData(api.me());
  const may = useData(speechApi.talk()).data;
  const { pathname, search } = useLocation();
  const address = addressOf(pathname, search);
  const access = useAccess();

  // Muxxy is told the pages this person may open, and opens one by its address as a link does, keeping `?tab=`.
  const navigate = useNavigate();
  const pages = useMemo(() => pagesOf(FEATURES, access), [access]);
  const openPage = useCallback(
    async (address: string) => {
      const [path, query = ""] = address.split("?");
      const route = FEATURES.flatMap((f) => f.routes).find((r) => matchPath({ path: r.path, end: true }, path));
      if (!route || (route.area && !access.reads(route.area))) return false;
      // Already open, with something unsaved: New goal opened again would drop what the person has filled in.
      if (!query && path === pathname && anyUnsaved()) return true;
      navigate(query ? `${path}?${query}` : path);
      return true;
    },
    [access, navigate, pathname],
  );
  useEffect(() => conversation.can({ pages, open: openPage }), [conversation, pages, openPage]);

  // Muxxy is told the open page, and told again when the page, its tab or its title changes: a goal's page takes its
  // title once the goal is read.
  useEffect(() => {
    const tell = () => conversation.page({ address, title: document.title.replace(/ · Muxxy$/, ""), ...givenBy(FEATURES, pathname) });
    tell();
    const title = document.querySelector("title");
    if (!title) return;
    const changed = new MutationObserver(tell);
    changed.observe(title, { childList: true, characterData: true, subtree: true });
    return () => changed.disconnect();
  }, [conversation, address, pathname]);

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
  // The button throbs from the press and all the time Muxxy listens, and stops while Muxxy speaks.
  const throbbing = !barred && (now.state === "opening" || now.state === "listening");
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
            className={throbbing ? "header-touch mh-listen-throb" : "header-touch"}
            data-throbbing={throbbing || undefined}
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
