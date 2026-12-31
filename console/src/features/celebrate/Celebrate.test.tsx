import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { changed, forget } from "../../data";
import { theme } from "../../theme";
import { wear } from "../../brand/skin";
import { roundSeconds } from "../../brand/skinClock";
import { Celebrate, CONFETTI, LANDS_SECONDS, SKIN, STAYS_SECONDS } from "./Celebrate";
import type { Notice } from "./api";

// A milestone due is celebrated once: the octopus comes down and throws confetti over one line that links to it,
// and a send marks it seen, so no page shows it again.

// jsdom draws no skin: these see that it is asked for.
vi.mock("../../brand/skin", () => ({ wear: vi.fn(() => Promise.resolve(null)) }));

afterEach(() => {
  vi.mocked(wear).mockClear();
  vi.unstubAllGlobals();
  forget();
});

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

function motion(reduced: boolean) {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: reduced && query.includes("reduce"), media: query, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }));
}

const merged: Notice = {
  key: "first_merge",
  kind: "first_merge",
  says: "Your first pull request on Muxxy merged:",
  label: "Add the CSV export",
  link: "https://github.com/acme/app/pull/7",
  celebrate: true,
  due_at: "2026-12-20T10:00:00Z",
};
const met: Notice = { ...merged, key: "first_goal_met", kind: "first_goal_met", says: "You met your first goal on Muxxy:", label: "CSV export", link: "/goals/g-1" };

// The planner's notices for the signed-in person: a send marks one seen and answers the rest.
function planner(due: Notice[]) {
  const marked: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me/notices") return respond({ notices: due });
    if (url === "/v1/me/notices/seen") {
      const key: string = JSON.parse(String(init?.body)).key;
      marked.push(key);
      due = due.filter((n) => n.key !== key);
      return respond({ notices: due });
    }
    return respond({ detail: "not stubbed" }, 404);
  });
  return marked;
}

// The end of one of the drop's animations, as the browser sends it.
function ends(node: Element, animationName: string) {
  const event = new Event("animationend", { bubbles: true });
  Object.defineProperty(event, "animationName", { value: animationName });
  act(() => {
    node.dispatchEvent(event);
  });
}

function page() {
  return render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        <Celebrate />
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("a due milestone is celebrated with the octopus, confetti and a line that links to it, and marked seen at once", async () => {
  motion(false);
  const marked = planner([merged]);
  const first = page();

  const shown = await screen.findByTestId("celebrate");
  expect(shown.getAttribute("data-kind")).toBe("first_merge");
  expect(within(shown).getByRole("img", { name: "Muxxy octopus" }).querySelector("svg path")).toBeTruthy();
  expect(within(shown).getByTestId("celebrate-confetti").querySelectorAll(".celebrate-piece")).toHaveLength(CONFETTI.length);
  expect(within(shown).getByRole("status").textContent).toMatch(/^Congratulations!Your first pull request on Muxxy merged:/);
  const link = within(shown).getByRole("link", { name: "Add the CSV export" });
  expect(link.getAttribute("href")).toBe("https://github.com/acme/app/pull/7");
  await waitFor(() => expect(marked).toEqual(["first_merge"]));

  // It stays until it is closed, and once marked seen, no page shows it again: not this one, and not the next.
  await act(() => changed({ kinds: ["notices"] }));
  expect(screen.getByTestId("celebrate")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByTestId("celebrate")).toBeNull();
  await act(() => changed({ kinds: ["notices"] }));
  expect(screen.queryByTestId("celebrate")).toBeNull();
  first.unmount();
  forget();
  page();
  await waitFor(() => expect(marked).toEqual(["first_merge"]));
  expect(screen.queryByTestId("celebrate")).toBeNull();
});

test("the octopus goes through one whole round of its camouflage between landing and leaving", async () => {
  motion(false);
  planner([merged]);
  page();
  const octopus = within(await screen.findByTestId("celebrate")).getByRole("img", { name: "Muxxy octopus" });
  await waitFor(() => expect(wear).toHaveBeenCalledTimes(1));
  const asked = vi.mocked(wear).mock.calls[0][0];
  expect(octopus.contains(asked.host)).toBe(true);
  expect(asked).toMatchObject(SKIN);
  expect(SKIN.pace.first).toBe(LANDS_SECONDS);
  expect(roundSeconds(SKIN.pace)).toBeLessThanOrEqual(STAYS_SECONDS);
});

test("a Muxxy dev's first time at Trusted is celebrated once, with a link to their level", async () => {
  motion(false);
  const trusted: Notice = { ...merged, key: "trusted", kind: "trusted", says: "You are a trusted Muxxy dev. Your changes to Muxxy now merge on their own at YOLO.", label: "Your trust level", link: "/settings#trust" };
  const marked = planner([trusted]);
  const first = page();
  const shown = await screen.findByTestId("celebrate");
  expect(shown.textContent).toContain("You are a trusted Muxxy dev.");
  expect(shown.textContent, "it names no score").not.toMatch(/\d/);
  expect(within(shown).getByRole("link", { name: "Your trust level" }).getAttribute("href")).toBe("/settings#trust");
  await waitFor(() => expect(marked).toEqual(["trusted"]));
  first.unmount();
  forget();
  page();
  await act(() => changed({ kinds: ["notices"] }));
  expect(screen.queryByTestId("celebrate")).toBeNull();
  expect(marked).toEqual(["trusted"]);
});

test("two due milestones show one after the other, and Escape closes one", async () => {
  motion(false);
  const marked = planner([merged, met]);
  page();
  expect((await screen.findByTestId("celebrate")).getAttribute("data-kind")).toBe("first_merge");
  fireEvent.keyDown(window, { key: "Escape" });
  await waitFor(() => expect(screen.getByTestId("celebrate").getAttribute("data-kind")).toBe("first_goal_met"));
  // A goal is a page of the console: its link opens it here.
  expect(screen.getByRole("link", { name: "CSV export" }).getAttribute("href")).toBe("/goals/g-1");
  await waitFor(() => expect(marked).toEqual(["first_merge", "first_goal_met"]));
});

test("it leaves when its flight back up ends, and the next due one shows; its landing and the confetti end nothing", async () => {
  motion(false);
  planner([merged, met]);
  page();
  const drop = await screen.findByTestId("celebrate-drop");
  expect(drop.style.getPropertyValue("--leaves")).toBe("8.9s");
  ends(drop, "celebrate-drop");
  ends(screen.getByTestId("celebrate-confetti").querySelector(".celebrate-piece")!, "celebrate-throw");
  ends(screen.getByRole("status"), "celebrate-leave");
  expect(screen.getByTestId("celebrate").getAttribute("data-kind")).toBe("first_merge");
  ends(drop, "celebrate-leave");
  await waitFor(() => expect(screen.getByTestId("celebrate").getAttribute("data-kind")).toBe("first_goal_met"));
});

test("a milestone that comes due while the page is open is celebrated when its person's console is told", async () => {
  motion(false);
  let due: Notice[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me/notices") return respond({ notices: due });
    if (url === "/v1/me/notices/seen") return respond({ notices: [] });
    return respond({ detail: "not stubbed" }, 404);
  });
  page();
  await act(() => changed({ kinds: ["notices"] }));
  expect(screen.queryByTestId("celebrate")).toBeNull();
  due = [met];
  await act(() => changed({ kinds: ["notices"] }));
  expect((await screen.findByTestId("celebrate")).getAttribute("data-kind")).toBe("first_goal_met");
});

test("with reduced motion the octopus and the line show still, with no confetti", async () => {
  motion(true);
  const frames = vi.fn();
  vi.stubGlobal("requestAnimationFrame", frames);
  planner([merged]);
  page();
  const shown = await screen.findByTestId("celebrate");
  expect(shown.hasAttribute("data-still")).toBe(true);
  expect(screen.queryByTestId("celebrate-confetti")).toBeNull();
  expect(shown.querySelector(".celebrate-piece")).toBeNull();
  expect(within(shown).getByRole("img", { name: "Muxxy octopus" }).querySelector("svg path")).toBeTruthy();
  expect(wear, "its skin holds still too").not.toHaveBeenCalled();
  expect(within(shown).getByRole("link", { name: "Add the CSV export" })).toBeTruthy();
  expect(frames).not.toHaveBeenCalled();
  // It fades out when it leaves.
  ends(screen.getByTestId("celebrate-drop"), "celebrate-fade");
  expect(screen.queryByTestId("celebrate")).toBeNull();
});

test("a notice that is not celebrated draws no celebration", async () => {
  motion(false);
  const marked = planner([{ ...merged, key: "goal_stopped:g-1", kind: "goal_stopped", celebrate: false }]);
  page();
  await act(() => changed({ kinds: ["notices"] }));
  expect(screen.queryByTestId("celebrate")).toBeNull();
  expect(marked).toEqual([]);
});

// A sysadmin stopped one of the person's goals (planner/goal_moves.py stop): the notice says why and links to the goal.
const stopped: Notice = {
  key: "goal_stopped:g-1:2026-12-20T10:00:00+00:00",
  kind: "goal_stopped",
  says: 'The Muxxy sysadmin stopped this goal for this reason: "It spends far more than its issues need."',
  label: "CSV export",
  link: "/goals/g-1",
  celebrate: false,
  due_at: "2026-12-20T10:00:00Z",
};

test("a notice the person closes shows plainly with its line and its link, and stays on every page until they close it", async () => {
  motion(false);
  const marked = planner([stopped]);
  const first = page();

  const shown = await screen.findByTestId("notice");
  expect(shown.getAttribute("data-kind")).toBe("goal_stopped");
  expect(shown.textContent).toContain(stopped.says);
  expect(within(shown).getByRole("link", { name: "CSV export" }).getAttribute("href")).toBe("/goals/g-1");
  expect(screen.queryByTestId("celebrate")).toBeNull();
  expect(document.querySelector(".celebrate-piece")).toBeNull();

  // Shown, it is marked nothing: the next page on any device shows it again.
  await act(() => changed({ kinds: ["notices"] }));
  expect(marked).toEqual([]);
  first.unmount();
  forget();
  page();
  const again = await screen.findByTestId("notice");

  // Closed, it is marked seen, and no page shows it again.
  fireEvent.click(within(again).getByRole("button", { name: "Close" }));
  await waitFor(() => expect(marked).toEqual([stopped.key]));
  await waitFor(() => expect(screen.queryByTestId("notice")).toBeNull());
  await act(() => changed({ kinds: ["notices"] }));
  expect(screen.queryByTestId("notice")).toBeNull();
});

test("a close that fails says so beside the notice, which stays", async () => {
  motion(false);
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/me/notices") return respond({ notices: [stopped] });
    if (url === "/v1/me/notices/seen") return respond({ detail: "the notices could not be saved. Try again" }, 409);
    return respond({ detail: "not stubbed" }, 404);
  });
  page();
  fireEvent.click(within(await screen.findByTestId("notice")).getByRole("button", { name: "Close" }));
  expect((await screen.findByTestId("action-failed")).textContent).toContain("could not be saved");
  expect(screen.getByTestId("notice")).toBeTruthy();
});
