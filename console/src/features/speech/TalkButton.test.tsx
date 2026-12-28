import type { ReactNode } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { api } from "../../api";
import { forget, shown } from "../../data";
import { theme } from "../../theme";
import { COMMANDS } from "../index";
import type { Talk } from "./api";
import { talkCommand } from "./commands";
import { fakeTalk, PCM, type FakeTalk } from "./fakeTalk";
import { talk, whyNot } from "./talk";
import { TalkButton } from "./TalkButton";
import { AccessProvider, useServedAccess } from "../../access";

// The access the console reads from GET /v1/me, as App provides every page (access.ts).
function FromMe({ children }: { children: ReactNode }) {
  return <AccessProvider value={useServedAccess()}>{children}</AccessProvider>;
}


afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  document.title = "";
});

const CAN: Talk = { enabled: true, chosen: true, providers: [{ provider: "openai", name: "OpenAI", set: true }] };
const NO_KEY: Talk = { enabled: false, chosen: true, providers: [{ provider: "openai", name: "OpenAI", set: false }] };
const NO_MODEL: Talk = { enabled: false, chosen: false, providers: [] };

const answer = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

function Where() {
  const { pathname, search } = useLocation();
  return <p data-testid="where">{pathname + search}</p>;
}

function Go({ to }: { to: string }) {
  const navigate = useNavigate();
  return <button onClick={() => navigate(to)}>go</button>;
}

// The header's button on a fake conversation, for a person Muxxy says `may` talk or not. The conversation holds
// the same answer against a press as the console's own does (talk.ts). send: answers a send, in place of `{}`. task:
// answers a read of task t-1.
function show(
  may: Talk = CAN,
  roles: string[] = ["operator"],
  send: (url: string, init: RequestInit) => Promise<Response> = () => answer({}),
  task: () => Promise<Response> = () => answer({ id: "t-1", title: "Export button", status: "ready" }),
): FakeTalk {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method && init.method !== "GET") return send(url, init);
    if (url === "/v1/goals/g-1") return answer({ id: "g-1", title: "Speed up the build", status: "active", issues: [] });
    if (url === "/v1/tasks/t-1") return task();
    return answer(url.startsWith("/v1/me/talk") ? may : { identity: "pat@example.com", roles });
  });
  const fake = fakeTalk({ barred: () => whyNot(may, roles.includes("admin")) });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/"]}>
        <FromMe><TalkButton conversation={fake.conversation} /></FromMe>
        <Routes>
          <Route path="/" element={<Go to="/goals/g-1" />} />
          <Route path="/goals/:goalId" element={<><p>the goal</p><Where /></>} />
          <Route path="/sysadmin/logs" element={<Where />} />
          <Route path="/tasks/:taskId" element={<p>the task</p>} />
          <Route path="/settings" element={<p>settings</p>} />
          <Route path="/config" element={<p>configuration</p>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  return fake;
}

const button = () => screen.getByTestId("talk");
// The button's tooltip. jsdom gives the button no place on the page, so the tooltip is drawn out of view: it is
// asked for as hidden.
const tooltip = () => screen.findByRole("tooltip", { hidden: true });
const sent = (frames: (string | ArrayBuffer)[]) => frames.filter((frame): frame is string => typeof frame === "string").map((frame) => JSON.parse(frame));
const hear = (fake: FakeTalk, frame: object | ArrayBuffer) => act(() => fake.sockets[fake.sockets.length - 1].hears.frame(frame instanceof ArrayBuffer ? frame : JSON.stringify(frame)));

// Presses Talk and plays the planner's part up to `started`.
async function turnOn(fake: FakeTalk) {
  fireEvent.click(button());
  const socket = await act(() => fake.started());
  await waitFor(() => expect(button().dataset.state).toBe("listening"));
  return socket;
}

test("the button's label and tooltip say Talk with Muxxy, with its shortcut, on hover and on keyboard focus", async () => {
  show();
  expect(button().getAttribute("aria-label")).toBe("Talk with Muxxy");
  expect(screen.queryByRole("tooltip", { hidden: true })).toBeNull();
  fireEvent.mouseEnter(button());
  expect((await tooltip()).textContent).toBe("Talk with Muxxy (⌘. or Ctrl+.)");
  cleanup();

  show();
  expect(screen.queryByRole("tooltip", { hidden: true })).toBeNull();
  // Focus from the keyboard, as Tab gives it.
  act(() => button().focus());
  expect((await tooltip()).textContent).toBe("Talk with Muxxy (⌘. or Ctrl+.)");
  expect(document.body.textContent).not.toMatch(/talk to muxxy/i);
});

test("a press opens the socket with a ticket in its first frame, and a second press ends the conversation", async () => {
  const fake = show();
  const socket = await turnOn(fake);
  expect(sent(socket.sent)[0]).toEqual({ type: "ticket", ticket: "ticket-1" });
  expect(screen.getByTestId("talk-turn").textContent).toBe("Listening");
  // While it is on, the same button ends it, and says so.
  expect(button().getAttribute("aria-label")).toBe("End the conversation");
  fireEvent.mouseEnter(button());
  expect((await tooltip()).textContent).toBe("End the conversation (⌘. or Ctrl+.)");
  fireEvent.click(button());
  expect(sent(socket.sent).at(-1)).toEqual({ type: "end" });
  expect(fake.sounds[0].closed).toBe(true);
  expect(await screen.findByTestId("talk-ending")).toBeTruthy();
});

test("the planner's last frame shows its sentence and what the conversation cost, written as every amount is", async () => {
  const fake = show();
  await turnOn(fake);
  fireEvent.click(button());
  hear(fake, { type: "ended", reason: "you", says: "You ended the conversation.", usd: "0.4189" });
  expect((await screen.findByTestId("talk-ended")).textContent).toBe("You ended the conversation. It cost $0.42.");
  expect(button().getAttribute("aria-label")).toBe("Talk with Muxxy");
  // A conversation that never opened cost nothing, and says nothing of a cost.
  fireEvent.click(screen.getByTestId("talk-close"));
  await waitFor(() => expect(screen.queryByTestId("talk-panel")).toBeNull());
  fireEvent.click(button());
  await act(() => fake.open());
  hear(fake, { type: "ended", reason: "off", says: "A spend limit is reached. Raise it on the Settings page, then press Talk.", usd: "0" });
  expect((await screen.findByTestId("talk-ended")).textContent).toBe("A spend limit is reached. Raise it on the Settings page, then press Talk.");
});

test("Muxxy's voice plays and `interrupted` stops it, and the side that is not speaking is drawn faint", async () => {
  const fake = show();
  await turnOn(fake);
  const faint = (side: string) => screen.getByTestId(`talk-${side}`).getAttribute("opacity");
  expect([faint("person"), faint("robot")]).toEqual(["1", "1"]);
  hear(fake, PCM(8));
  expect(fake.sounds[0].played).toHaveLength(1);
  expect(screen.getByTestId("talk-turn").textContent).toBe("Muxxy is speaking");
  expect([faint("person"), faint("robot")]).toEqual(["0.35", "1"]);
  hear(fake, { type: "interrupted" });
  expect(fake.sounds[0].stopped).toBe(1);
  expect(screen.getByTestId("talk-turn").textContent).toBe("Listening");
  hear(fake, { type: "user_speech_started" });
  expect([faint("person"), faint("robot")]).toEqual(["1", "0.35"]);
  hear(fake, { type: "user_speech_ended" });
  expect([faint("person"), faint("robot")]).toEqual(["1", "1"]);
});

test("the words of both sides show under the button, newest last, and no live region holds them", async () => {
  const fake = show();
  await turnOn(fake);
  hear(fake, { type: "transcript", role: "assistant", text: "One thing needs you: a plan to approve.", final: true });
  hear(fake, { type: "transcript", role: "user", text: "Approve it.", final: true });
  const words = screen.getByTestId("talk-words");
  expect([...words.children].map((line) => line.textContent)).toEqual(["MuxxyOne thing needs you: a plan to approve.", "YouApprove it."]);
  // Muxxy says its words aloud: a screen reader must not read them out over it.
  expect(words.closest("[aria-live], [role=status], [role=alert], [role=log]")).toBeNull();
  expect(words.querySelector("[aria-live], [role=status], [role=alert], [role=log]")).toBeNull();
});

test("what the person can say shows as buttons under You can say, and a press sends its words as a `text` frame", async () => {
  const fake = show();
  const socket = await turnOn(fake);
  hear(fake, { type: "suggest", say: ["Approve it.", "Tell me more.", "Next.", "What else needs me?", "A fifth thing."] });
  // jsdom never places a popover, so its style sheet keeps it out of view: the buttons are asked for as hidden.
  const panel = within(screen.getByTestId("talk-panel"));
  expect(panel.getByText("You can say")).toBeTruthy();
  expect(panel.getAllByRole("button", { hidden: true }).map((each) => each.textContent)).toEqual(["Approve it.", "Tell me more.", "Next.", "What else needs me?"]);
  fireEvent.click(panel.getByRole("button", { name: "Tell me more.", hidden: true }));
  expect(sent(socket.sent).at(-1)).toEqual({ type: "text", text: "Tell me more." });
});

test("a change of page tells Muxxy the new page's title and the goal it shows", async () => {
  document.title = "Overview · Muxxy";
  const fake = show();
  const socket = await turnOn(fake);
  const pages = () => sent(socket.sent).filter((frame) => frame.type === "page");
  expect(pages()).toEqual([{ type: "page", title: "Overview", goal: "", task: "" }]);
  fireEvent.click(screen.getByText("go"));
  await waitFor(() => expect(pages().at(-1)).toEqual({ type: "page", title: "Overview", goal: "g-1", task: "" }));
  // The goal's page takes its title once the goal is read.
  act(() => void (document.title = "Speed up the build · Goal · Muxxy"));
  await waitFor(() => expect(pages().at(-1)).toEqual({ type: "page", title: "Speed up the build · Goal", goal: "g-1", task: "" }));
});

test("a person with no key gets a dimmed button whose tooltip names the key to set, and a press says where to add it", async () => {
  const fake = show(NO_KEY);
  await waitFor(() => expect(button().dataset.state).toBe("barred"));
  expect(button().getAttribute("aria-disabled")).toBe("true");
  expect(screen.getByTestId("talk-person").getAttribute("opacity")).toBe("0.35");
  expect(screen.getByTestId("talk-robot").getAttribute("opacity")).toBe("0.35");
  fireEvent.mouseEnter(button());
  expect((await tooltip()).textContent).toBe("Talk with Muxxy: add an API key for OpenAI");
  fireEvent.click(button());
  expect((await screen.findByTestId("talk-barred")).textContent).toBe("To talk with Muxxy, add an API key for OpenAI.");
  expect(fake.sockets).toHaveLength(0);
  expect(fake.sounds).toHaveLength(0);
  const fix = screen.getByTestId("talk-fix");
  expect([fix.textContent, fix.getAttribute("href")]).toEqual(["Add a model key", "/settings#model-keys"]);
  fireEvent.click(fix);
  expect(await screen.findByText("settings")).toBeTruthy();
  await waitFor(() => expect(screen.queryByTestId("talk-panel")).toBeNull());
});

test("with no model chosen, an admin is sent to choose one and anyone else has no button until they ask for it", async () => {
  show(NO_MODEL, ["operator", "admin"]);
  await waitFor(() => expect(button().dataset.state).toBe("barred"));
  expect(button().getAttribute("aria-label")).toBe("Talk with Muxxy: choose a model for it");
  fireEvent.click(button());
  expect((await screen.findByTestId("talk-barred")).textContent).toBe("Talking with Muxxy needs a model. Choose one for the job Talk with Muxxy.");
  expect(screen.getByTestId("talk-fix").getAttribute("href")).toBe("/config?kind=ai_models");
  cleanup();

  const fake = show(NO_MODEL);
  await waitFor(() => expect(screen.queryByTestId("talk")).toBeNull());
  // The shortcut and the palette press the conversation all the same, and then it says why.
  act(() => fake.conversation.press());
  expect(button().getAttribute("aria-label")).toBe("Talk with Muxxy: an admin has to choose a model for it");
  expect((await screen.findByTestId("talk-barred")).textContent).toBe("Talking with Muxxy needs a model. Ask an admin to choose one for the job Talk with Muxxy.");
  expect(screen.queryByTestId("talk-fix")).toBeNull();
});

test("a socket that cannot open, as when its handshake is refused with 403, shows why and what to do beside the button", async () => {
  vi.spyOn(console, "warn").mockImplementation(() => {});
  const fake = show();
  fireEvent.click(button());
  expect((await screen.findByTestId("talk-turn")).textContent).toBe("Connecting");
  for (let attempt = 1; attempt <= 4; attempt++) {
    await waitFor(() => expect(fake.sockets).toHaveLength(attempt));
    act(() => fake.sockets[attempt - 1].hears.closed());
  }
  const failed = await screen.findByTestId("action-failed");
  expect(failed.getAttribute("role")).toBe("alert");
  expect(failed.textContent).toBe("Muxxy could not open the conversation. Check your connection, then press Talk again. If it keeps failing, reload the page.");
  expect(button().getAttribute("aria-label")).toBe("Talk with Muxxy");
});

test("the conversation ends when the person signs out and when the page closes", async () => {
  const fake = show();
  const first = await turnOn(fake);
  act(() => void window.dispatchEvent(new Event("pagehide")));
  expect(sent(first.sent).at(-1)).toEqual({ type: "end" });
  expect(first.closed).toBe(true);
  expect(fake.sounds[0].closed).toBe(true);

  const second = await turnOn(fake);
  // At sign-out the header goes, and the button with it.
  cleanup();
  expect(sent(second.sent).at(-1)).toEqual({ type: "end" });
  expect(second.closed).toBe(true);
  expect(fake.sounds[1].closed).toBe(true);
});

test("the button, the shortcut and the palette press the console's one conversation", () => {
  const press = vi.spyOn(talk, "press").mockImplementation(() => undefined);
  expect(talkCommand).toMatchObject({ label: "Talk with Muxxy", keys: "mod+.", takes: [], changes: false });
  if (!("does" in talkCommand.runs)) throw new Error("the Talk command opens no page and sends nothing");
  talkCommand.runs.does();
  expect(press).toHaveBeenCalledTimes(1);
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(CAN), { status: 200 })));
  render(<MantineProvider theme={theme}><MemoryRouter><TalkButton /></MemoryRouter></MantineProvider>);
  fireEvent.click(button());
  expect(press).toHaveBeenCalledTimes(2);
});

// The panel's parts. jsdom never places a popover, so its buttons are asked for as hidden.
const question = () => screen.queryByTestId("talk-question");
const pressIn = (name: string) => fireEvent.click(within(screen.getByTestId("talk-question")).getByRole("button", { name, hidden: true }));
const lines = () => [...screen.getByTestId("talk-words").children].map((line) => [(line as HTMLElement).dataset.state ?? (line as HTMLElement).dataset.role, line.textContent]);
const ranAs = (frames: (string | ArrayBuffer)[]) => sent(frames).filter((frame) => frame.type === "ran");

test("Muxxy is told the registry's commands, and an admin's only for an admin", async () => {
  const told = async (fake: FakeTalk) => {
    await waitFor(() => expect(button().dataset.state).toBe("off"));
    const frame = sent((await turnOn(fake)).sent)[1];
    expect(frame.type).toBe("commands");
    return frame.commands as { id: string; asks: boolean }[];
  };
  const mine = await told(show());
  expect(mine.find((command) => command.id === "tasks.merge")).toMatchObject({ label: "Merge the task's pull request", takes: ["task"], asks: true, changes: true });
  expect(mine.map((command) => command.id)).not.toContain("pages.users");
  cleanup();
  forget();
  const fake = show(CAN, ["operator", "admin"]);
  await waitFor(() => expect(shown(api.me())?.roles).toContain("admin"));
  expect((await told(fake)).map((command) => command.id)).toContain("pages.users");
});

test("a question shows what will happen, to what, for how much, and its buttons answer Yes and No", async () => {
  const fake = show();
  const socket = await turnOn(fake);
  hear(fake, { type: "ask", id: "c-1", command: "goals.raise_budget", given: { goal: "g-1", amount: 60 }, about: "Speed up the build" });
  hear(fake, { type: "suggest", say: ["Yes", "No"] });
  const asks = COMMANDS.find((command) => command.id === "goals.raise_budget")?.asks;
  expect(question()?.textContent).toBe(`Raise the goal's budgetGoalSpeed up the buildAmount$60${asks?.says}${asks?.confirm}No`);
  // The question's buttons are the only yes and no on the panel.
  expect(screen.queryByText("You can say")).toBeNull();
  expect(screen.queryByRole("dialog", { name: asks?.title })).toBeNull();
  pressIn(asks?.confirm ?? "");
  expect(sent(socket.sent).at(-1)).toEqual({ type: "text", text: "Yes" });
  // A second press would answer whatever Muxxy asks next.
  for (const each of within(question()!).getAllByRole<HTMLButtonElement>("button", { hidden: true })) expect(each.disabled).toBe(true);
  hear(fake, { type: "answered", id: "c-1" });
  expect(question()).toBeNull();

  // A command whose button asks nothing is asked about too, with its own sentence under its button's own label.
  hear(fake, { type: "ask", id: "c-2", command: "tasks.tell", given: { task: "t-1", words: "Keep the old API." }, about: "Export button" });
  expect(question()?.textContent).toBe("Tell the task's agentTaskExport buttonWordsKeep the old API.Sends the task's agent a message it reads at its next turn.SendNo");
  pressIn("No");
  expect(sent(socket.sent).at(-1)).toEqual({ type: "text", text: "No" });
  // A question still open goes with the conversation.
  fireEvent.click(button());
  expect(question()).toBeNull();
});

test("a command runs its send once with no question of its own, and its line says what was done and to what", async () => {
  const sends: { url: string; method?: string }[] = [];
  let finish: () => void = () => undefined;
  const fake = show(CAN, ["operator"], (url, init) => {
    sends.push({ url, method: init.method });
    return new Promise((resolve) => (finish = () => resolve(new Response(JSON.stringify({ id: "t-1", title: "Export button", status: "running" }), { status: 200 }))));
  });
  const socket = await turnOn(fake);
  hear(fake, { type: "transcript", role: "user", text: "Yes.", final: true });
  hear(fake, { type: "run", id: "c-1", command: "tasks.merge", given: { task: "t-1" } });
  await waitFor(() => expect(sends).toEqual([{ url: "/v1/tasks/t-1/merge", method: "POST" }]));
  await waitFor(() => expect(lines()).toEqual([["user", "YouYes."], ["doing", "Merge the task's pull request: Export button"]]));
  expect(ranAs(socket.sent)).toEqual([]);
  finish();
  await waitFor(() => expect(ranAs(socket.sent)).toEqual([{ type: "ran", id: "c-1", ok: true, says: "" }]));
  expect(lines()[1]).toEqual(["done", "DoneMerge the task's pull request: Export button"]);
  expect(screen.queryByRole("dialog", { name: "Merge this pull request?" })).toBeNull();
  expect(sends).toHaveLength(1);
});

test("asked aloud to merge a change that a person approves, Muxxy opens the task's page and merges nothing", async () => {
  const approval = { waits: true, sent_back: false, needs: "sysadmin", why: "new_dev", yolo: false, presses: ["yolo", "merge"], merges: true };
  let row: object | null = { id: "t-1", title: "Export button", status: "ready", approval };
  const sends: string[] = [];
  const fake = show(CAN, ["operator"], (url) => (sends.push(url), answer({})), () => (row ? answer(row) : answer({ detail: "Not now." }, 400)));
  const socket = await turnOn(fake);
  hear(fake, { type: "run", id: "c-1", command: "tasks.merge", given: { task: "t-1" } });
  expect(await screen.findByText("the task")).toBeTruthy();
  const says = "A change to Muxxy is approved on its task's page, which is open now. Read the change there.";
  await waitFor(() => expect(ranAs(socket.sent)).toEqual([{ type: "ran", id: "c-1", ok: false, says }]));
  // Its row could not be read, so Muxxy cannot tell whether a merge would approve it.
  row = null;
  hear(fake, { type: "run", id: "c-2", command: "tasks.merge", given: { task: "t-1" } });
  await waitFor(() => expect(ranAs(socket.sent).at(-1)).toEqual({ type: "ran", id: "c-2", ok: false, says: "Muxxy could not read the task, so it did not merge it. Ask again." }));
  expect(sends).toEqual([]);
});

test("a command the service refuses tells Muxxy and the person the same sentence a page shows", async () => {
  const fake = show(CAN, ["operator"], () => answer({ detail: "Two checks are still running." }, 409));
  const socket = await turnOn(fake);
  hear(fake, { type: "run", id: "c-1", command: "tasks.merge", given: { task: "t-1" } });
  const says = "Two checks are still running. Nothing changed.";
  await waitFor(() => expect(ranAs(socket.sent)).toEqual([{ type: "ran", id: "c-1", ok: false, says }]));
  await waitFor(() => expect(lines()).toEqual([["failed", `FailedMerge the task's pull request: Export button${says}`]]));
  // Muxxy says it aloud, so no live region reads it over it.
  expect(screen.getByTestId("talk-words").querySelector("[aria-live], [role=status], [role=alert], [role=log]")).toBeNull();
});

test("a command that opens a page opens it, says what it opened and tells Muxxy the new page", async () => {
  const fake = show();
  const socket = await turnOn(fake);
  hear(fake, { type: "run", id: "c-1", command: "goals.settings", given: { goal: "g-1" } });
  expect(await screen.findByText("the goal")).toBeTruthy();
  await waitFor(() => expect(lines()).toEqual([["done", "OpenedThe goal's settings: Speed up the build"]]));
  expect(ranAs(socket.sent)).toEqual([{ type: "ran", id: "c-1", ok: true, says: "" }]);
  expect(sent(socket.sent).filter((frame) => frame.type === "page").at(-1)).toMatchObject({ goal: "g-1" });
});

test("an open frame opens a console route as a link does, tab included, and answers whether it opened", async () => {
  const fake = show();
  const socket = await turnOn(fake);
  const opened = () => sent(socket.sent).filter((frame) => frame.type === "opened");
  const ask = async (id: string, address: string) => {
    hear(fake, { type: "open", id, address });
    await waitFor(() => expect(opened().find((frame) => frame.id === id)).toBeDefined());
    return opened().find((frame) => frame.id === id);
  };
  expect(await ask("o-1", "/goals/g-1?tab=plan")).toEqual({ type: "opened", id: "o-1", ok: true });
  expect(screen.getByTestId("where").textContent).toBe("/goals/g-1?tab=plan");
  expect(await ask("o-2", "/goals/g-1?tab=work")).toEqual({ type: "opened", id: "o-2", ok: true });
  expect(screen.getByTestId("where").textContent).toBe("/goals/g-1?tab=work");
  expect(await ask("o-3", "/nowhere/at/all")).toEqual({ type: "opened", id: "o-3", ok: false });
  expect(screen.getByTestId("where").textContent).toBe("/goals/g-1?tab=work");
  // Logs is an area this person lacks.
  expect(await ask("o-4", "/sysadmin/logs")).toEqual({ type: "opened", id: "o-4", ok: false });
  expect(screen.getByTestId("where").textContent).toBe("/goals/g-1?tab=work");
});

test("an open frame opens Logs for a sysadmin", async () => {
  const fake = show(CAN, ["operator", "admin"]);
  await waitFor(() => expect(shown(api.me())?.roles).toContain("admin"));
  const socket = await turnOn(fake);
  hear(fake, { type: "open", id: "o-1", address: "/sysadmin/logs" });
  await waitFor(() => expect(sent(socket.sent).filter((frame) => frame.type === "opened")).toEqual([{ type: "opened", id: "o-1", ok: true }]));
  expect(screen.getByTestId("where").textContent).toBe("/sysadmin/logs");
});
