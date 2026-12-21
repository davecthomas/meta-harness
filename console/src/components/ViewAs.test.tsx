// Created by the meta-harness in run t-a121fd1a4dff:run-8 on harness:pi-lean/claude:claude-opus-5-5.

import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../theme";
import { ViewAsBanner } from "./ViewAs";

afterEach(() => vi.unstubAllGlobals());

test("Back to sysadmin view is busy from the press, and a refusal says why in the strip", async () => {
  let answer!: (response: Response) => void;
  vi.stubGlobal("fetch", () => new Promise<Response>((done) => (answer = done)));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <ViewAsBanner view="user" />
      </MemoryRouter>
    </MantineProvider>,
  );
  const back = screen.getByRole("button", { name: "Back to sysadmin view" });

  fireEvent.click(back);
  // In the same frame as the press, before any answer.
  expect(back.getAttribute("aria-busy")).toBe("true");

  await act(async () => answer(new Response(JSON.stringify({ detail: "Only a sysadmin can switch views" }), { status: 403 })));
  const strip = await screen.findByTestId("view-as-banner");
  expect(strip.textContent).toContain("Could not switch back (Only a sysadmin can switch views)");
  expect(strip.textContent).toContain("Press the button again, or sign out and sign in.");
  expect(back.getAttribute("aria-busy")).toBeNull();
});

test("Show celebration plays each milestone's celebration with a sample line, and sends nothing", async () => {
  const sent: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    sent.push(url);
    return Promise.resolve(new Response("{}", { status: 404 }));
  });
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: false, media: query, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }));
  render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        <ViewAsBanner view="user" />
      </MemoryRouter>
    </MantineProvider>,
  );

  fireEvent.click(screen.getByRole("button", { name: "Show celebration" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "First pull request merged" }));
  const merged = await screen.findByTestId("celebrate");
  expect(merged.getAttribute("data-kind")).toBe("first_merge");
  expect(merged.textContent).toContain("Your first pull request on Muxxy merged: Sample pull request");
  expect(merged.querySelector(".celebrate-piece")).toBeTruthy();
  expect(merged.querySelector("a"), "the sample links nowhere").toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByTestId("celebrate")).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Show celebration" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "First goal met" }));
  const met = await screen.findByTestId("celebrate");
  expect(met.getAttribute("data-kind")).toBe("first_goal_met");
  expect(met.textContent).toContain("You met your first goal on Muxxy: Sample goal");
  expect(sent, "a preview sends nothing and marks no notice seen").toEqual([]);
});

test.each([["user", "a regular user"], ["muxxy_dev", "a Muxxy dev"]] as const)("the strip names the view it is on: %s", (view, named) => {
  render(<MantineProvider theme={theme}><MemoryRouter><ViewAsBanner view={view} /></MemoryRouter></MantineProvider>);
  expect(screen.getByTestId("view-as-banner").textContent).toContain(`You are viewing Muxxy as ${named}.`);
});

test("the strip's list plays the Trusted celebration, with a sample that links nowhere", async () => {
  vi.stubGlobal("fetch", () => Promise.reject(new Error("a preview sends nothing")));
  render(<MantineProvider theme={theme} env="test"><MemoryRouter><ViewAsBanner view="muxxy_dev" /></MemoryRouter></MantineProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Show celebration" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Trusted Muxxy dev" }));
  const shown = await screen.findByTestId("celebrate");
  expect(shown.getAttribute("data-kind")).toBe("trusted");
  expect(shown.textContent).toContain("You are a trusted Muxxy dev.");
  expect(shown.querySelector("a")).toBeNull();
});

test("with reduced motion the preview shows still, with no confetti", async () => {
  vi.stubGlobal("fetch", () => Promise.reject(new Error("a preview sends nothing")));
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query.includes("reduce"), media: query, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }));
  render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        <ViewAsBanner view="user" />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Show celebration" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "First goal met" }));
  const shown = await screen.findByTestId("celebrate");
  expect(shown.hasAttribute("data-still")).toBe(true);
  expect(shown.querySelector(".celebrate-piece")).toBeNull();
});
