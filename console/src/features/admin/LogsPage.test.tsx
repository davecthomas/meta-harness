import { createEvent, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { fakeTime, pass } from "../../testClock";
import { LogsPage } from "./LogsPage";

afterEach(() => {
  vi.unstubAllGlobals();
});

const START = "2026-11-09T09:00:00+00:00";
const line = (message: string, time: string, id = message) => ({ time, service: "mh-worker", severity: "ERROR", message, entry: { insertId: id } });
const answer = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
const page = (entries: unknown[], next: string | null = null) => answer({ units: ["mh-worker", "edge"], entries, next, start: START, end: null });

function show(at = "/sysadmin/logs") {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[at]}>
        <LogsPage />
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("the Logs page reads entries with its filters and opens the whole entry", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    return page([line("Run failed.", "2026-11-09T10:00:00Z", "x1")]);
  });
  show("/sysadmin/logs?q=t-1&minutes=1440");

  expect(await screen.findByText("Run failed.")).toBeTruthy();
  // It opens on warnings and errors, with the search and range its link named.
  expect(asked.some((u) => u.includes("severity=WARNING") && u.includes("q=t-1") && u.includes("minutes=1440"))).toBe(true);
  fireEvent.change(screen.getByLabelText("Search"), { target: { value: "timeout" } });
  await waitFor(() => expect(asked.some((u) => u.includes("q=timeout") && u.includes("minutes=1440"))).toBe(true));
  fireEvent.click(screen.getByText("Run failed."));
  expect(await screen.findByText(/"insertId": "x1"/)).toBeTruthy();
});

test("a new search keeps the entries shown until its page lands, and reads no older page for them", async () => {
  const asked: string[] = [];
  let release!: () => void;
  const out = new Promise<void>((done) => (release = done));
  vi.stubGlobal("fetch", async (url: string) => {
    asked.push(url);
    if (url.includes("q=timeout")) {
      await out;
      return page([line("Timed out.", "2026-11-09T10:01:00Z")]);
    }
    if (url.includes("page=t1")) return page([line("Older line.", "2026-11-09T09:30:00Z")]);
    return page([line("Kept line.", "2026-11-09T10:00:00Z")], "t1");
  });
  show();

  expect(await screen.findByText("Older line.")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Search"), { target: { value: "timeout" } });
  await waitFor(() => expect(asked.some((u) => u.includes("q=timeout"))).toBe(true));
  expect(screen.getByText("Kept line.")).toBeTruthy();
  expect(screen.getByText("Older line.")).toBeTruthy();
  release();
  expect(await screen.findByText("Timed out.")).toBeTruthy();
  expect(screen.queryByText("Kept line.")).toBeNull();
  expect(screen.queryByText("Older line.")).toBeNull();
  // The older page was read for the first search only: none with the new search and the old start.
  expect(asked.filter((u) => u.includes("page=t1"))).toHaveLength(1);
});

test("a row opens its entry from the keyboard: it takes focus, and Enter or Space opens it", async () => {
  vi.stubGlobal("fetch", () => page([line("Run failed.", "2026-11-09T10:00:00Z", "x1"), line("Run passed.", "2026-11-09T09:59:00Z", "x2")]));
  show();

  const row = await screen.findByRole("button", { name: /Run failed\./ });
  expect(row.tagName).toBe("TR");
  expect(row.getAttribute("tabindex")).toBe("0");
  expect(row.getAttribute("aria-haspopup")).toBe("dialog");
  row.focus();
  expect(document.activeElement).toBe(row);
  fireEvent.keyDown(row, { key: "Enter" });
  expect(await screen.findByText(/"insertId": "x1"/)).toBeTruthy();
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  await waitFor(() => expect(screen.queryByText(/"insertId": "x1"/)).toBeNull());

  const next = screen.getByRole("button", { name: /Run passed\./ });
  const space = createEvent.keyDown(next, { key: " " });
  fireEvent(next, space);
  // Space opens it and does not scroll the list.
  expect(space.defaultPrevented).toBe(true);
  expect(await screen.findByText(/"insertId": "x2"/)).toBeTruthy();
});

test("older entries load at the end of the list, and stay while Follow adds the newest", async () => {
  fakeTime();
  const asked: URL[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    const at = new URL(url, "http://console.test");
    asked.push(at);
    if (at.searchParams.get("page") === "t1") return page([line("Older line.", "2026-11-09T09:30:00Z")]);
    if (at.searchParams.get("start")) return page([line("Newest line.", "2026-11-09T10:05:00Z"), line("New line.", "2026-11-09T10:00:00Z")], "f1");
    return page([line("New line.", "2026-11-09T10:00:00Z")], "t1");
  });
  show();

  expect(await screen.findByText("New line.")).toBeTruthy();
  // The list ends on screen, so the next older page is read, with the start the first read used.
  expect(await screen.findByText("Older line.")).toBeTruthy();
  expect(await screen.findByText(/No older entries in this time range/)).toBeTruthy();
  const older = asked.find((u) => u.searchParams.get("page") === "t1")!;
  expect(older.searchParams.get("start")).toBe(START);
  expect(older.searchParams.get("severity")).toBe("WARNING");

  fireEvent.click(screen.getByLabelText("Follow"));
  await pass(5000);
  expect(await screen.findByText("Newest line.")).toBeTruthy();
  // Follow read only the newest page and kept every older entry, each once.
  const followed = asked.filter((u) => u.searchParams.get("start") && !u.searchParams.get("page"));
  expect(followed.length).toBeGreaterThan(0);
  expect(screen.getByText("Older line.")).toBeTruthy();
  expect(screen.getAllByText("New line.")).toHaveLength(1);
  expect(asked.filter((u) => u.searchParams.get("page") === "f1")).toHaveLength(0);
});

test("a long list draws only the rows on screen", async () => {
  const many = Array.from({ length: 500 }, (_, n) => line(`Entry ${n}.`, new Date(Date.UTC(2026, 10, 9, 10) - n * 1000).toISOString()));
  vi.stubGlobal("fetch", () => page(many));
  show();

  expect(await screen.findByText("Entry 0.")).toBeTruthy();
  expect(screen.queryByText("Entry 499.")).toBeNull();
  expect(screen.getByTestId("log-list").querySelectorAll("tbody tr").length).toBeLessThan(80);
});

test("when Google's limit is reached the page says so and keeps what has loaded", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url.includes("page=t1")) {
      return answer({ detail: "Google's limit of 60 log reads a minute for this project is reached. The entries shown stay." }, 409);
    }
    return page([line("Kept line.", "2026-11-09T10:00:00Z")], "t1");
  });
  show();

  expect(await screen.findByText(/60 log reads a minute/)).toBeTruthy();
  expect(screen.getByText("Kept line.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Read older entries" })).toBeTruthy();
});

test("after empty older pages, Read older entries asks Cloud Logging again for the next page", async () => {
  // Cloud Logging answers empty pages that keep the same token while it searches further back.
  let pressed = false;
  const older: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    if (!url.includes("page=e")) return page([line("Newest line.", "2026-11-09T10:00:00Z")], "e");
    older.push(pressed ? "after" : "before");
    return pressed ? page([line("Older line.", "2026-11-09T08:00:00Z")]) : page([], "e");
  });
  show();

  const more = await screen.findByRole("button", { name: "Read older entries" });
  expect(screen.queryByText("Older line.")).toBeNull();
  pressed = true;
  fireEvent.click(more);

  expect(await screen.findByText("Older line.")).toBeTruthy();
  expect(older).toContain("after");
  expect(screen.getByText("Newest line.")).toBeTruthy();
});

test("after empty older pages, a refused read shows its error and the press reads again", async () => {
  // Empty pages keep the same token, then Cloud Logging refuses the read after the press, then answers.
  let state: "empty" | "refuse" | "answer" = "empty";
  vi.stubGlobal("fetch", (url: string) => {
    if (!url.includes("page=e")) return page([line("Newest line.", "2026-11-09T10:00:00Z")], "e");
    if (state === "refuse") return answer({ detail: "Google's limit of 60 log reads a minute for this project is reached. The entries shown stay." }, 409);
    return state === "answer" ? page([line("Older line.", "2026-11-09T08:00:00Z")]) : page([], "e");
  });
  show();

  const more = await screen.findByRole("button", { name: "Read older entries" });
  state = "refuse";
  fireEvent.click(more);
  // The earlier empty answer is not taken: the error shows, and the button stays to read again.
  expect(await screen.findByText(/60 log reads a minute/)).toBeTruthy();
  await new Promise((done) => setTimeout(done, 200));
  expect(screen.getByText(/60 log reads a minute/)).toBeTruthy();
  expect(screen.getByRole("button", { name: "Read older entries" })).toBeTruthy();
  expect(screen.queryByText("Reading older entries")).toBeNull();

  state = "answer";
  fireEvent.click(screen.getByRole("button", { name: "Read older entries" }));
  expect(await screen.findByText("Older line.")).toBeTruthy();
  await waitFor(() => expect(screen.queryByText(/60 log reads a minute/)).toBeNull());
});

test("Model calls show every call, and filter by a person and a repo picked from their lists", async () => {
  const asked: string[] = [];
  const call = { time: "2026-11-09T10:00:00Z", service: "model-calls", severity: "INFO", message: "dave@example.com, acme/web, claude:claude-sonnet-5-5, $0.0035", entry: { insertId: "c1" } };
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url.includes("/v1/admin/users")) return answer({ users: [{ email: "dave@example.com", role: "admin" }] });
    if (url.includes("/v1/repos")) return answer({ repos: [{ name: "acme/web" }] });
    return answer({ units: ["mh-worker", "edge", "model-calls"], entries: [call], next: null, start: START, end: null });
  });
  show();

  expect(await screen.findByTitle(call.message)).toBeTruthy();
  // No person or repo until Model calls is picked: only model calls name them.
  expect(screen.queryByRole("combobox", { name: "Person" })).toBeNull();
  fireEvent.click(screen.getByRole("combobox", { name: "Service" }));
  fireEvent.click(await screen.findByRole("option", { name: "Model calls", hidden: true }));
  // Model calls open on every call, failed or not.
  await waitFor(() => expect(asked.some((u) => u.includes("unit=model-calls") && !u.includes("severity="))).toBe(true));

  fireEvent.click(await screen.findByRole("combobox", { name: "Person" }));
  fireEvent.click(await screen.findByRole("option", { name: "dave@example.com", hidden: true }));
  fireEvent.click(screen.getByRole("combobox", { name: "Repo" }));
  fireEvent.click(await screen.findByRole("option", { name: "acme/web", hidden: true }));
  await waitFor(() => expect(asked.some((u) => u.includes("user=dave%40example.com") && u.includes("repo=acme%2Fweb"))).toBe(true));

  // Another service drops the person and the repo from the read.
  fireEvent.click(screen.getByRole("combobox", { name: "Service" }));
  fireEvent.click(await screen.findByRole("option", { name: "edge", hidden: true }));
  await waitFor(() => expect(asked.at(-1)).toContain("unit=edge"));
  expect(asked.at(-1)).not.toContain("user=");
  expect(screen.queryByRole("combobox", { name: "Person" })).toBeNull();
});
