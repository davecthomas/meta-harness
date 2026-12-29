import { MantineProvider } from "@mantine/core";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { AccessProvider, accessOf, type Level } from "../../access";
import { CHECK_FIRST } from "../../action";
import { changed, streamIs } from "../../data";
import { dateTimeWithZone } from "../../display";
import { theme } from "../../theme";
import { chatroomApi as api, type CleanupThread, type DecisionDraft, type Entry, type Offer, type Room, type Written } from "./api";
import { ChatroomPage } from "./ChatroomPage";
import { Cleanup } from "./Cleanup";
import { blank, fieldError } from "./Composer";
import { Drafts } from "./drafts";

const at = "2026-12-02T10:00:00Z";
const ticket = { repo_id: "github:12", repo_name: "kite/tickets" };
const parcel = { repo_id: "github:13", repo_name: "kite/parcels" };
const room: Room = {
  revision: 1, categories: ["Reliability", "Security"], repos: [ticket, parcel], agents_available: false,
  generation: 3, enabled: false, model: "model-a", next_check: at, tasks: [], agents: [], problem: null,
  day: { limit_usd: 1, remaining_usd: 0.75, resets_at: at },
  month: { limit_usd: 5, remaining_usd: 4, resets_at: at },
};
const entry: Entry = {
  ...ticket, id: "a", root_id: "a", parent_id: null, at, seq: 1, kind: "message", subject: "Printing tickets",
  text: "Did the printer restart?", category: "Reliability", topic: "Receipt loss",
  evidence: "", alternative: "", why: "", seat: null, ask: null, note_type: null, task_id: null,
  state: null, verdict: null, verdict_choices: [], proposal_id: null, replaces_id: null, replaced_by: null,
  pair: null, source_role: null, reply_state: null,
};
const proposal: Entry = {
  ...entry, kind: "proposal", id: "p", parent_id: "a", seq: 2, state: "open", verdict_choices: ["accept", "decline"],
  text: "Retry once.", alternative: "Ask the clerk.", why: "Most jobs finish.",
};
const reply = (seq: number): Entry => ({ ...entry, id: `reply-${seq}`, seq, parent_id: "a", text: `Reply number ${seq}` });
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
async function logProposal() {
  const post = await screen.findByText(proposal.text, { selector: ".chat-text" });
  return within(post.closest("article")!).getByRole("button", { name: "Log ADR" });
}
const fill = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
async function choose(label: string, name: string, area = document.body) {
  const picker = await within(area).findByLabelText(label, { selector: "input" });
  fireEvent.click(picker);
  const options = within(document.getElementById(picker.getAttribute("aria-controls")!)!);
  fireEvent.click(await options.findByRole("option", { name, hidden: true }));
}
const confirm = async (name: string) => {
  const dialog = await screen.findByRole("dialog");
  await act(async () => { fireEvent.click(within(dialog).getByRole("button", { name })); });
};

function Where() {
  const here = useLocation();
  return <div data-testid="where">{here.pathname + here.search}</div>;
}

function show(rows: Entry[] = [entry], options: Partial<Room> = {}, from = "/chatroom", chatroom: Level = "change") {
  const state = { ...room, ...options };
  const paths: string[] = [];
  const sends: { path: string; body: Record<string, unknown> }[] = [];
  const searches: Record<string, unknown>[] = [];
  const form: DecisionDraft = { problem: "Turn on agents to have the ADR agent write this decision.", model: "model-a", adds: true, file: "AGENTS.md", draft: null, writing: false, failed: null };
  const service = {
    rows, paths, sends, searches, state, form, down: false, writeStatus: 200,
    threads: [] as CleanupThread[], previewStatus: 200, offers: [] as Offer[],
    respond(path: string, init: RequestInit) {
      paths.push(path);
      const url = new URL(path, "http://console.test");
      const body = JSON.parse(String(init.body ?? "{}"));
      if (url.pathname === "/v1/repos") return json({ repos: [ticket, parcel].map((repo) => ({ name: repo.repo_name })) });
      if (url.pathname === "/v1/chatroom/room") return service.down ? json({}, 404) : json(state);
      if (url.pathname === "/v1/chatroom/offers") return json({ offers: service.offers, revision: 1 });
      if (url.pathname === "/v1/repo-decisions") return json({ repos: [{ repo: ticket.repo_name, file: "AGENTS.md", decisions: [{ id: "d-3", title: "Print once" }] }] });
      if (url.pathname.endsWith("/draft") && !init.method) return json(service.form);
      if (url.pathname === "/v1/chatroom/cleanup" && !init.method) return json({ threads: service.threads }, service.previewStatus);
      const search = url.pathname === "/v1/chatroom/search";
      if (search) searches.push(body);
      if (init.method && !search) {
        sends.push({ path, body });
        if (path === "/v1/chatroom/cleanup" && init.method === "POST") {
          if (service.writeStatus !== 200) return json({ detail: "A thread changed. Nothing was deleted." }, service.writeStatus);
          const deleted = body.threads.map((thread: CleanupThread) => thread.root_id);
          service.rows = service.rows.filter((row) => !deleted.includes(row.root_id));
          service.threads = service.threads.filter((thread) => !deleted.includes(thread.root_id));
          service.offers = service.offers.filter((offer) => !deleted.includes(offer.thread.root_id));
          return json({ deleted });
        }
        if (service.writeStatus !== 200) return json({ detail: "The post could not be saved." }, service.writeStatus);
        if (path.endsWith("/decision")) {
          service.offers = service.offers.filter((offer) => !path.includes(`/entries/${offer.entry.id}/`));
          return json({ decision: entry, affected: [] });
        }
        if (path.endsWith("/agents")) return json({ ...state, enabled: body.enabled, generation: state.generation + 1 });
        if (path.endsWith("/agents/retry")) return json({ ...state, problem: null, setup_failed: false });
        return json(entry);
      }
      const q = search ? body : Object.fromEntries(url.searchParams);
      const root = service.rows.find((row) => row.id === q.thread_of)?.root_id;
      const matches = service.rows.filter((e) => q.thread_of
        ? e.root_id === root
        : (!q.repo_id || e.repo_id === q.repo_id) && (!q.category || e.category === q.category)
          && (!q.kind || e.kind === q.kind) && (q.view !== "log" || e.kind !== "message"));
      const latest = Math.max(0, ...matches.map((e) => e.seq));
      const through = Number(q.through ?? latest);
      let entries = matches.filter((e) => e.seq <= through).sort((a, b) => b.seq - a.seq);
      if (q.view === "discussions" && !q.thread_of) entries = entries.filter((e, i) => entries.findIndex((other) => e.root_id === other.root_id) === i);
      entries = entries.filter((e) => !q.before || e.seq < Number(q.before));
      return json({
        entries: entries.slice(0, 30), through, before: entries.length > 30 ? entries[29].seq : null,
        newer_count: matches.filter((e) => e.seq > through).length, thread_seq: latest, revision: latest,
      });
    },
  };
  vi.stubGlobal("fetch", async (path: string, init: RequestInit) => service.respond(path, init));
  render(<MantineProvider theme={theme} env="test"><MemoryRouter initialEntries={[from]}>
    <AccessProvider value={accessOf({ areas: { chatroom } })}><ChatroomPage /></AccessProvider><Where />
  </MemoryRouter></MantineProvider>);
  return service;
}

// The discussions are behind a button, unless the address names one.
async function discuss(...given: Parameters<typeof show>) {
  const service = show(...given);
  await act(async () => { fireEvent.click(await screen.findByRole("button", { name: "Show discussions" })); });
  return service;
}

afterEach(() => vi.unstubAllGlobals());

const agents = [
  { seat: 1, name: "Pip", voice: "Enthusiast" },
  { seat: 2, name: "Flint", voice: "Skeptic", skill: "Ask for the missing test." },
  { seat: 3, name: "Snip", voice: "Minimalist" },
  { seat: 4, name: "Quill", voice: "Historian" },
];
const active = { agents_available: true, enabled: true, agents };
const written: Written = {
  id: "w-1", view: "ready", question: null, title: "A clerk confirms each reprint", stands: "Nothing prints twice by itself.",
  why: "One order got two tickets.", rule: "Ask the clerk before a second print.", heading: "Printing", points: ["One test showed it."],
  said_by: null, file: "AGENTS.md", unread: false, lines: [{ number: 4, text: "Retry a failed print twice." }, { number: 9, text: "Print at once." }],
  decisions: [{ id: "d-1", title: "Retry each print", decided_at: at, replaced: false }, { id: "d-2", title: "Print at night", decided_at: at, replaced: true }],
  provenance: { model_version: "claude-opus-5-5-1", at, request_id: "call-1", fell_back: false } as Written["provenance"],
};
const offer: Offer = {
  entry, posts: 3, writing: false, draft: written, adds: true, file: "AGENTS.md", seen: 5,
  thread: { root_id: "a", seen: 5, personal: true, decision: false, draft: "stamp" },
};
const other = { ...entry, ...parcel, id: "b", root_id: "b", seq: 4, subject: "Shipping", text: "Check shipping labels." };
const being: Offer = { ...offer, entry: other, draft: null, writing: true, posts: 1, thread: { ...offer.thread, root_id: "b" } };

// Draws the page with decisions to approve, and returns the card of the first.
async function offered(offers: Offer[], options: Partial<Room> = {}, chatroom: Level = "change") {
  const service = show([entry, reply(5), other], { ...active, ...options }, "/chatroom", chatroom);
  service.offers = offers;
  const cards = await screen.findAllByRole("article");
  return { service, cards, card: within(cards[0]) };
}

test("the page opens on the decisions to approve, with the discussions behind a button", async () => {
  const { service, cards, card } = await offered([offer, being]);
  expect(cards).toHaveLength(2);
  expect(screen.getByRole("heading", { name: "Decisions to approve (2)" })).toBeTruthy();
  expect(screen.getByRole("link", { name: "Approved decisions" }).getAttribute("href")).toBe("/repos?tab=adr");
  expect(card.getByRole("heading", { name: written.title })).toBeTruthy();
  expect(card.getByText("Decision:").parentElement?.textContent).toBe(`Decision: ${written.stands}`);
  expect(card.getByText("Why:").parentElement?.textContent).toBe(`Why: ${written.why}`);
  expect(card.getByText(dateTimeWithZone(at), { selector: "time" }).parentElement?.textContent).toContain(ticket.repo_name);
  expect(card.getAllByRole("button").map((button) => button.textContent)).toEqual(expect.arrayContaining(["Approve", "Delete"]));
  expect(card.getByText("More detail").closest("details")?.open).toBe(false);
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("button", { name: "New thread" })).toBeNull();
  expect(service.paths.some((path) => path.startsWith("/v1/chatroom/entries"))).toBe(false);
  await act(async () => { click("Show discussions"); });
  expect(await screen.findByRole("button", { name: "New thread" })).toBeTruthy();
  click("Hide discussions");
  expect(screen.queryByRole("button", { name: "New thread" })).toBeNull();
});

test("More detail holds the rule, what was weighed, what it replaces and the model, and opens the discussion", async () => {
  const { card } = await offered([{ ...offer, entry: other, posts: 1 }]);
  const detail = within(card.getByText("More detail").closest("details")!);
  expect(detail.getByText("Rule for AGENTS.md, under Printing")).toBeTruthy();
  expect(detail.getByText(written.rule)).toBeTruthy();
  expect(detail.getByText(written.points[0])).toBeTruthy();
  const replaced = detail.getByText("Replaces").parentElement!.textContent;
  for (const one of ["Retry each print", "Print at night", "Retry a failed print twice.", "Print at once."]) expect(replaced).toContain(one);
  expect(detail.getByTestId("model-call").textContent).toContain("claude-opus-5-5-1");
  await act(async () => { fireEvent.click(detail.getByText("Read the discussion (1 post)")); });
  expect(await screen.findByRole("heading", { name: "Shipping", level: 2 })).toBeTruthy();
  await waitFor(() => expect(document.activeElement?.id).toBe("chat-b"));
});

test("reading another card's discussion keeps a reply someone started, even while the discussions are hidden", async () => {
  await offered([offer, { ...offer, entry: other }]);
  const read = async (posts: number) => act(async () => { fireEvent.click(screen.getAllByText("Read the discussion (3 posts)")[posts]); });
  await read(0);
  fireEvent.click(within((await screen.findByText("Reply number 5")).closest("article")!).getByRole("button", { name: "Reply" }));
  fill("Message", "Half a thought");
  click("Hide discussions");
  await read(1);
  expect(await screen.findByRole("heading", { name: "Shipping", level: 2 })).toBeTruthy();
  await read(0);
  expect(await screen.findByDisplayValue("Half a thought")).toBeTruthy();
});

test("Approve saves the draft its owner read into the repo's ADR, in place of all it goes against", async () => {
  const { service, card } = await offered([offer]);
  await act(async () => { fireEvent.click(card.getByRole("button", { name: "Approve" })); });
  expect(service.sends).toEqual([{ path: "/v1/chatroom/entries/a/decision", body: {
    draft: "w-1", add: true, replaces: ["d-1"], lines: [4, 9], seen: 5, request_id: expect.any(String),
  } }]);
  expect(await screen.findByText("Nothing to approve.")).toBeTruthy();
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("a second press after a lost answer sends the same approval", async () => {
  const { service, card } = await offered([offer]);
  service.writeStatus = 502;
  await act(async () => { fireEvent.click(card.getByRole("button", { name: "Approve" })); });
  expect((await screen.findByRole("alert")).textContent).toContain(CHECK_FIRST);
  service.writeStatus = 200;
  await act(async () => { fireEvent.click(card.getByRole("button", { name: "Approve" })); });
  expect(service.sends).toHaveLength(2);
  expect(service.sends[1]).toEqual(service.sends[0]);
});

test("where a person can't add to the repo's ADR, the card says the decision stays in Agent Chat", async () => {
  const { service, card } = await offered([{ ...offer, adds: false }]);
  expect(card.getByText("This decision will stay in Agent Chat. You can't add decisions to kite/tickets.")).toBeTruthy();
  expect(card.queryByText("Replaces")).toBeNull();
  await act(async () => { fireEvent.click(card.getByRole("button", { name: "Approve" })); });
  expect(service.sends[0].body).toMatchObject({ draft: "w-1", add: false });
});

test("Delete asks first, then sends exactly the thread it was shown and closes its discussion", async () => {
  const { service, card } = await offered([offer, being]);
  await act(async () => { fireEvent.click(card.getByText("Read the discussion (3 posts)")); });
  await screen.findByText("Reply number 5");
  fireEvent.click(card.getByRole("button", { name: "Delete" }));
  expect(await screen.findByText(/deletes the decision and its whole discussion/)).toBeTruthy();
  expect(service.sends).toEqual([]);
  await confirm("Delete");
  expect(service.sends).toEqual([{ path: "/v1/chatroom/cleanup", body: { threads: [offer.thread], confirm: true } }]);
  await waitFor(() => expect(screen.queryByRole("heading", { name: written.title })).toBeNull());
  expect(screen.queryByText("Reply number 5")).toBeNull();
  expect(await screen.findByRole("heading", { name: "Shipping", level: 2 })).toBeTruthy();
});

test("a decision being written shows its subject and that the ADR agent is writing, with no Approve", async () => {
  const { service, card } = await offered([being]);
  expect(card.getByRole("heading", { name: "Shipping" })).toBeTruthy();
  expect(card.getByTestId("ai-typing").textContent).toContain("The ADR agent is writing this decision");
  expect(card.getAllByRole("button").map((button) => button.textContent)).toEqual(["Delete"]);
  service.offers = [{ ...being, writing: false, draft: written }];
  await act(() => changed({ kinds: ["chatroom"] }));
  expect(await card.findByRole("button", { name: "Approve" })).toBeTruthy();
  expect(card.queryByTestId("ai-typing")).toBeNull();
});

test("a person who may only read Agent Chat sees the decisions and no way to approve or delete one", async () => {
  const { card } = await offered([offer], {}, "read");
  expect(card.getByText("More detail")).toBeTruthy();
  expect(card.queryByRole("button", { name: /Approve|Delete/ })).toBeNull();
});

test("with nothing to approve, the page says what the architects are doing or asks to turn agents on", async () => {
  const service = show([], { ...active, activity: "waiting" });
  expect(await screen.findByText("Nothing to approve.")).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Decisions to approve" })).toBeTruthy();
  expect(screen.getByText(/following a task/)).toBeTruthy();
  service.state.enabled = false;
  await act(() => changed({ kinds: ["chatroom"] }));
  expect(await screen.findByText("Turn on agents to have your architects settle design choices.")).toBeTruthy();
  expect(screen.queryByText(/following a task/)).toBeNull();
});

const printer: CleanupThread = {
  root_id: "a", repo_name: ticket.repo_name, subject: "Printing tickets", at, seen: 4, posts: 2, text: entry.text,
  kind: "proposal", alternative: "Retry at the counter.", why: "A late receipt could print twice.",
  personal: false, decision: false, draft: "", second_repo_name: null,
};
const shipping: CleanupThread = {
  root_id: "b", repo_name: parcel.repo_name, subject: "Shipping", at, seen: 3, posts: 1, text: "Check shipping labels.",
  kind: "message", alternative: "", why: "", personal: false, decision: false, draft: "", second_repo_name: null,
};

test("cleanup is absent with read-only access and never loads a preview in the background", async () => {
  const service = await discuss([entry], {}, "/chatroom", "read");
  await screen.findByRole("article");
  expect(screen.queryByRole("button", { name: "Clean up" })).toBeNull();
  expect(service.paths).not.toContain("/v1/chatroom/cleanup");
});

test("cleanup previews the active repo without search filters and opens replies without selecting them", async () => {
  const service = await discuss([{ ...entry, seat: 1 }, { ...reply(4), seat: 2, kind: "insight", alternative: "Try another printer." }]);
  service.threads = [printer];
  fireEvent.click(await screen.findByRole("tab", { name: ticket.repo_name }));
  await choose("Kind", "Decision");
  fill("Search words", "private");
  click("Search");
  await screen.findByText("Nothing matches these filters.");
  expect(service.paths.some((path) => path.includes("cleanup"))).toBe(false);
  expect(screen.getByRole("button", { name: "About Clean up" })).toBeTruthy();
  click("Clean up");
  const preview = within(await screen.findByRole("dialog"));
  expect(preview.getByText(/every post, including yours, and all drafts, even unsent replies/)).toBeTruthy();
  expect(await preview.findByText(entry.text)).toBeTruthy();
  expect(preview.getByText(printer.alternative)).toBeTruthy();
  expect(preview.getByText(printer.why)).toBeTruthy();
  expect(preview.getByText(`${ticket.repo_name} · 2 posts · ${dateTimeWithZone(at)}`)).toBeTruthy();
  expect(service.paths.filter((path) => path.includes("cleanup"))).toEqual(["/v1/chatroom/cleanup?repo_id=github%3A12"]);
  fireEvent.click(preview.getByText("Read replies"));
  expect(await preview.findByText("Reply number 4")).toBeTruthy();
  expect(preview.getByText("Try another printer.")).toBeTruthy();
  expect(preview.queryByRole("checkbox", { checked: true })).toBeNull();
  expect(preview.getByRole<HTMLButtonElement>("button", { name: "Delete 0 threads" }).disabled).toBe(true);
  expect(service.sends).toEqual([]);
});

test("cleanup asks separately for the exact count, then deletes only the checked versions and closes the deleted discussion", async () => {
  const other = { ...entry, ...parcel, root_id: "b", id: "b", seq: 3, subject: shipping.subject, text: shipping.text, seat: 1 };
  const service = await discuss([{ ...entry, seat: 1 }, { ...reply(4), seat: 2 }, other]);
  service.threads = [printer, shipping];
  await screen.findByText("Reply number 4");
  click("Clean up");
  fireEvent.click(await screen.findByRole("button", { name: "Select all" }));
  expect(screen.getAllByRole("checkbox", { checked: true })).toHaveLength(2);
  click("Delete 2 threads");
  const question = await screen.findByRole("dialog", { name: "Permanently delete 2 threads?" });
  expect(within(question).getByText(/cancels pending replies and deletes decisions saved only in chat\. Repo ADRs stay\. You can't undo/)).toBeTruthy();
  fireEvent.click(within(question).getByRole("button", { name: "Cancel" }));
  click("Select none");
  expect(screen.queryByRole("checkbox", { checked: true })).toBeNull();
  fireEvent.click(screen.getByRole("checkbox", { name: printer.subject }));
  click("Delete 1 thread");
  expect(service.sends).toEqual([]);
  click("Delete permanently");
  await screen.findByText("Choose a discussion or start a new thread.");
  expect(service.sends).toEqual([{ path: "/v1/chatroom/cleanup", body: {
    threads: [{ root_id: "a", seen: 4, draft: "", personal: false, decision: false }], confirm: true,
  } }]);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByRole("button", { name: /Printing tickets/ })).toBeNull();
  expect(screen.getByRole("button", { name: /Shipping/ })).toBeTruthy();
});

test("Select all includes comparisons, personal posts, decisions and drafts without sending local text", async () => {
  const service = await discuss([{ ...entry, seat: 1 }, { ...reply(4), seat: 2 }]);
  service.threads = [
    { ...printer, personal: true, decision: true, draft: "stamp" },
    { ...shipping, second_repo_name: ticket.repo_name },
  ];
  const post = await screen.findByText("Reply number 4");
  fireEvent.click(within(post.closest("article")!).getByRole("button", { name: "Reply" }));
  fill("Message", "Private reply.");
  click("Cancel");
  click("Clean up");
  fireEvent.click(await screen.findByRole("button", { name: "Select all" }));
  expect(screen.getByRole("checkbox", { name: printer.subject, checked: true, description: /Your posts · Decision · ADR draft · Unsent draft/ })).toBeTruthy();
  expect(screen.getByRole("checkbox", { name: shipping.subject, checked: true, description: /Comparison · kite\/parcels \+ kite\/tickets/ })).toBeTruthy();
  click("Delete 2 threads");
  click("Delete permanently");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(service.sends[0].body.threads).toEqual([
    { root_id: "b", seen: 3, draft: "", personal: false, decision: false },
    { root_id: "a", seen: 4, draft: "stamp", personal: true, decision: true },
  ]);
});

test("cleanup refreshes decisions as well as chat", () => {
  const change = api.deleteChatThreads([{ root_id: "a", seen: 4, draft: "", personal: true, decision: true }]);
  expect(change.about.changes?.flatMap(({ kinds }) => kinds)).toEqual(expect.arrayContaining(["chatroom", "decision"]));
});

test("cleanup discards drafts only for the threads the server deleted", async () => {
  const drafts = new Drafts();
  drafts.text.set("reply:x", { ...blank(), root: "a", text: "Reply to a reply" });
  drafts.text.set("decision:a", { ...blank(), root: "a", why: "Audit trail" });
  drafts.text.set("reply:b", { ...blank(), root: "b", text: "Keep this" });
  drafts.text.set("new:all", { ...blank(), text: "New discussion" });
  drafts.replies.set("a", "x");
  drafts.replies.set("b", "b");
  vi.stubGlobal("fetch", async (_path: string, init: RequestInit) => json(init.method === "POST" ? { deleted: ["a"] } : { threads: [printer, shipping] }));
  render(<MantineProvider theme={theme} env="test">
    <AccessProvider value={accessOf({ areas: { chatroom: "change" } })}>
      <Cleanup scope="All repos" room={room} drafts={drafts} done={vi.fn()} />
    </AccessProvider>
  </MantineProvider>);
  click("Clean up");
  fireEvent.click(await screen.findByRole("checkbox", { name: printer.subject }));
  click("Delete 1 thread");
  click("Delete permanently");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect([...drafts.text.keys()]).toEqual(["reply:b", "new:all"]);
  expect([...drafts.replies]).toEqual([["b", "b"]]);
});

test("a refused cleanup keeps an unsent decision on an agent's insight", async () => {
  const service = await discuss([{ ...entry, kind: "insight", seat: 1 }]);
  service.threads = [printer];
  service.writeStatus = 409;
  fireEvent.click(await screen.findByRole("button", { name: "Log ADR" }));
  await screen.findByLabelText("Why");
  fill("Why", "We need an audit trail.");
  click("Cancel");
  click("Clean up");
  fireEvent.click(await screen.findByRole("checkbox", { name: printer.subject, description: /Unsent draft/ }));
  click("Delete 1 thread");
  click("Delete permanently");
  await screen.findByText("A thread changed. Nothing was deleted.");
  click("Cancel");
  click("Log ADR");
  expect(await screen.findByDisplayValue("We need an audit trail.")).toBeTruthy();
});

test.each([
  { seen: 6, posts: 3 }, { draft: "new-stamp" }, { personal: true }, { decision: true },
])("cleanup drops a pending confirmation when a checked thread changes: %j", async (change) => {
  const service = await discuss();
  service.threads = [printer, shipping];
  fireEvent.click(await screen.findByRole("button", { name: "Clean up" }));
  fireEvent.click(await screen.findByRole("button", { name: "Select all" }));
  click("Delete 2 threads");
  service.threads = [{ ...printer, ...change }, shipping];
  await act(() => changed({ kinds: ["chatroom"] }));
  expect(screen.queryByRole("button", { name: "Delete permanently" })).toBeNull();
  expect(screen.queryByRole("checkbox", { checked: true })).toBeNull();
  expect(service.sends).toEqual([]);
});

test("cleanup clears the whole selection when a checked thread leaves the list", async () => {
  const service = await discuss();
  service.threads = [printer, shipping];
  fireEvent.click(await screen.findByRole("button", { name: "Clean up" }));
  fireEvent.click(await screen.findByRole("button", { name: "Select all" }));
  service.threads = [shipping];
  await act(() => changed({ kinds: ["chatroom"] }));
  service.threads = [printer, shipping];
  await act(() => changed({ kinds: ["chatroom"] }));
  expect(screen.queryByRole("checkbox", { checked: true })).toBeNull();
  expect(service.sends).toEqual([]);
});

test.each([409, 422])("a cleanup refusal (%i) reloads the preview without retrying or keeping a hidden selection", async (status) => {
  const service = await discuss();
  service.threads = [printer, shipping];
  service.writeStatus = status;
  fireEvent.click(await screen.findByRole("button", { name: "Clean up" }));
  fireEvent.click(await screen.findByRole("button", { name: "Select all" }));
  click("Delete 2 threads");
  service.threads = [shipping];
  click("Delete permanently");
  await screen.findByText("A thread changed. Nothing was deleted.");
  await waitFor(() => expect(screen.queryByRole("checkbox", { name: printer.subject })).toBeNull());
  expect(screen.getByRole("checkbox", { checked: false })).toBe(screen.getByLabelText(shipping.subject));
  expect(service.sends).toHaveLength(1);
});

test("a failed preview refresh blocks deletion and retry starts with no selection", async () => {
  const service = await discuss();
  service.threads = [printer];
  fireEvent.click(await screen.findByRole("button", { name: "Clean up" }));
  fireEvent.click(await screen.findByRole("button", { name: "Select all" }));
  service.previewStatus = 404;
  await act(() => changed({ kinds: ["chatroom"] }));
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Select all" }).disabled).toBe(true);
  service.previewStatus = 200;
  await act(async () => { click("Try again"); });
  expect(screen.getByRole<HTMLInputElement>("checkbox", { checked: false }).disabled).toBe(false);
  expect(service.sends).toEqual([]);
});

test("a lost cleanup response clears the selection and tells the owner to check before retrying", async () => {
  const service = await discuss();
  service.threads = [printer];
  service.writeStatus = 502;
  fireEvent.click(await screen.findByRole("button", { name: "Clean up" }));
  fireEvent.click(await screen.findByRole("button", { name: "Select all" }));
  click("Delete 1 thread");
  click("Delete permanently");
  await screen.findByText(CHECK_FIRST);
  expect(screen.queryByRole("checkbox", { checked: true })).toBeNull();
  expect(service.sends).toHaveLength(1);
});

test("bulk cleanup sends all 501 previewed threads in one confirmed request", async () => {
  const service = await discuss();
  service.threads = Array.from({ length: 501 }, (_, i) => ({ ...shipping, root_id: `t-${i}`, subject: `Thread ${i}`, seen: 501 - i }));
  fireEvent.click(await screen.findByRole("button", { name: "Clean up" }));
  fireEvent.click(await screen.findByRole("button", { name: "Select all" }));
  expect(screen.getByLabelText<HTMLInputElement>("Thread 0").checked).toBe(true);
  expect(screen.getByLabelText<HTMLInputElement>("Thread 500").checked).toBe(true);
  click("Delete 501 threads");
  expect(await screen.findByRole("dialog", { name: "Permanently delete 501 threads?" })).toBeTruthy();
  expect(service.sends).toEqual([]);
  click("Delete permanently");
  await waitFor(() => expect(service.sends).toHaveLength(1));
  expect(service.sends[0].body.threads).toHaveLength(501);
});

test("a repo gets a tab with its first discussion and keeps it outside the current results", async () => {
  const service = await discuss([entry], { repos: [ticket] });
  await screen.findByRole("button", { name: "Reply" });
  expect(screen.getByRole("tab", { name: ticket.repo_name })).toBeTruthy();
  expect(screen.queryByRole("tab", { name: parcel.repo_name })).toBeNull();

  await choose("Kind", "Decision");
  await screen.findByText("Nothing matches these filters.");
  expect(screen.getByRole("tab", { name: ticket.repo_name })).toBeTruthy();
  service.state.repos = [ticket, parcel];
  await act(() => changed({ kinds: ["chatroom"] }));
  expect(await screen.findByRole("tab", { name: parcel.repo_name })).toBeTruthy();
});

test("repo tabs keep the category and private search applies all filters in the body", async () => {
  const service = await discuss([entry, proposal]);
  await screen.findByText("Receipt loss", { exact: false });
  expect(screen.queryByRole("button", { name: "Agents" })).toBeNull();
  await choose("Category", "Reliability");
  fireEvent.click(screen.getByRole("tab", { name: ticket.repo_name }));
  await choose("Kind", "Proposal");
  fill("Search words", "  LOST   Receipt ");
  click("Search");
  await waitFor(() => expect(service.searches).toEqual([{ words: "lost receipt", category: "Reliability", repo_id: ticket.repo_id, kind: "proposal", view: "log" }]));
  expect(service.paths.join(" ")).not.toMatch(/lost|receipt/i);
  expect(api.chatEntries({ view: "log", words: "lost" }).key).toBe(api.chatEntries({ view: "log", words: " LOST " }).key);
  expect(api.chatEntries({ view: "log", words: "lost" }, 9).key).not.toBe(api.chatEntries({ view: "log", words: "lost" }).key);
  await screen.findByText(proposal.text, { selector: ".chat-text" });
  await act(async () => { click("Clear filters"); });
  expect((screen.getByLabelText("Search words") as HTMLInputElement).value).toBe("");
  expect(screen.getByRole("tab", { name: "All repos" }).getAttribute("aria-selected")).toBe("true");
});

test("a new thread needs one repo but no labels, and the shortcut still asks first", async () => {
  const service = await discuss([], { repos: [] });
  await screen.findByText(/No messages yet/);
  expect(screen.getAllByRole("tab")).toEqual([screen.getByRole("tab", { name: "All repos" })]);
  click("New thread");
  click("Post");
  expect(screen.getByText("Choose a listed repo.")).toBeTruthy();
  expect(screen.getByText("Fill in Message.")).toBeTruthy();
  await choose("Repo", parcel.repo_name);
  fill("Message", "Print another?\nCheck first.");
  fireEvent.keyDown(screen.getByLabelText("Message"), { key: "Enter" });
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.keyDown(screen.getByLabelText("Message"), { key: "Enter", ctrlKey: true });
  expect(service.sends).toEqual([]);
  expect(await screen.findByText(/Add this to your room/)).toBeTruthy();
  await confirm("Post");
  expect(service.sends[0]).toEqual({ path: "/v1/chatroom/entries", body: {
    request_id: expect.any(String), repo: parcel.repo_name, kind: "message", text: "Print another?\nCheck first.",
  } });
});

test("switching repos and replying to another post keeps each draft under its own post", async () => {
  const service = await discuss([entry, reply(2), { ...entry, ...parcel, id: "b", root_id: "b", subject: "Shipping" }], { repos: undefined });
  const first = (await screen.findByText(entry.text, { selector: ".chat-text" })).closest("article")!;
  expect(screen.queryByLabelText("Message")).toBeNull();
  fireEvent.click(within(first).getByRole("button", { name: "Reply" }));
  fill("Message", "Ticket draft");
  fireEvent.click(screen.getByRole("tab", { name: parcel.repo_name }));
  fireEvent.click(await screen.findByRole("button", { name: "Reply" }));
  fill("Message", "Parcel draft");
  fireEvent.click(screen.getByRole("tab", { name: ticket.repo_name }));
  await screen.findByDisplayValue("Ticket draft");
  expect(service.paths.some((path) => new URL(path, "http://console.test").searchParams.get("repo_id") === ticket.repo_id)).toBe(true);
  const row = screen.getByText("Reply number 2").closest("article")!;
  fireEvent.click(within(row).getByRole("button", { name: "Reply" }));
  expect(within(row).getByLabelText("Message")).toBe(document.activeElement);
  fill("Message", "Answer to the second post");
  click("Cancel");
  expect(screen.queryByLabelText("Message")).toBeNull();
  expect(document.activeElement).toBe(within(row).getByRole("button", { name: "Reply" }));
  fireEvent.click(within(screen.getByText(entry.text, { selector: ".chat-text" }).closest("article")!).getByRole("button", { name: "Reply" }));
  expect(screen.getByDisplayValue("Ticket draft")).toBeTruthy();
  fireEvent.click(within(row).getByRole("button", { name: "Reply" }));
  click("Send");
  await waitFor(() => expect(service.sends).toHaveLength(1));
  expect(service.sends[0].body).toMatchObject({ repo: ticket.repo_name, parent_id: "reply-2", text: "Answer to the second post" });
  expect(service.sends[0].body).not.toHaveProperty("category");
});

test("new insight and proposal threads still need evidence and an alternative, each with its own request", async () => {
  const service = await discuss();
  fireEvent.click(await screen.findByRole("tab", { name: ticket.repo_name }));
  click("New thread");
  await choose("Kind", "Insight", screen.getByLabelText("Subject").closest<HTMLElement>(".chat-new")!);
  fill("What did you learn?", "No receipt.");
  fill("Why it matters", "We might print twice.");
  click("Save insight");
  expect(screen.getByText("Fill in Evidence.")).toBeTruthy();
  fill("Evidence", "Reconnect test");
  click("Save insight");
  await confirm("Save insight");
  expect(screen.queryByLabelText("Message")).toBeNull();
  click("New thread");
  await choose("Kind", "Proposal", screen.getByLabelText("Subject").closest<HTMLElement>(".chat-new")!);
  fill("What do you recommend?", "Show a warning.");
  fill("Why", "Avoid duplicates.");
  click("Post proposal");
  expect(screen.getByText("Fill in Alternative.")).toBeTruthy();
  fill("Alternative", "Retry automatically.");
  click("Post proposal");
  await confirm("Post proposal");
  expect(service.sends[0].body).toMatchObject({ kind: "insight", evidence: "Reconnect test", repo: ticket.repo_name });
  expect(service.sends[1].body).toMatchObject({ kind: "proposal", alternative: "Retry automatically.", repo: ticket.repo_name });
  expect(service.sends[0].body.request_id).not.toBe(service.sends[1].body.request_id);
});

test("text limits count characters and reject only the first one past the boundary", () => {
  for (const limit of [60, 80, 300, 600]) {
    expect(fieldError("🐙".repeat(limit), "Message", limit)).toBeUndefined();
    expect(fieldError("🐙".repeat(limit + 1), "Message", limit)).toContain(`to ${limit} characters.`);
  }
});

test("a lost answer keeps the draft, refreshes and uses the original request on retry", async () => {
  const service = await discuss();
  service.writeStatus = 502;
  fireEvent.click(await screen.findByRole("button", { name: "Reply" }));
  fill("Message", "Private reply");
  click("Send");
  expect((await screen.findByRole("alert")).textContent).toContain(CHECK_FIRST);
  expect(service.sends).toHaveLength(1);
  expect(screen.getByDisplayValue("Private reply")).toBeTruthy();
  service.writeStatus = 200;
  click("Send");
  await waitFor(() => expect(service.sends).toHaveLength(2));
  expect(service.sends[1]).toEqual(service.sends[0]);
});

test("an optional decision starts unselected, cancels without a send, then settles only its proposal", async () => {
  const service = await discuss([entry, proposal]);
  const settle = await logProposal();
  await act(async () => { fireEvent.click(settle); });
  expect(screen.queryByRole("radio", { checked: true })).toBeNull();
  click("Cancel");
  expect(document.activeElement).toBe(settle);
  expect(service.sends).toEqual([]);
  fireEvent.click(await logProposal());
  fireEvent.click(screen.getByRole("radio", { name: "Accept" }));
  await screen.findByText("Turn on agents to have the ADR agent write this decision.");
  fill("What stands now?", "Only retry unsent tickets.");
  fill("Why", "The printer forgets.");
  click("Save decision");
  await confirm("Save decision");
  expect(service.sends).toEqual([{ path: "/v1/chatroom/entries/p/decision", body: {
    request_id: expect.any(String), seen: 2, verdict: "accept", text: "Only retry unsent tickets.", why: "The printer forgets.",
  } }]);
  expect(await screen.findAllByRole("button", { name: "Reply" })).toHaveLength(2);
});

test("an objection during a ruling never silently updates the sequence the owner saw", async () => {
  const service = await discuss([entry, proposal]);
  const settle = await logProposal();
  await act(async () => { fireEvent.click(settle); });
  fireEvent.click(screen.getByRole("radio", { name: "Decline" }));
  fill("Why", "My reasons");
  service.rows.push(reply(3));
  await act(() => changed({ kinds: ["chatroom"] }));
  expect(await screen.findByText(/This thread changed/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Save decision" })).toBeNull();
  click("Open thread");
  await screen.findByText("Reply number 3");
  fireEvent.click(await logProposal());
  expect(await screen.findByDisplayValue("My reasons")).toBeTruthy();
  expect(service.sends).toEqual([]);
});

test("Log ADR works on posts, proposals and chat-only decisions, but never repeats a saved or declined decision", async () => {
  const decision: Entry = { ...entry, kind: "decision", id: "d", seq: 5, state: "accepted", verdict: "accept" };
  await discuss([entry, proposal, { ...proposal, id: "settled", seq: 3, state: "settled", verdict_choices: [] },
    { ...decision, id: "old", seq: 4, decision_id: null, text: "Only in the room." },
    { ...decision, decision_id: "repo-1", title: "Print once", rule: "Ask the clerk before a second print.", text: "In the ADR." },
    { ...decision, id: "no", seq: 6, state: "declined", verdict: "decline", decision_id: null, text: "Turned down." }]);
  await screen.findByText("In the ADR.");
  const button = (words: string) => within(screen.getByText(words).closest("article")!).queryByRole("button", { name: /decision|Settle|ADR/ })?.textContent;
  expect([entry.text, "Only in the room.", "In the ADR.", "Turned down."].map(button)).toEqual(["Log ADR", "Log ADR", undefined, undefined]);
  expect(screen.getAllByText(proposal.text).map((post) => within(post.closest("article")!).getByRole("button", { name: "Log ADR" }).textContent)).toEqual(["Log ADR", "Log ADR"]);
  const saved = within(screen.getByText("In the ADR.").closest("article")!);
  expect(saved.getByText("Print once")).toBeTruthy();
  expect(saved.getByText("Ask the clerk before a second print.")).toBeTruthy();
  expect(saved.getByRole("link", { name: "In kite/tickets's ADR" }).getAttribute("href")).toBe("/repos?tab=adr");
});

test("a post becomes a decision under itself, and its reply draft comes back after the save", async () => {
  const service = await discuss([entry]);
  fireEvent.click(await screen.findByRole("button", { name: "Reply" }));
  fill("Message", "Ticket draft");
  await act(async () => { fireEvent.click(await screen.findByRole("button", { name: "Log ADR" })); });
  const form = within(screen.getByRole("group", { name: "Log ADR" }));
  expect(form.getByText(/Turn on agents/).closest("article")?.id).toBe("chat-a");
  expect(screen.queryByLabelText("Message")).toBeNull();
  fill("What stands now?", "Print once.");
  fill("Why", "Paper costs.");
  click("Save decision");
  await confirm("Save decision");
  expect(service.sends[0]).toMatchObject({ path: "/v1/chatroom/entries/a/decision", body: { seen: 1, verdict: "accept", text: "Print once." } });
  await screen.findByDisplayValue("Ticket draft");
});

test("the ADR tab's link opens a decision's post in its thread, and the address then drops it", async () => {
  const other: Entry = { ...entry, id: "z", root_id: "z", seq: 9, subject: "Newest thread", text: "Another thread." };
  show([entry, { ...entry, id: "a-2", seq: 2, parent_id: "a", text: "The post it came from." }, other], {}, "/chatroom?post=a-2");
  const post = await screen.findByText("The post it came from.", { selector: ".chat-text" });
  await waitFor(() => expect(document.activeElement).toBe(post.closest("article")));
  await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/chatroom"));
  expect(screen.getByRole("button", { current: true }).textContent).toContain(entry.subject);
});

test("the ADR tab's link starts a proposal that names the decision, in its repo", async () => {
  const service = show([entry], {}, "/chatroom?change=d-3");
  expect((await screen.findByLabelText<HTMLTextAreaElement>("What do you recommend?")).value).toBe("Change this decision: Print once\n\n");
  expect(screen.getByLabelText<HTMLInputElement>("Subject").value).toBe("Print once");
  expect(screen.getByRole<HTMLInputElement>("combobox", { name: "Repo" }).value).toBe(ticket.repo_name);
  fill("Alternative", "Keep it.");
  fill("Why", "Paper costs.");
  click("Post proposal");
  await confirm("Post proposal");
  expect(service.sends[0]).toMatchObject({ path: "/v1/chatroom/entries", body: { kind: "proposal", repo: ticket.repo_name, subject: "Print once", text: "Change this decision: Print once" } });
  await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/chatroom"));
});

test("a link to a decision that no longer stands says so and leads to the current ones", async () => {
  show([entry], {}, "/chatroom?change=gone");
  expect(await screen.findByText(/Another decision replaced this one/)).toBeTruthy();
  expect(screen.getByRole("link", { name: "See the current decisions" }).getAttribute("href")).toBe("/repos?tab=adr");
});

test("a replaced target offers only decline, and the next proposal names the current decision", async () => {
  const old: Entry = { ...entry, kind: "decision", id: "old", state: "accepted", replaced_by: "current" };
  const service = await discuss([entry, old, { ...proposal, replaces_id: "old", verdict_choices: ["decline"] },
    { ...old, id: "current", seq: 4, replaces_id: "old", replaced_by: "newest" },
    { ...old, id: "newest", seq: 5, replaces_id: "current", replaced_by: null }]);
  const settle = await screen.findByRole("button", { name: "Decline proposal" });
  await act(async () => { fireEvent.click(settle); });
  expect(screen.getByRole("group", { name: "Decline proposal" })).toBeTruthy();
  expect(screen.queryByRole("radio", { name: "Accept" })).toBeNull();
  click("Cancel");
  await act(async () => { click("View current decision"); });
  expect(document.activeElement?.id).toBe("chat-newest");
  fireEvent.click(within(document.activeElement as HTMLElement).getByRole("button", { name: "Reply" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Propose a change to this decision" }));
  fill("What do you recommend?", "Stop printing.");
  fill("Alternative", "Keep printing.");
  fill("Why", "Save paper.");
  click("Post proposal");
  await confirm("Post proposal");
  expect(service.sends[0].body).toMatchObject({ kind: "proposal", parent_id: "newest", replaces_id: "newest" });
});

test("a discussion without a subject keeps the opening line even when the first post is off the page", async () => {
  const title = "Should we stream exports?";
  const labels = { subject: null, opening_line: title };
  await discuss([{ ...entry, ...labels, text: `${title}\nSome are large.` },
    ...Array.from({ length: 30 }, (_, i) => ({ ...reply(i + 2), ...labels }))]);
  expect(await screen.findByRole("heading", { name: title })).toBeTruthy();
  expect(screen.getByRole("button", { name: /Should we stream exports\?.*Reply number 31/ })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Show earlier" })).toBeTruthy();
});

test("a pinned discussion stays put through two reconnects and a burst larger than a page", async () => {
  const service = await discuss([entry, ...Array.from({ length: 30 }, (_, i) => reply(i + 2))]);
  fireEvent.click(await screen.findByRole("button", { name: "Show earlier" }));
  await screen.findByText(entry.text);
  const feed = screen.getByRole("region", { name: "Messages" });
  expect(within(feed).getAllByRole("article")).toHaveLength(31);
  service.rows.push(...Array.from({ length: 45 }, (_, i) => reply(i + 32)));
  await act(async () => { streamIs(false); streamIs(true); streamIs(false); streamIs(true); });
  const showNew = await screen.findByRole("button", { name: "Show 45 new messages" });
  expect(showNew.closest('[role="status"]')).toBeTruthy();
  expect(within(feed).getAllByRole("article")).toHaveLength(31);
  fireEvent.click(showNew);
  await within(feed).findByText("Reply number 76");
  expect(within(feed).getAllByRole("article")).toHaveLength(30);
});

test("one discussion can have several decisions, and filtering opens the exact decision in context", async () => {
  const first: Entry = { ...entry, kind: "decision", id: "one", parent_id: "a", seq: 2, text: "Print once.", state: "accepted" };
  await discuss([entry, first, { ...first, id: "two", seq: 3, text: "Mail receipts." }]);
  const list = within(await screen.findByRole("region", { name: "Thread list" }));
  expect(await list.findAllByRole("button")).toHaveLength(1);
  expect(screen.queryByRole("button", { name: "Log" })).toBeNull();
  await choose("Kind", "Decision");
  fireEvent.click(await list.findByRole("button", { name: /Print once/ }));
  await waitFor(() => expect(document.activeElement?.id).toBe("chat-one"));
  expect(list.getByRole("button", { current: true }).textContent).toContain("Print once.");
  expect(screen.getByText(entry.text, { selector: ".chat-text" })).toBeTruthy();
  click("Clear filters");
  await waitFor(() => expect(list.getAllByRole("button")).toHaveLength(1));
});

test("opening an older proposal by kind shows the intervening replies and settles against the latest sequence", async () => {
  const service = await discuss([entry, proposal, ...Array.from({ length: 32 }, (_, i) => reply(i + 3))]);
  await screen.findByText("Reply number 34");
  await choose("Kind", "Proposal");
  const settle = await logProposal();
  expect(screen.getByText("Reply number 34")).toBeTruthy();
  expect(screen.getAllByRole("article")).toHaveLength(34);
  expect(service.paths.some((path) => path.includes("thread_of=p") && path.includes("before=5"))).toBe(true);
  fireEvent.click(settle);
  fireEvent.click(screen.getByRole("radio", { name: "Decline" }));
  fill("What stands now?", "Keep the original behavior.");
  fill("Why", "A retry could print another ticket.");
  fireEvent.keyDown(screen.getByLabelText("Why"), { key: "Enter", metaKey: true });
  await confirm("Save decision");
  expect(service.sends[0].body).toMatchObject({ seen: 34, verdict: "decline" });
});

test("an unavailable service leaves the page openable and a retry repairs it", async () => {
  const service = await discuss();
  await screen.findByText(entry.text);
  service.down = true;
  await act(() => changed({ kinds: ["chatroom"] }));
  await screen.findByText(/couldn't load Agent Chat/);
  service.down = false;
  click("Try again");
  expect(await screen.findByText(entry.text)).toBeTruthy();
  await waitFor(() => expect(screen.queryByText(/couldn't load Agent Chat/)).toBeNull());
});

test("on a phone, Filters opens a panel and Back to discussions restores the opening control", async () => {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query.includes("max-width"), media: query,
    addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {},
  }));
  await discuss([entry, proposal], { repos: [ticket] });
  fireEvent.click(await screen.findByRole("button", { name: "Filters" }));
  const panel = await screen.findByRole("dialog");
  expect(within(panel).getByLabelText("Search words")).toBeTruthy();
  fireEvent.click(within(panel).getByLabelText("Repo", { selector: "input" }));
  const option = await screen.findByRole("option", { name: ticket.repo_name, hidden: true });
  expect(screen.queryByRole("option", { name: parcel.repo_name, hidden: true })).toBeNull();
  fireEvent.click(option);
  fireEvent.click(within(panel).getByText("Close"));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  const result = await screen.findByRole("button", { name: /Printing tickets/ });
  result.focus();
  fireEvent.click(result);
  await screen.findByText(proposal.text);
  click("Back to discussions");
  expect(document.activeElement).toBe(result);
});

test("an empty room tells the owner that the architects can start on their own", async () => {
  const service = await discuss([], { ...active, activity: "no_run" });
  expect(await screen.findByText(/You don't need to post first/)).toBeTruthy();
  expect(screen.getByText(/hasn't connected to a task/)).toBeTruthy();
  service.state.activity = "waiting";
  await act(() => changed({ kinds: ["chatroom"] }));
  expect(await screen.findByText(/following a task/)).toBeTruthy();
  service.state.activity = "quiet";
  await act(() => changed({ kinds: ["chatroom"] }));
  expect(await screen.findByText(/chose not to post/)).toBeTruthy();
  expect(screen.queryByText(/following a task/)).toBeNull();
  expect(service.sends).toHaveLength(0);
});

test("the subtitle says who settles a design choice and who approves it", async () => {
  await discuss([], active);
  expect(await screen.findByText("Your architects settle design choices, and you approve the ones that become rules.")).toBeTruthy();
});

test("the Agents panel shows a failed response even when older threads exist", async () => {
  const service = await discuss([entry], { ...active, activity: "failed" });
  fireEvent.click(await screen.findByRole("button", { name: "Agents" }));
  const panel = within(await screen.findByRole("dialog"));
  expect(panel.getByText(/couldn't post what the architects said about the latest update/)).toBeTruthy();
  expect(service.sends).toHaveLength(0);
});

test("agent consent confirms the whole model order and estimated budget before enabling agents", async () => {
  const model = "first:model-a, next:model-b";
  const service = await discuss([entry], { agents_available: true, model, decision_model: "write:model-c" });
  fireEvent.click(await screen.findByRole("button", { name: "Turn on agents" }));
  expect(await screen.findByText(/planners, workers and reviewers.*in order: first:model-a, next:model-b\. The ADR agent writes each decision with these models: write:model-c\. Both count toward two limits, \$1 per day and \$5 per month.*may charge more/)).toBeTruthy();
  expect(service.sends).toHaveLength(0);
  await confirm("Turn on agents");
  expect(service.sends).toEqual([{ path: "/v1/chatroom/agents", body: { model, enabled: true, generation: 3, request_id: expect.any(String) } }]);
  await screen.findByRole("button", { name: "Turn off agents" });
  expect(screen.queryByLabelText("Reply from")).toBeNull();
  click("Agents");
  expect(await screen.findByText("Agents are choosing names.")).toBeTruthy();
  expect(screen.getByText(`Models in order: ${model}`)).toBeTruthy();
  expect(screen.getByText("Today: $0.75 of $1 left")).toBeTruthy();
  expect(screen.getByText("This month: $4 of $5 left")).toBeTruthy();
  expect(screen.getByText("No active task")).toBeTruthy();
});

test("a partial setup retries only when asked, keeping the same generation", async () => {
  const service = await discuss([entry], { ...active, agents: agents.slice(0, 2), setup_failed: true, problem: "Some agents still need names." });
  fireEvent.click(await screen.findByRole("button", { name: "Agents" }));
  fireEvent.click(await screen.findByRole("button", { name: "Retry setup" }));
  const question = await screen.findByText(/Another try counts/);
  await act(async () => { fireEvent.click(within(question.closest('[role="dialog"]') as HTMLElement).getByRole("button", { name: "Retry setup" })); });
  await waitFor(() => expect(service.sends).toEqual([{ path: "/v1/chatroom/agents/retry", body: { generation: 3, request_id: expect.any(String) } }]));
});

test("disabling agents keeps a draft private until its author chooses to send it", async () => {
  const service = await discuss([entry], active);
  fireEvent.click(await screen.findByRole("button", { name: "Reply" }));
  fill("Message", "Check this?");
  click("Turn off agents");
  expect(await screen.findByText(/Calls already underway may still cost money/)).toBeTruthy();
  await confirm("Turn off agents");
  expect(service.sends.map((send) => send.body)).toEqual([{ enabled: false, generation: 3 }]);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Send" }).disabled).toBe(true);
  fireEvent.keyDown(screen.getByDisplayValue("Check this?"), { key: "Enter", ctrlKey: true });
  expect(screen.queryByText(/to answer\?|Add this to your room/)).toBeNull();
  click("Keep as a message");
  expect(screen.getByDisplayValue("Check this?")).toBe(screen.getByLabelText("Message"));
  expect(service.sends).toHaveLength(1);
  click("Send");
  await waitFor(() => expect(service.sends).toHaveLength(2));
  expect(service.sends[1].body).not.toHaveProperty("ask_any");
});

test("only Reply and Log ADR appear on a post, and Log ADR opens AI help without spending or saving", async () => {
  const service = await discuss([entry], active);
  service.form.problem = null;
  const post = within(await screen.findByRole("article"));
  expect(post.getAllByRole("button").map((button) => button.textContent)).toEqual(["Reply", "Log ADR"]);
  expect(screen.queryByRole("button", { name: "Back to discussions" })).toBeNull();
  click("Log ADR");
  expect(await post.findByRole("button", { name: "Ask AI what to decide" })).toBeTruthy();
  expect(service.sends).toEqual([]);
});

test("Reply opens just a message under the post and Enter sends it to the group once", async () => {
  const service = await discuss([entry], active);
  fireEvent.click(await screen.findByRole("button", { name: "Reply" }));
  const message = screen.getByLabelText("Message");
  expect(message.closest("article")?.id).toBe("chat-a");
  expect(screen.queryByRole("button", { name: "Reply" })).toBeNull();
  expect(within(screen.getByRole("article")).queryByRole("combobox")).toBeNull();
  fill("Message", "Is a receipt enough?");
  fireEvent.keyDown(message, { key: "Enter", shiftKey: true });
  fireEvent.keyDown(message, { key: "Enter", isComposing: true });
  expect(service.sends).toHaveLength(0);
  fireEvent.keyDown(message, { key: "Enter" });
  await waitFor(() => expect(screen.queryByLabelText("Message")).toBeNull());
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(service.sends).toHaveLength(1);
  expect(service.sends[0].body).toMatchObject({ kind: "message", ask_any: true, text: "Is a receipt enough?", parent_id: "a" });
  expect(service.sends[0].body).not.toHaveProperty("ask");
});

test("a new discussion goes to the group without picking an agent", async () => {
  const service = await discuss([], active);
  fireEvent.click(await screen.findByRole("button", { name: "New thread" }));
  await choose("Repo", ticket.repo_name);
  expect(screen.queryByDisplayValue("Any agent")).toBeNull();
  fill("Message", "How would you handle retries?");
  click("Post");
  await confirm("Post");
  expect(service.sends[0].body).toMatchObject({ kind: "message", ask_any: true, repo: ticket.repo_name });
  expect(service.sends[0].body).not.toHaveProperty("parent_id");
});

test("each architect can show the skill from the room without an edit control or another call", async () => {
  const service = await discuss([entry], active);
  fireEvent.click(await screen.findByRole("button", { name: "Agents" }));
  const panel = within(await screen.findByRole("dialog"));
  expect(panel.getByRole("heading", { name: "Your architects" })).toBeTruthy();
  expect(panel.getByText(/settle lasting design tradeoffs.*answer your direct questions.*one counterpoint.*You approve/)).toBeTruthy();
  const before = service.paths.length;
  fireEvent.click(panel.getByLabelText("How I work: Flint"));
  expect(panel.getByText("Ask for the missing test.").closest("details")?.open).toBe(true);
  expect(panel.queryByRole("textbox")).toBeNull();
  expect(service.paths).toHaveLength(before);
});

test("the four seats, active task links and reply outcomes change with the room", async () => {
  const service = await discuss([{ ...entry, ask: 2, reply_state: "pending" }], {
    ...active, tasks: [{ id: "t-5", title: "Verify the receipt", repo: ticket.repo_name }],
  });
  await screen.findByText(/Waiting for Flint. Next check:/);
  click("Agents");
  const panel = await screen.findByRole("dialog");
  for (const person of agents) expect(within(panel).getByText(`${person.name} · ${person.voice}`)).toBeTruthy();
  expect(within(panel).getByRole("link", { name: "Verify the receipt" }).getAttribute("href")).toBe("/tasks/t-5");
  fireEvent.click(within(panel).getByRole("button", { name: "Close" }));
  service.rows[0].reply_state = "quiet";
  await act(() => changed({ kinds: ["chatroom"] }));
  expect(screen.getByText("Flint found no evidence for an answer.")).toBeTruthy();
  service.rows[0].reply_state = "failed";
  await act(() => changed({ kinds: ["chatroom"] }));
  expect(screen.getByText("Flint couldn't answer. Ask again.")).toBeTruthy();
});

test("a message to any agent shows its reply's progress, with a name once an agent is known", async () => {
  const service = await discuss([{ ...entry, reply_state: "pending", reply_seat: null }], active);
  expect(await screen.findByText(/^Waiting for an agent. Next check: .+\.$/)).toBeTruthy();
  const becomes = async (fields: Partial<Entry>) => {
    Object.assign(service.rows[0], fields);
    await act(() => changed({ kinds: ["chatroom"] }));
  };
  await becomes({ reply_state: "quiet" });
  expect(screen.getByText("No agent found evidence for an answer.")).toBeTruthy();
  await becomes({ reply_state: "failed" });
  expect(screen.getByText("No agent could answer. Ask again.")).toBeTruthy();
  await becomes({ reply_state: "pending", reply_seat: 3 });
  expect(screen.getByText(/^Waiting for Snip\./)).toBeTruthy();
  await becomes({ reply_state: "answered" });
  expect(screen.queryByText(/Waiting for/)).toBeNull();
});

test.each(["planner", "plan reviewer", "document reviewer"] as const)("a %s gets credit for findings before any file changes", async (role) => {
  await discuss([{
    ...entry, seat: 1, task_id: "t-1", source_role: role, source: { task: "Receipt policy", run_id: "t-1:run-1", files: [] },
  }], active);
  const source = await screen.findByRole("link", { name: `From ${role} · Receipt policy` });
  expect(source.getAttribute("href")).toBe("/tasks/t-1?run=t-1%3Arun-1");
});

test("a post names the run's model call and its own, each once and under its own label", async () => {
  const call = (n: number) => ({ model_version: `claude-haiku-4-5-2025100${n}`, model: "claude-haiku-4-5", provider: "anthropic", at: `2026-12-26T15:0${n}:05Z`, request_id: `request-${n}`, fell_back: false });
  const line = (n: number) => `claude-haiku-4-5-2025100${n}${dateTimeWithZone(call(n).at)}Request ID request-${n}`;
  const source = { task: "Receipt test", run_id: "t-1:run-2", model: "review-a", at, files: [] };
  const service = await discuss([{
    ...entry, seat: 1, task_id: "t-1", source_role: "reviewer", provenance: call(2), source: { ...source, provenance: call(1) },
  }], active);
  const shown = () => screen.queryAllByTestId("model-call").map((c) => c.textContent);
  const evidence = () => document.querySelector(".chat-evidence");
  await screen.findByText("Evidence");
  expect(shown()).toEqual([`Reviewer's model${line(1)}`, `This post's model${line(2)}`]);
  // The exact call shows in place of the run's own word for its model and time.
  expect(evidence()?.textContent).not.toContain("review-a");
  expect(evidence()?.textContent).not.toContain(dateTimeWithZone(at));
  const becomes = async (fields: Partial<Entry>) => {
    Object.assign(service.rows[0], fields);
    await act(() => changed({ kinds: ["chatroom"] }));
  };
  // An older post has neither call, and keeps what its run said.
  await becomes({ provenance: null, source });
  expect(shown()).toEqual([]);
  expect(evidence()?.textContent).toContain("Model: review-a");
  expect(evidence()?.textContent).toContain(dateTimeWithZone(at));
  // A reply cites no run, and still names its own call. With no call it has nothing to open.
  await becomes({ provenance: call(2), source: undefined, source_role: null, evidence: "" });
  expect(evidence()?.textContent).toBe(`DetailsThis post's model${line(2)}`);
  await becomes({ provenance: null });
  expect(evidence()).toBeNull();
});

test("sources link to the run and a reply stays with the author even if the text names another agent", async () => {
  const service = await discuss([{
    ...entry, seat: 1, task_id: "t-1", source_role: "reviewer", note_type: "Discovery", source: {
      task: "Receipt test", run_id: "t-1:run-2", goal_id: "g-1", model: "review-a", at, files: ["print.py"], findings: ["No receipt."],
    },
  }], active);
  const source = await screen.findByRole("link", { name: "From reviewer · Receipt test" });
  expect(source.getAttribute("href")).toBe("/tasks/t-1?run=t-1%3Arun-2");
  expect(within(screen.getByRole("article")).getByText("Pip · Enthusiast")).toBeTruthy();
  fireEvent.click(screen.getByText("Evidence"));
  expect(screen.getByText("print.py")).toBeTruthy();
  expect(screen.getByText("No receipt.")).toBeTruthy();
  click("Reply");
  fill("Message", "Flint disagrees. Which test?");
  click("Send");
  await waitFor(() => expect(service.sends).toHaveLength(1));
  expect(service.sends[0].body).toMatchObject({ kind: "message", ask_any: true, text: "Flint disagrees. Which test?", parent_id: "a" });
  expect(service.sends[0].body).not.toHaveProperty("ask");
});

test("an agent's insight shows its alternative alongside the tradeoff", async () => {
  await discuss([{ ...entry, seat: 1, kind: "insight", alternative: "Queue each ticket until the printer responds." }]);
  const post = within(await screen.findByRole("article"));
  expect(post.getByText("Alternative:").parentElement?.textContent).toBe("Alternative: Queue each ticket until the printer responds.");
});

test("Compare offers only single-repo insights from elsewhere and sends only the chosen IDs", async () => {
  const service = await discuss([
    { ...entry, kind: "insight", seq: 5 },
    { ...entry, ...parcel, kind: "insight", id: "other", root_id: "other", text: "Timeout buying labels." },
    { ...entry, ...parcel, id: "mixed", root_id: "mixed", kind: "insight", text: "Already shared.",
      pair: { first_id: "x", second_id: "y", second_repo_id: ticket.repo_id, second_repo_name: ticket.repo_name, stopped_at: null } },
  ], active);
  await screen.findByRole("article");
  await choose("Kind", "Insight");
  fireEvent.click(await screen.findByRole("button", { name: "Compare this insight" }));
  await choose("Other repo", parcel.repo_name);
  fireEvent.click(screen.getByLabelText("Other insight", { selector: "input" }));
  expect(screen.queryByRole("option", { name: /Already shared/ })).toBeNull();
  fireEvent.click(await screen.findByRole("option", { name: /Timeout buying labels/, hidden: true }));
  click("Start comparison");
  const question = await screen.findByText(/Only this thread can use both/);
  await act(async () => { fireEvent.click(within(question.closest('[role="dialog"]') as HTMLElement).getByRole("button", { name: "Start comparison" })); });
  await waitFor(() => expect(service.sends).toEqual([{ path: "/v1/chatroom/comparisons", body: { first_id: "a", second_id: "other", request_id: expect.any(String) } }]));
});

test("stopping a comparison keeps both repo names and removes paid actions", async () => {
  const pair = { first_id: "x", second_id: "y", second_repo_id: parcel.repo_id, second_repo_name: parcel.repo_name, stopped_at: null };
  const service = await discuss([{ ...entry, pair }], active);
  fireEvent.click(await screen.findByRole("button", { name: "Stop comparing" }));
  service.rows[0].pair = { ...pair, stopped_at: at };
  await confirm("Stop comparing");
  expect(service.sends[0].path).toBe("/v1/chatroom/comparisons/a/stop");
  await screen.findByText("Agents can no longer read this comparison.");
  click("Reply");
  fill("Message", "Done.");
  click("Send");
  await waitFor(() => expect(service.sends).toHaveLength(2));
  expect(service.sends[1].body).not.toHaveProperty("ask_any");
  expect(screen.getAllByText(/Comparison · kite\/tickets \+ kite\/parcels/).length).toBeGreaterThan(0);
});
