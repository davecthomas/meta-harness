import { act, cleanup, render } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { playRound } from "../brand/camo";
import { useChanges } from "../changes";
import { retries } from "../client";
import { forget } from "../data";
import { won } from "../wins";
import { Logo } from "./Logo";

vi.mock("../brand/camo", () => ({ playRound: vi.fn() }));

let ends: (() => void)[] = [];
const rounds = vi.mocked(playRound);

function motion(reduced: boolean) {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: reduced && query.includes("reduce"), addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }));
}
const settled = () => act(() => new Promise<void>((done) => setTimeout(done, 0)));

beforeEach(() => {
  ends = [];
  rounds.mockReset();
  rounds.mockImplementation(() => new Promise<void>((done) => ends.push(done)));
  motion(false);
});
afterEach(() => {
  cleanup();
  forget();
  vi.unstubAllGlobals();
});

test("a met goal or a merged pull request on the console's stream plays the header's logo", async () => {
  let send!: (line: unknown) => void;
  vi.stubGlobal("EventSource", class {
    onopen: (() => void) | null = null;
    onerror: (() => void) | null = null;
    addEventListener(_: string, heard: (message: { data: string }) => void) {
      send = (line) => heard({ data: JSON.stringify(line) });
    }
    close() {}
  });
  retries.baseMs = 0;
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ base: "https://edge.test", ticket: "t1" }), { status: 200 })));
  function Header() {
    useChanges(true);
    return <Logo height={53} />;
  }
  render(<MantineProvider><Header /></MantineProvider>);
  await vi.waitFor(() => expect(send).toBeTruthy());
  act(() => send({ position: 1, event_type: "goal_changed", goal_id: "g-1", changes: ["goal"], win: false }));
  act(() => send({ position: 2, event_type: "goal_met", goal_id: "g-1", changes: ["goal", "needs"], win: true }));
  await vi.waitFor(() => expect(rounds).toHaveBeenCalledTimes(1));
  // The logo with the name: this browser gives neither a size.
  const [host, name] = rounds.mock.calls[0];
  expect(name).toBe("lockup");
  expect(host.querySelector("img")!.getAttribute("src")).toContain("muxxy-lockup.svg");
});

test("wins during a round play one more round after it, and leaving the page ends the round", async () => {
  const page = render(<MantineProvider><Logo height={53} /></MantineProvider>);
  won();
  await vi.waitFor(() => expect(rounds).toHaveBeenCalledTimes(1));
  won();
  won();
  await settled();
  expect(rounds).toHaveBeenCalledTimes(1);
  ends[0]();
  await vi.waitFor(() => expect(rounds).toHaveBeenCalledTimes(2));
  ends[1]();
  await settled();
  expect(rounds).toHaveBeenCalledTimes(2);

  won();
  await vi.waitFor(() => expect(rounds).toHaveBeenCalledTimes(3));
  const signal = rounds.mock.calls[2][2];
  expect(signal.aborted).toBe(false);
  page.unmount();
  expect(signal.aborted).toBe(true);
});

test("with reduced motion the logo stays still at a win", async () => {
  motion(true);
  render(<MantineProvider><Logo height={53} /></MantineProvider>);
  won();
  await settled();
  expect(rounds).not.toHaveBeenCalled();
});
