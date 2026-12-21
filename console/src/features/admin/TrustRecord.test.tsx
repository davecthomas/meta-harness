import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { TrustChange, TrustEntry, TrustRecordAnswer } from "../../api";
import { forget } from "../../data";
import { theme } from "../../theme";
import { UsersPage } from "./UsersPage";

// The Trust column of the Users page and the record it opens, over a planner that keeps the record and works out the
// level and the score as it answers.

afterEach(() => {
  vi.unstubAllGlobals();
  forget();
});

const DEV = "ana@example.com";
const user = (email: string, role: string, more: object = {}) => ({ email, role, status: "active", invited_by: "edge", invited_at: "2026-11-01T10:00:00Z", last_sign_in_at: null, ...more });
const entry = (id: number, outcome: string, more: Partial<TrustEntry> = {}): TrustEntry => ({
  id, outcome, task_id: `t-${id}`, title: `Change ${id}`, change: `https://github.com/o/r/pull/${id}`, why: "spot_check", reason: "", decided_by: "dave@example.com", yolo: false, at: `2026-11-1${id}T10:00:00Z`, counts: true, ...more,
});
const change = (id: number, reviewed_by: string | null, reverted = false): TrustChange => ({ change: `https://github.com/o/r/pull/${id}`, task_id: `t-${id}`, title: `Change ${id}`, reviewed_by, merged_at: `2026-11-1${id}T11:00:00Z`, reverted });

const RECORD: TrustRecordAnswer = {
  email: DEV, level: "trusted", share: 80, bar: 80,
  entries: [entry(5, "approved", { yolo: true }), entry(4, "sent_back", { reason: "The total is wrong", why: "not_trusted" }), entry(3, "approved"), entry(2, "approved"), entry(1, "approved", { why: "new_dev" })],
  changes: [change(6, null), change(5, "dave@example.com"), change(3, "dave@example.com"), change(2, "dave@example.com"), change(1, "dave@example.com")],
};

// The planner: the record it holds, and what it answers a mark, a mark's removal and a new start.
function planner(first: TrustRecordAnswer) {
  let kept = first;
  const sent: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const answer = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
    if (url === "/v1/me") return answer({ identity: "dave@example.com", roles: ["operator", "admin"] });
    if (url === "/v1/admin/users") return answer({ users: [user("dave@example.com", "admin"), user(DEV, "muxxy_dev", { trust_level: kept.level, trust_share: kept.share }), user("pat@example.com", "user")] });
    if (url === "/v1/admin/invite-domains") return answer({ domains: [] });
    if (!url.startsWith(`/v1/admin/users/${encodeURIComponent(DEV)}/trust`)) return answer({ detail: "not stubbed" }, 404);
    if (method === "GET") return answer(kept);
    sent.push(`${method} ${url.split("/trust/")[1]}`);
    const id = /reverts\/t-(\d+)$/.exec(url)?.[1];
    if (!id) kept = { ...kept, level: "new", share: null, entries: [entry(8, "started_over", { task_id: null, title: null, change: null, why: null, counts: false }), ...kept.entries.map((one) => ({ ...one, counts: false }))] };
    else {
      const marks = method === "POST";
      const added = entry(marks ? 7 : 8, marks ? "reverted" : "mark_removed", { task_id: `t-${id}`, title: `Change ${id}`, change: `https://github.com/o/r/pull/${id}`, why: null, counts: marks });
      const old = kept.entries.map((one) => (one.outcome === "reverted" && !marks ? { ...one, counts: false } : one));
      kept = { ...kept, level: marks ? "reviewed" : "trusted", share: marks ? 67 : 80, entries: [added, ...old], changes: kept.changes.map((one) => (one.task_id === `t-${id}` ? { ...one, reverted: marks } : one)) };
    }
    return answer(kept);
  });
  render(<MantineProvider theme={theme} env="test"><MemoryRouter><UsersPage /></MemoryRouter></MantineProvider>);
  return sent;
}

// The table's row, as a wide screen shows it: the same row is a card on a phone.
const row = (testId: string) => within(screen.getByRole("dialog", { name: /^Trust record of/ })).getByTestId(testId);
async function opened(record: TrustRecordAnswer = RECORD) {
  const sent = planner(record);
  const dev = await screen.findByTestId(`user-${DEV}`);
  fireEvent.click(within(dev).getByRole("button", { name: new RegExp(`trust record of ${DEV}$`) }));
  await screen.findByRole("region", { name: "Changes that count" });
  return sent;
}
async function goAhead(press: HTMLElement, title: string, go: string) {
  fireEvent.click(press);
  const asks = await screen.findByRole("dialog", { name: title });
  fireEvent.click(within(asks).getByRole("button", { name: go }));
}

test("the Trust column names each Muxxy dev's level and score, and is empty for everyone else", async () => {
  planner(RECORD);
  const dev = await screen.findByTestId(`user-${DEV}`);
  expect(screen.getAllByRole("columnheader").map((head) => head.textContent).slice(0, 4)).toEqual(["User", "Role", "Trust", "Status"]);
  expect(within(dev).getAllByRole("cell")[2].textContent).toBe("Trusted80%");
  for (const email of ["dave@example.com", "pat@example.com"]) {
    expect(within(screen.getByTestId(`user-${email}`)).getAllByRole("cell")[2].textContent).toBe("");
    expect(within(screen.getByTestId(`card-user-${email}`)).queryByText("Trust")).toBeNull();
  }
  expect(within(screen.getByTestId(`card-user-${DEV}`)).getByText("Trust")).toBeTruthy();
});

test("a dev with no score has a level with no number, and a record with nothing in it", async () => {
  await opened({ email: DEV, level: "new", share: null, bar: 80, entries: [], changes: [] });
  expect(within(screen.getByTestId(`user-${DEV}`)).getAllByRole("cell")[2].textContent).toBe("New");
  const dialog = screen.getByRole("dialog");
  expect(dialog.textContent).toContain("NewNo score yetChanges that countNone yetMerged with no reviewNone");
  expect(within(dialog).queryByTestId("trust-score")).toBeNull();
  expect(within(dialog).queryByRole("button", { name: "Start over" })).toBeNull();
});

test("the record shows the score against the bar and, for each change that counts, its outcome, why, who and when", async () => {
  await opened();
  expect(screen.getByRole("dialog").textContent).toContain("Last 5 entries: 4 approved, 1 sent back");
  expect(screen.getByTestId("trust-score").textContent).toBe("80%Trusted at 80%");
  const counted = screen.getByRole("region", { name: "Changes that count" });
  expect(within(counted).getAllByRole("columnheader").map((head) => head.textContent).filter(Boolean)).toEqual(["Change", "Outcome", "Why it was reviewed", "Decided by", "When"]);
  const cells = (id: string) => within(row(id)).getAllByRole("cell").map((cell) => cell.textContent);
  expect(cells("entry-5").slice(0, 4)).toEqual(["Change 5PR #5", "Approved", "Spot check", "dave@example.com, by YOLO"]);
  expect(cells("entry-4").slice(0, 4)).toEqual(["Change 4PR #4", "Sent backThe total is wrong", "Not trusted yet", "dave@example.com"]);
  expect(cells("entry-1")[2]).toBe("New dev");
  // A change that was sent back never merged, so there is nothing to mark.
  expect(within(row("entry-4")).queryByRole("button")).toBeNull();
});

test("the record lists the dev's merges with no review apart, each with its Mark as reverted", async () => {
  await opened();
  const unread = screen.getByRole("region", { name: "Merged with no review" });
  expect(within(unread).getAllByRole("row")).toHaveLength(2);
  expect(row("unreviewed-t-6").textContent).toContain("Change 6PR #6");
  // On its own line, with all of it the link, in both tables and on a phone's cards.
  for (const id of ["entry-5", "unreviewed-t-6", "card-entry-5", "card-unreviewed-t-6"]) {
    const link = within(row(id)).getByRole("link", { name: /^PR #\d$/ });
    expect(link.previousElementSibling?.tagName, id).toBe("P");
    expect(link.parentElement?.textContent, id).toMatch(/^Change \dPR #\d$/);
  }
  expect(within(row("unreviewed-t-6")).getByRole("button", { name: "Mark as reverted" })).toBeTruthy();
});

test("the record says what its entries were, so a change that was approved and then reverted is not told as two", async () => {
  await opened({ ...RECORD, level: "reviewed", share: 75, entries: [entry(7, "reverted", { task_id: "t-3" }), entry(3, "approved"), entry(2, "approved"), entry(1, "approved"), entry(5, "sent_back", { counts: false })] });
  expect(screen.getByRole("dialog").textContent).toContain("Last 4 entries: 3 approved, 1 reverted");
});

test("a record of one entry says what it was", async () => {
  await opened({ ...RECORD, share: 100, entries: [entry(1, "approved")] });
  expect(screen.getByRole("dialog").textContent).toContain("Last entry: approved");
});

test("Mark as reverted asks first, adds an entry, and moves the level and the score on the Users page too", async () => {
  const sent = await opened();
  fireEvent.click(within(row("unreviewed-t-6")).getByRole("button", { name: "Mark as reverted" }));
  const asks = await screen.findByRole("dialog", { name: "Mark this change as reverted?" });
  expect(sent, "nothing is sent before the person goes ahead").toEqual([]);
  fireEvent.click(within(asks).getByRole("button", { name: "Mark as reverted" }));

  await waitFor(() => expect(row("entry-7").textContent).toContain("Reverted"));
  expect(sent).toEqual(["POST reverts/t-6"]);
  expect(screen.getByTestId("trust-score").textContent).toBe("67%Trusted at 80%");
  await waitFor(() => expect(within(screen.getByTestId(`user-${DEV}`)).getAllByRole("cell")[2].textContent).toBe("Reviewed67%"));
});

test("a mark can be removed, and the removal is an entry too", async () => {
  const sent = await opened({ ...RECORD, level: "reviewed", share: 67, entries: [entry(7, "reverted", { task_id: "t-3", title: "Change 3", change: "https://github.com/o/r/pull/3", why: null }), ...RECORD.entries], changes: RECORD.changes.map((one) => (one.task_id === "t-3" ? { ...one, reverted: true } : one)) });
  // The marked change has one button, on its newest entry.
  expect(within(row("entry-3")).queryByRole("button")).toBeNull();
  await goAhead(within(row("entry-7")).getByRole("button", { name: "Remove the mark" }), "Remove the reverted mark?", "Remove the mark");

  await waitFor(() => expect(sent).toEqual(["DELETE reverts/t-3"]));
  fireEvent.click(await screen.findByRole("button", { name: "Show what does not count (2)" }));
  expect(row("entry-8").textContent).toContain("Mark removed");
  expect(row("entry-7").textContent).toContain("Reverted");
  // It merged and is unmarked, so it may be marked again.
  expect(within(row("entry-3")).getByRole("button", { name: "Mark as reverted" })).toBeTruthy();
});

test("Start over puts the dev back at New, and keeps what was counted", async () => {
  const sent = await opened();
  await goAhead(screen.getByRole("button", { name: "Start over" }), "Start this trust record over?", "Start over");
  await waitFor(() => expect(sent).toEqual(["POST start-over"]));
  const dialog = await screen.findByRole("dialog", { name: /^Trust record of/ });
  await waitFor(() => expect(dialog.textContent).toContain("No score yet"));
  expect(within(dialog).getByRole("region", { name: "Changes that count" }).textContent).toContain("None yet");
  expect(within(dialog).getByRole("button", { name: "Show what does not count (6)" })).toBeTruthy();
});
