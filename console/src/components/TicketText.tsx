// Created by Muxxy in run t-7a8ec39f14ad:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Fragment, useLayoutEffect, useRef, useState } from "react";
import { ticketsIn } from "../features/trackers/refs";
import { IssueLink } from "./ui";

// What a person presses, or what shows no link of its own: a ticket inside one stays text (a link cannot go inside
// a button, and a tooltip or a drawing takes none).
export const CONTROLS = "a, button, summary, label, svg, [role=button], [role=link], [role=option], [role=menuitem], [role=tab], [role=tooltip]";

// A text with each ticket it names drawn as a link that opens in a new tab: ticketsIn finds them, IssueLink draws
// them. links={false} leaves them as text, and so does a text drawn inside a control, which is read from the page.
export function TicketText({ children, links = true }: { children: string; links?: boolean }) {
  const at = useRef<HTMLSpanElement>(null);
  const [inside, setInside] = useState(false);
  useLayoutEffect(() => setInside(!!at.current?.closest(CONTROLS)), []);
  const parts = links && !inside ? ticketsIn(children) : [children];
  // The words go in bare, so a caller's own element holds them. An empty mark tells where the text sits.
  return (
    <>
      {parts.map((part, i) =>
        typeof part === "string" ? <Fragment key={i}>{part}</Fragment> : <IssueLink key={i} issueRef={part.ref} />,
      )}
      {links && !inside && <span ref={at} hidden aria-hidden />}
    </>
  );
}
