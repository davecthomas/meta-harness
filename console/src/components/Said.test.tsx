// Created by the meta-harness in run t-e4f514cdb9db:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { expect, test } from "vitest";
import { theme } from "../theme";
import { saysOnce } from "../saysOnce";
import { Said } from "./Said";

const show = (node: React.ReactNode) => render(<MantineProvider theme={theme}><MemoryRouter>{node}</MemoryRouter></MantineProvider>);

const served = (refs: object[]) => ({
  text: "Pull request #12 merged.",
  raw: "",
  kind: "merged",
  wordings: { "casual.low": "Pull request #12 merged. Its checks passed." },
  refs,
}) as never;

test("Said draws a pull request ref as a link", () => {
  const { container } = show(<Said served={served([{ type: "pull_request", label: "#12", address: "https://github.com/o/r/pull/12" }])} />);
  expect(screen.getByRole("link", { name: "#12" }).getAttribute("href")).toBe("https://github.com/o/r/pull/12");
  expect(container.textContent).toContain("Pull request #12 merged. Its checks passed.");
});

test("Said draws a goal ref as a link, and a ref the sentence lacks as nothing", () => {
  show(<Said served={{ wordings: { "casual.low": "The goal Dim text ended." }, refs: [
    { type: "goal", label: "Dim text", address: "/goals/g-1" },
    { type: "issue", label: "github:o/r#9", address: "github:o/r#9" },
  ] } as never} />);
  expect(screen.getByRole("link", { name: "Dim text" }).getAttribute("href")).toBe("/goals/g-1");
  expect(screen.getAllByRole("link")).toHaveLength(1);
});

test("a short name is a link only where it stands as a word of its own", () => {
  show(<div data-testid="line"><Said served={{ wordings: { "casual.low": "Hinting is off, so the goal Hint waits." }, refs: [
    { type: "goal", label: "Hint", address: "/goals/g-2" },
  ] } as never} /></div>);
  const line = screen.getByTestId("line");
  expect(screen.getAllByRole("link")).toHaveLength(1);
  expect(line.textContent).toBe("Hinting is off, so the goal Hint waits.");
  expect(line.innerHTML.indexOf("Hinting")).toBeLessThan(line.innerHTML.indexOf("<a"));
});

const full = (extra: object) => ({
  raw: "", wordings: { "casual.low": "Muxxy waits for its checks." },
  details: { text: "", wordings: { "casual.low": "Pull request #1213 is open. Muxxy waits for its checks." },
    refs: [{ type: "pull_request", label: "#1213", address: "https://github.com/o/r/pull/1213" }] },
  ...extra,
}) as never;

test("a fuller details sentence that holds the shown one is drawn once, with its refs as links", () => {
  show(<div data-testid="line"><Said served={full({ raw: "Pull request #1213 is open. Muxxy waits for its checks.", raw_by: "muxxy" })} /></div>);
  const container = screen.getByTestId("line");
  expect(container.textContent).toBe("Pull request #1213 is open. Muxxy waits for its checks.");
  expect(screen.getByRole("link", { name: "#1213" }).getAttribute("href")).toBe("https://github.com/o/r/pull/1213");
  expect(screen.queryByTestId("said-details")).toBeNull();
  saysOnce(container);
});

test("a sentence inside a line and one on its own line agree on the words", () => {
  const { unmount } = show(<p data-testid="line"><Said inline served={full({})} /></p>);
  const inline = screen.getByTestId("line").textContent;
  unmount();
  show(<div data-testid="line"><Said served={full({})} /></div>);
  expect(inline).toBe("Pull request #1213 is open. Muxxy waits for its checks.");
  expect(screen.getByTestId("line").textContent).toBe(inline);
});

const SEE = { name: "See the text as written" };
const MERGE = 'GitHub PUT /repos/o/r/pulls/4/merge answered 405: {"message":"Pull Request is not mergeable"}';

test("a sentence inside a line that say() rewrote opens the text as written from a button after its words", async () => {
  show(<p data-testid="line">The merge failed: <Said raw={MERGE} inline /></p>);
  const line = screen.getByTestId("line");
  expect(line.textContent).toBe("The merge failed: GitHub refused it.");
  expect(screen.queryByTestId("said-details")).toBeNull();
  fireEvent.click(within(line).getByRole("button", SEE));
  expect((await screen.findByTestId("said-details")).textContent).toBe(MERGE);
});

test("a sentence inside a line that say() left nothing of says where its words are, with the same button", async () => {
  const raw = '{"message": "Bad credentials"}';
  show(<p data-testid="line">The last read failed: <Said raw={raw} inline /></p>);
  const line = screen.getByTestId("line");
  expect(line.textContent).toBe("The last read failed: See the text as written.");
  fireEvent.click(within(line).getByRole("button", SEE));
  expect((await screen.findByTestId("said-details")).textContent).toBe(raw);
});

test("a sentence cut at a number of lines cuts only its words, and its button comes after them, outside the cut", async () => {
  show(<p data-testid="line">The merge failed: <Said raw={MERGE} inline lines={3} /></p>);
  const line = screen.getByTestId("line");
  expect(line.textContent).toBe("The merge failed: GitHub refused it.");
  const words = screen.getByTestId("said-words");
  expect(words.hasAttribute("data-line-clamp")).toBe(true);
  expect(words.style.getPropertyValue("--text-line-clamp")).toBe("3");
  const button = within(line).getByRole("button", SEE);
  expect(words.contains(button)).toBe(false);
  expect(words.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  fireEvent.click(button);
  expect((await screen.findByTestId("said-details")).textContent).toBe(MERGE);
});

test("a sentence on its own line cut at a number of lines cuts its words and keeps the text as written under Details", () => {
  show(<div data-testid="line"><Said raw={MERGE} lines={2} /></div>);
  const words = screen.getByText("GitHub refused it.");
  expect(words.style.getPropertyValue("--text-line-clamp")).toBe("2");
  expect(words.contains(screen.getByTestId("said-details"))).toBe(false);
});

test("a sentence on its own line that say() left nothing of keeps the text as written under Details", () => {
  show(<div data-testid="line"><Said raw='{"message": "Bad credentials"}' /></div>);
  expect(screen.getByTestId("line").textContent).toContain("See the text as written.");
  expect(screen.getByTestId("said-details").textContent).toContain("Bad credentials");
});

test("text as written that differs from the sentence only in case, stops or tone has no fold", () => {
  const { unmount } = show(<p data-testid="line">Waiting: <Said raw="the owner does not want it yet" inline /></p>);
  expect(screen.getByTestId("line").textContent).toBe("Waiting: The owner doesn't want it yet.");
  expect(screen.queryByRole("button")).toBeNull();
  unmount();
  show(<Said raw="the owner does not want it yet" />);
  expect(screen.queryByTestId("said-details")).toBeNull();
});

test("a fuller sentence for a sentence inside a line opens from the same button", async () => {
  show(<p data-testid="line"><Said inline served={{
    raw: "", wordings: { "casual.low": "Muxxy merges it once its checks pass." },
    details: { text: "", wordings: { "casual.low": "The review found nothing to fix." } },
  } as never} /></p>);
  expect(screen.getByTestId("line").textContent).toBe("Muxxy merges it once its checks pass.");
  fireEvent.click(screen.getByRole("button", SEE));
  expect((await screen.findByTestId("said-full")).textContent).toBe("The review found nothing to fix.");
});

test("a served text with no sentence of its own shows its full sentence", () => {
  show(<div data-testid="line"><Said served={{ raw: "", wordings: { "casual.low": "" }, details: { text: "", wordings: { "casual.low": "The review found nothing to fix." } } } as never} /></div>);
  expect(screen.getByTestId("line").textContent).toBe("The review found nothing to fix.");
  expect(screen.queryByTestId("said-details")).toBeNull();
});

test("a sentence inside a control draws no button of its own, since a button cannot hold another", () => {
  const { container } = show(<>
    <button type="button" data-testid="in-button">Try 1: <Said raw={MERGE} inline /></button>
    <table><tbody><tr role="button" tabIndex={0} data-testid="in-row"><td><Said raw={MERGE} inline /></td></tr></tbody></table>
  </>);
  expect(screen.getByTestId("in-button").textContent).toBe("Try 1: GitHub refused it.");
  expect(screen.getByTestId("in-row").textContent).toBe("GitHub refused it.");
  expect(container.querySelectorAll("button button, [role=button] button")).toHaveLength(0);
});

test("a raw Muxxy wrote is not shown, and one an outside system wrote is", () => {
  const { unmount } = show(<div data-testid="line"><Said served={full({ raw: "checks pending: 3 of 5", raw_by: "muxxy" })} /></div>);
  expect(screen.getByTestId("line").textContent).not.toContain("checks pending");
  unmount();
  show(<Said served={full({ raw: "HTTP 502 from the host", raw_by: "outside" })} />);
  expect(screen.getByTestId("said-details").textContent).toContain("HTTP 502 from the host");
});

test("a value with no mark keeps the raw text under Details", () => {
  show(<Said served={full({ raw: "checks pending: 3 of 5" })} />);
  expect(screen.getByTestId("said-details").textContent).toContain("checks pending: 3 of 5");
});

test("a details sentence that adds other words stays under Details", () => {
  show(<Said served={{
    raw: "", wordings: { "casual.low": "Muxxy merges it once its checks pass." },
    details: { text: "", wordings: { "casual.low": "The review found nothing to fix." } },
  } as never} />);
  expect(screen.getByTestId("said-full").textContent).toBe("The review found nothing to fix.");
});
