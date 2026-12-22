import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { PullRequestPick, pullOf, type PullPick } from "./PullRequestPick";
import type { OpenPull } from "../../api";
import { theme } from "../../theme";

const PULL: OpenPull = { number: 12, url: "https://github.com/o/a/pull/12", title: "Fix the login", author: "dana", branch: "dana/login", draft: false, updated_at: "", offered: true, why_not: "" };
const FORK: OpenPull = { ...PULL, number: 14, url: "https://github.com/o/a/pull/14", title: "Add exports", offered: false, why_not: "It comes from a fork, so Muxxy cannot push to its branch." };

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

function Harness({ repo = "o/a", start = null }: { repo?: string; start?: PullPick | null }) {
  const [pull, setPull] = useState<PullPick | null>(start);
  return (
    <MantineProvider theme={theme}>
      <PullRequestPick repo={repo} value={pull} onChange={setPull} />
      <output data-testid="value">{pull ? `${pull.repo}#${pull.number}` : ""}</output>
    </MantineProvider>
  );
}

afterEach(() => vi.unstubAllGlobals());

test("a pull request's address reads into its repo and number, and anything else into none", () => {
  expect(pullOf("https://github.com/o/a/pull/12", "Fix")).toEqual({ repo: "o/a", number: 12, url: "https://github.com/o/a/pull/12", title: "Fix" });
  expect(pullOf("https://github.com/o/a/issues/12")).toBeNull();
});

test("the repo's open pull requests are offered, and one Muxxy cannot work on shows why and cannot be picked", async () => {
  vi.stubGlobal("fetch", vi.fn(() => respond({ repo: "o/a", pulls: [PULL, FORK] })));
  render(<Harness />);

  fireEvent.click(await screen.findByTestId("pull-pick"));
  const fork = await screen.findByText(/#14 Add exports \(dana\): It comes from a fork/);
  expect(fork.closest("[data-combobox-disabled]")).toBeTruthy();
  fireEvent.click(screen.getByText("#12 Fix the login (dana)"));

  await waitFor(() => expect(screen.getByTestId("value").textContent).toBe("o/a#12"));
});

test("when the list cannot be read, the field says why and takes a pasted address", async () => {
  vi.stubGlobal("fetch", vi.fn(() => respond({ detail: "GitHub did not answer." }, 502)));
  render(<Harness />);

  const typed = await screen.findByTestId("pull-typed");
  expect(screen.getByTestId("read-failed")).toBeTruthy();
  fireEvent.change(typed, { target: { value: "https://github.com/o/a/pull/7" } });

  await waitFor(() => expect(screen.getByTestId("value").textContent).toBe("o/a#7"));
});

test("a pick from another repo is cleared once the repo changes", async () => {
  vi.stubGlobal("fetch", vi.fn(() => respond({ repo: "o/b", pulls: [] })));
  render(<Harness repo="o/b" start={{ repo: "o/a", number: 12, url: "https://github.com/o/a/pull/12", title: "Fix" }} />);

  await waitFor(() => expect(screen.getByTestId("value").textContent).toBe(""));
});
