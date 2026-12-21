// Created by Muxxy in run t-7a8ec39f14ad:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { beforeEach, expect, test } from "vitest";
import { theme } from "../theme";
import { setTrackers } from "../features/trackers/refs";
import type { Trackers } from "../features/trackers/api";
import { TicketText } from "./TicketText";
import { Said } from "./Said";
import { Markdown } from "./Markdown";
import { MemoryRouter } from "react-router-dom";

const show = (node: React.ReactNode) => render(<MantineProvider theme={theme}><MemoryRouter>{node}</MemoryRouter></MantineProvider>);

beforeEach(() => {
  setTrackers({ trackers: [{ scheme: "jira", title: "Jira", issue_url_prefix: "https://x.atlassian.net/browse/", project_keys: ["VL"] }] } as unknown as Trackers);
});

test("each ticket is a link that opens in a new tab, and UTF-8 stays a word", () => {
  show(<TicketText>{"VL-1 uses UTF-8 and o/r#2"}</TicketText>);
  const links = screen.getAllByRole("link");
  expect(links.map((a) => a.getAttribute("href"))).toEqual(["https://x.atlassian.net/browse/VL-1", "https://github.com/o/r/issues/2"]);
  expect(links.every((a) => a.getAttribute("target") === "_blank")).toBe(true);
});

test("a ticket kept in Muxxy alone has no link", () => {
  show(<TicketText>{"Task mh:abcdef123456 waits"}</TicketText>);
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.getByText("Muxxy task · 123456")).toBeTruthy();
});

test("Said and Markdown draw two tickets as two links", () => {
  const said = show(<Said raw="Blocked by VL-1 and VL-2." />);
  expect(said.container.querySelectorAll("a[target=_blank]").length).toBe(2);
  said.unmount();
  const md = show(<Markdown>{"Blocked by **VL-1** and `VL-3` and VL-2."}</Markdown>);
  expect(md.container.querySelectorAll("a[target=_blank]").length).toBe(2);
});

test("a ticket inside a button, or with links off, adds no link", () => {
  const { container } = show(<><button><Said raw="Blocked by VL-1." /></button><TicketText links={false}>VL-2</TicketText></>);
  expect(container.querySelectorAll("a").length).toBe(0);
  expect(container.textContent).toContain("VL-1");
});
