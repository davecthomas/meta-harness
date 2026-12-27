import { MantineProvider } from "@mantine/core";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { changed } from "../../data";
import { theme } from "../../theme";
import type { DecisionDraft, Entry, Written } from "./api";
import { DecisionForm } from "./DecisionForm";
import { Drafts } from "./drafts";

const at = "2026-12-02T10:00:00Z";
const entry: Entry = {
  id: "a", root_id: "a", parent_id: null, at, seq: 1, repo_id: "github:12", repo_name: "kite/tickets", kind: "insight",
  text: "A retry printed twice.", subject: null, category: null, topic: null, evidence: "Test", alternative: "", why: "Lost receipt.",
  seat: null, ask: null, note_type: null, task_id: null, state: null, verdict: null, verdict_choices: [], proposal_id: null,
  replaces_id: null, replaced_by: null, pair: null, source_role: null, reply_state: null,
};
const written: Written = {
  id: "w-1", view: "ready", question: null, title: "A clerk confirms each reprint", stands: "Nothing prints twice by itself.",
  why: "One order got two tickets.", rule: "Ask the clerk before a second print.", heading: "Printing", points: ["One test showed it."],
  said_by: null, decisions: [{ id: "d-1", title: "Retry each print", decided_at: at, replaced: false }],
  lines: [{ number: 4, text: "Retry a failed print twice." }], file: "AGENTS.md", unread: false,
  provenance: { model_version: "claude-opus-5-5-1", at, request_id: "call-1", fell_back: false } as Written["provenance"],
};
const ready: DecisionDraft = { problem: null, model: "claude-opus-5-5", adds: true, file: "AGENTS.md", draft: null, writing: false, failed: null };

function show(form: Partial<DecisionDraft> = {}, post: Partial<Entry> = {}) {
  const sends: { path: string; body: Record<string, unknown> }[] = [];
  const service = { form: { ...ready, ...form }, sends, status: 200, done: vi.fn(), cancel: vi.fn() };
  vi.stubGlobal("fetch", async (path: string, init: RequestInit) => {
    const answer = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
    if (!init.method) return answer(service.form);
    sends.push({ path, body: JSON.parse(String(init.body)) });
    if (service.status !== 200) return answer({ detail: "Another decision took its place." }, service.status);
    if (path.endsWith("/decision")) return answer({ decision: entry, affected: [] });
    service.form = { ...service.form, writing: true, failed: null };
    return answer(service.form);
  });
  render(
    <MantineProvider theme={theme} env="test"><MemoryRouter>
      <DecisionForm drafts={new Drafts()} entry={{ ...entry, ...post }} seen={7} changed={false} latest={vi.fn()} done={service.done} cancel={service.cancel} />
    </MemoryRouter></MantineProvider>,
  );
  return service;
}
const button = (name: string | RegExp) => screen.getByRole("button", { name }) as HTMLButtonElement;
const press = (name: string | RegExp) => act(async () => { fireEvent.click(button(name)); });
const confirm = async (name: string) => {
  const dialog = await screen.findByRole("dialog");
  await act(async () => { fireEvent.click(within(dialog).getByRole("button", { name })); });
};
const lands = (service: ReturnType<typeof show>, form: Partial<DecisionDraft>) => act(async () => {
  service.form = { ...service.form, writing: false, ...form };
  await changed({ kinds: ["chatroom"] });
});

afterEach(() => vi.unstubAllGlobals());

test("the first ask says which model and what it counts toward, and the form shows the ADR agent writing", async () => {
  const service = show();
  const note = await screen.findByLabelText("Note to the ADR agent");
  expect(screen.getByText(/AI weighs the discussion and checks earlier decisions/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Save decision" })).toBeNull();
  fireEvent.change(note, { target: { value: "Keep it to paper." } });
  await press("Ask AI what to decide");
  expect(await screen.findByText("The ADR agent uses claude-opus-5-5. Each ask counts toward both Agent Chat limits.")).toBeTruthy();
  expect(service.sends).toEqual([]);
  await confirm("Ask the ADR agent");
  expect(service.sends).toEqual([{ path: "/v1/chatroom/entries/a/draft", body: { note: "Keep it to paper.", model: "claude-opus-5-5", request_id: expect.any(String) } }]);
  expect(screen.getByTestId("ai-typing").textContent).toContain("The ADR agent is writing the decision");
  expect(button("Writing…").disabled).toBe(true);
  await lands(service, { draft: written });
  expect(screen.queryByTestId("ai-typing")).toBeNull();
  expect(screen.getByText("Ready to save")).toBeTruthy();
  expect(screen.getByText("Written by the ADR agent")).toBeTruthy();
  expect(screen.getByText("Goes into kite/tickets's AGENTS.md, under Printing")).toBeTruthy();
});

test("the decision and the rule have no field, and a change shows the old wording until the new one lands", async () => {
  const service = show({ draft: written });
  await screen.findByText(written.title);
  expect(screen.getAllByRole("textbox").map((box) => (box as HTMLTextAreaElement).labels?.[0].textContent)).toEqual(["Tell the ADR agent what to change"]);
  expect(button("Ask for a change").disabled).toBe(true);
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "Say paper." } });
  await press("Ask for a change");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(service.sends[0].body).toMatchObject({ note: "Say paper." });
  expect(screen.getByTestId("ai-typing").textContent).toContain("The ADR agent is writing it again");
  expect(screen.getByText(written.title)).toBeTruthy();
  expect(button("Save decision").disabled).toBe(true);
  expect(button("Writing…").disabled).toBe(true);
  await lands(service, { failed: "The ADR agent couldn't write this decision. Ask it again." });
  expect(screen.getByRole("alert").textContent).toContain("couldn't write this decision");
  expect(screen.getByDisplayValue("Say paper.")).toBeTruthy();
  await press("Ask for a change");
  expect(service.sends[1].body.request_id).not.toBe(service.sends[0].body.request_id);
  await lands(service, { draft: { ...written, id: "w-2", title: "A clerk confirms paper reprints" } });
  expect(screen.getByText("A clerk confirms paper reprints")).toBeTruthy();
  expect(screen.queryByText(written.title)).toBeNull();
  expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("");
});

test("a save names the draft and what it replaces, and says who will read it", async () => {
  const service = show({ draft: written });
  await screen.findByText(written.title);
  await press("Replace it: A line of AGENTS.md: Retry a failed print twice.");
  await press(/^Replace it: A decision of Dec 2, 2026: Retry each print/);
  await press(/^Keep it: A decision of/);
  await press("Save decision");
  expect(await screen.findByText("Add this decision to kite/tickets's ADR? Everyone who works in the repo can read the decision and its rule.")).toBeTruthy();
  await confirm("Save decision");
  expect(service.sends).toEqual([{ path: "/v1/chatroom/entries/a/decision", body: {
    draft: "w-1", add: true, replaces: [], lines: [4], seen: 7, request_id: expect.any(String),
  } }]);
  expect(service.done).toHaveBeenCalledOnce();
});

test("a choice to replace a line outlives a change, by the line's words and not its number", async () => {
  const service = show({ draft: written });
  await screen.findByText(written.title);
  await press(/^Replace it: A line of/);
  await lands(service, { draft: { ...written, id: "w-2", decisions: [], lines: [{ number: 9, text: written.lines[0].text }] } });
  await press("Save decision");
  await confirm("Save decision");
  expect(service.sends[0].body).toMatchObject({ draft: "w-2", replaces: [], lines: [9] });
});

test("with the box clear the decision stays in the room and replaces nothing", async () => {
  const service = show({ draft: written });
  await screen.findByText(written.title);
  await press(/^Replace it: A decision of/);
  fireEvent.click(screen.getByRole("checkbox", { name: "Add to kite/tickets's ADR and AGENTS.md" }));
  expect(screen.queryByRole("button", { name: /Replace it|Keep it/ })).toBeNull();
  expect(screen.getByText("Rule, kept in this room")).toBeTruthy();
  await press("Save decision");
  expect(await screen.findByText("Record this decision? This changes no task.")).toBeTruthy();
  await confirm("Save decision");
  expect(service.sends[0].body).toMatchObject({ draft: "w-1", add: false, replaces: [], lines: [] });
});

test("a person who may not start a goal in the repo is offered no box", async () => {
  show({ adds: false, problem: "Muxxy can't reach this repo. Check your access in Settings.", draft: written });
  await screen.findByText(written.title);
  expect(screen.getByText(/can't reach this repo/)).toBeTruthy();
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(button("Save decision").disabled).toBe(false);
});

test.each([
  [{ view: "settle", question: "Who confirms at night?" }, "Settle this first", "Who confirms at night?"],
  [{ view: "decided", said_by: { line: "Ask first." } }, "Already decided", "A line of AGENTS.md: Ask first."],
  [{ view: "decided", said_by: { decision: { id: "d-9", title: "Ask first", decided_at: at } } }, "Already decided", "A decision of Dec 2, 2026: Ask first"],
  [{ unread: true, heading: "" }, "Ready to save", "No coding task has read kite/tickets's rules file yet, so the ADR agent wrote this without it."],
] as const)("the ADR agent's view shows with what it rests on: %o", async (says, view, rests) => {
  show({ draft: { ...written, ...says } as Written });
  expect((await screen.findAllByText(view)).length).toBeGreaterThan(0);
  expect(screen.getByText(rests)).toBeTruthy();
});

test("without the ADR agent its owner types the decision, and the form says how to turn it on", async () => {
  const service = show({ problem: "Turn on agents to have the ADR agent write this decision." });
  expect(await screen.findByText(/Turn on agents/)).toBeTruthy();
  expect(screen.queryByLabelText("Note to the ADR agent")).toBeNull();
  expect(screen.queryByRole("checkbox")).toBeNull();
  await press("Save decision");
  expect(screen.getByText("Fill in Why.")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("What stands now?"), { target: { value: "Print once." } });
  fireEvent.change(screen.getByLabelText("Why"), { target: { value: "Paper costs." } });
  await press("Save decision");
  await confirm("Save decision");
  expect(service.sends[0].body).toEqual({ verdict: "accept", text: "Print once.", why: "Paper costs.", seen: 7, request_id: expect.any(String) });
});

test("AI can advise before the owner accepts, and a decline stays in the owner's own words", async () => {
  const service = show({}, { kind: "proposal", state: "open", verdict_choices: ["accept", "decline"] });
  await screen.findByLabelText("Note to the ADR agent");
  expect(screen.queryByRole("radio", { checked: true })).toBeNull();
  await press("Ask AI what to decide");
  await confirm("Ask the ADR agent");
  await lands(service, { draft: written });
  await press("Save decision");
  expect(screen.getByText("Choose Accept or Decline.")).toBeTruthy();
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(screen.getByRole("radio", { name: "Decline" }));
  expect(screen.queryByText(written.title)).toBeNull();
  expect(screen.getByLabelText("What stands now?")).toBeTruthy();
});

test("a linked change shows what it replaces without asking the owner to pick it again", async () => {
  const service = show({ draft: { ...written, decisions: [{ ...written.decisions[0], replaced: true }], lines: [] } },
    { kind: "proposal", state: "open", verdict_choices: ["accept", "decline"], replaces_id: "earlier" });
  const replacement = await screen.findByText("Saving this ADR replaces it.");
  expect(replacement.parentElement?.textContent).toContain("Retry each print");
  expect(screen.queryByRole("button", { name: /Replace it|Keep it/ })).toBeNull();
  fireEvent.click(screen.getByRole("radio", { name: "Accept" }));
  await press("Save decision");
  await confirm("Save decision");
  expect(service.sends[0].body).toMatchObject({ draft: "w-1", add: true, replaces: [] });
});

test("an old decision goes into the repo's ADR with no box to clear and no words to type", async () => {
  const service = show({ draft: written }, { kind: "decision", state: "accepted", decision_id: null });
  await screen.findByRole("group", { name: "Log ADR" });
  await screen.findByText(written.title);
  expect(screen.queryByRole("checkbox")).toBeNull();
  await press("Save decision");
  await confirm("Save decision");
  expect(service.sends[0].body).toMatchObject({ draft: "w-1", add: true });
});

test("a save the planner refuses keeps the form and says why", async () => {
  const service = show({ draft: written });
  await screen.findByText(written.title);
  service.status = 422;
  await press("Save decision");
  await confirm("Save decision");
  expect((await screen.findByTestId("confirm-failed")).textContent).toContain("Another decision took its place.");
  expect(service.done).not.toHaveBeenCalled();
});
