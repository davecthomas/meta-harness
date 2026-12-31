import type { ReactNode } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { api } from "../../api";
import { forget, shown } from "../../data";
import { theme } from "../../theme";
import type { Talk } from "./api";
import { talkCommand } from "./commands";
import type { Conversation } from "./conversation";
import { fakeTalk, PCM, type FakeTalk } from "./fakeTalk";
import { talk, whyNot } from "./talk";
import { TalkButton } from "./TalkButton";
import { useSpokenForm } from "./useSpokenForm";
import { AccessProvider, useServedAccess } from "../../access";
import { useUnsavedChanges } from "../../components/UnsavedChanges";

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

// New goal with something filled in, which it would drop if it were opened again. It gives the conversation its form.
function HalfFilled({ conversation }: { conversation: Conversation }) {
  useUnsavedChanges({ dirty: true, describe: "the new goal", discard: () => undefined });
  useSpokenForm(conversation, { name: "New goal", page: "/goals/new", about: "", step: 3, steps: [], fields: [], buttons: [], next: null, busy: false, asks: "", questions: [] });
  return <Where />;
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
          <Route path="/goals/new" element={<HalfFilled conversation={fake.conversation} />} />
          <Route path="/goals/:goalId" element={<><p>the goal</p><Where /><Go to="/goals/g-1?from=home&tab=plan" /></>} />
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

test("the button throbs from the press while Muxxy listens, stops while it speaks and when the conversation ends", async () => {
  const fake = show();
  const throbbing = () => button().dataset.throbbing === "true";
  expect(throbbing()).toBe(false);
  fireEvent.click(button());
  expect(button().dataset.state).toBe("opening");
  expect(throbbing()).toBe(true);
  await act(() => fake.started());
  await waitFor(() => expect(button().dataset.state).toBe("listening"));
  expect(throbbing()).toBe(true);
  expect(screen.getByTestId("talk-listening").className).toBe("mh-listen-throb");
  hear(fake, PCM(8));
  expect(button().dataset.state).toBe("speaking");
  expect(throbbing()).toBe(false);
  hear(fake, { type: "interrupted" });
  expect(throbbing()).toBe(true);
  fireEvent.click(button());
  hear(fake, { type: "ended", reason: "you", says: "You ended the conversation.", usd: "0" });
  await screen.findByTestId("talk-ended");
  expect(throbbing()).toBe(false);
});

test("a barred button never throbs", async () => {
  show(NO_KEY, ["admin"]);
  await waitFor(() => expect(button().dataset.state).toBe("barred"));
  expect(button().dataset.throbbing).toBeUndefined();
  expect(button().className).not.toContain("mh-listen-throb");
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
  // They show before anyone has said a word: Muxxy waits for the person to speak.
  expect(screen.getByTestId("talk-turn").textContent).toBe("Listening");
  expect(screen.queryByTestId("talk-words")).toBeNull();
  expect(panel.getByText("You can say")).toBeTruthy();
  expect(panel.getAllByRole("button", { hidden: true }).map((each) => each.textContent)).toEqual(["Approve it.", "Tell me more.", "Next.", "What else needs me?"]);
  fireEvent.click(panel.getByRole("button", { name: "Tell me more.", hidden: true }));
  expect(sent(socket.sent).at(-1)).toEqual({ type: "text", text: "Tell me more." });
});

test("a change of page or of its tab tells Muxxy its address, its title and the goal it shows", async () => {
  document.title = "Overview · Muxxy";
  const fake = show();
  const socket = await turnOn(fake);
  const pages = () => sent(socket.sent).filter((frame) => frame.type === "page");
  expect(pages()).toEqual([{ type: "page", address: "/", title: "Overview", goal: "", task: "" }]);
  fireEvent.click(screen.getByText("go"));
  await waitFor(() => expect(pages().at(-1)).toEqual({ type: "page", address: "/goals/g-1", title: "Overview", goal: "g-1", task: "" }));
  // The goal's page takes its title once the goal is read.
  act(() => void (document.title = "Speed up the build · Goal · Muxxy"));
  await waitFor(() => expect(pages().at(-1)).toEqual({ type: "page", address: "/goals/g-1", title: "Speed up the build · Goal", goal: "g-1", task: "" }));
  // Its open tab is part of the address, and nothing else of the query is.
  fireEvent.click(screen.getByText("go"));
  await waitFor(() => expect(pages().at(-1)).toEqual({ type: "page", address: "/goals/g-1?tab=plan", title: "Speed up the build · Goal", goal: "g-1", task: "" }));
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

test("Muxxy is told the pages this person may open and no commands, and an admin's only for an admin", async () => {
  const told = async (fake: FakeTalk) => {
    await waitFor(() => expect(button().dataset.state).toBe("off"));
    const frames = sent((await turnOn(fake)).sent);
    expect(frames.map((frame) => frame.type)).not.toContain("commands");
    const frame = frames[1];
    expect(frame.type).toBe("pages");
    return frame.pages as { address: string; may_open: boolean }[];
  };
  const mine = await told(show());
  const users = (pages: { address: string; may_open: boolean }[]) => pages.find((page) => page.address === "/sysadmin/users")?.may_open;
  expect(users(mine)).toBe(false);
  cleanup();
  forget();
  const fake = show(CAN, ["operator", "admin"]);
  await waitFor(() => expect(shown(api.me())?.roles).toContain("admin"));
  expect(users(await told(fake))).toBe(true);
});

test("a question shows what will happen, to what and for how much, and its buttons answer Yes and No", async () => {
  const fake = show();
  const socket = await turnOn(fake);
  hear(fake, { type: "ask", id: "c-1", says: "Raises the goal's budget.", given: { goal: "g-1", amount: 60 }, about: "Speed up the build" });
  hear(fake, { type: "suggest", say: ["Yes", "No"] });
  expect(question()?.textContent).toBe("Muxxy asksGoalSpeed up the buildAmount$60Raises the goal's budget.YesNo");
  // The question's buttons are the only yes and no on the panel.
  expect(screen.queryByText("You can say")).toBeNull();
  pressIn("Yes");
  expect(sent(socket.sent).at(-1)).toEqual({ type: "text", text: "Yes" });
  // A second press would answer whatever Muxxy asks next.
  for (const each of within(question()!).getAllByRole<HTMLButtonElement>("button", { hidden: true })) expect(each.disabled).toBe(true);
  hear(fake, { type: "answered", id: "c-1" });
  expect(question()).toBeNull();

  hear(fake, { type: "ask", id: "c-2", says: "Sends the task's agent a message.", given: { task: "t-1", words: "Keep the old API." }, about: "Export button" });
  expect(question()?.textContent).toBe("Muxxy asksTaskExport buttonWordsKeep the old API.Sends the task's agent a message.YesNo");
  pressIn("No");
  expect(sent(socket.sent).at(-1)).toEqual({ type: "text", text: "No" });
  // A question still open goes with the conversation.
  fireEvent.click(button());
  expect(question()).toBeNull();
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

test("New goal opened again keeps what the person has filled in, and its form is told before it is said to be open", async () => {
  const fake = show();
  const socket = await turnOn(fake);
  hear(fake, { type: "open", id: "o-1", address: "/goals/new?step=3&from=describe" });
  await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/goals/new?step=3&from=describe"));

  hear(fake, { type: "open", id: "o-2", address: "/goals/new" });
  await waitFor(() => expect(sent(socket.sent).filter((frame) => frame.type === "opened")).toContainEqual({ type: "opened", id: "o-2", ok: true }));
  expect(screen.getByTestId("where").textContent).toBe("/goals/new?step=3&from=describe");
  expect(sent(socket.sent).map((frame) => frame.type).filter((type) => type === "form" || type === "opened")).toEqual(["form", "opened", "opened"]);
});

test("an open frame opens Logs for a sysadmin", async () => {
  const fake = show(CAN, ["operator", "admin"]);
  await waitFor(() => expect(shown(api.me())?.roles).toContain("admin"));
  const socket = await turnOn(fake);
  hear(fake, { type: "open", id: "o-1", address: "/sysadmin/logs" });
  await waitFor(() => expect(sent(socket.sent).filter((frame) => frame.type === "opened")).toEqual([{ type: "opened", id: "o-1", ok: true }]));
  expect(screen.getByTestId("where").textContent).toBe("/sysadmin/logs");
});
