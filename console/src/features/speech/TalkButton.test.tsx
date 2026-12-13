import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import type { Talk } from "./api";
import { talkCommand } from "./commands";
import { fakeTalk, PCM, type FakeTalk } from "./fakeTalk";
import { talk, whyNot } from "./talk";
import { TalkButton } from "./TalkButton";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  document.title = "";
});

const CAN: Talk = { enabled: true, chosen: true, providers: [{ provider: "openai", name: "OpenAI", set: true }] };
const NO_KEY: Talk = { enabled: false, chosen: true, providers: [{ provider: "openai", name: "OpenAI", set: false }] };
const NO_MODEL: Talk = { enabled: false, chosen: false, providers: [] };

function Go({ to }: { to: string }) {
  const navigate = useNavigate();
  return <button onClick={() => navigate(to)}>go</button>;
}

// The header's button on a fake conversation, for a person Muxxy says `may` talk or not. The conversation holds
// the same answer against a press as the console's own does (talk.ts).
function show(may: Talk = CAN, roles: string[] = ["operator"]): FakeTalk {
  vi.stubGlobal("fetch", (url: string) => Promise.resolve(new Response(JSON.stringify(url.startsWith("/v1/me/talk") ? may : { identity: "pat@example.com", roles }), { status: 200 })));
  const fake = fakeTalk({ barred: () => whyNot(may, roles.includes("admin")) });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/"]}>
        <TalkButton conversation={fake.conversation} />
        <Routes>
          <Route path="/" element={<Go to="/goals/g-1" />} />
          <Route path="/goals/:goalId" element={<p>the goal</p>} />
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

test("with no model chosen, an admin is sent to choose one and anyone else is told to ask an admin", async () => {
  show(NO_MODEL, ["operator", "admin"]);
  await waitFor(() => expect(button().dataset.state).toBe("barred"));
  expect(button().getAttribute("aria-label")).toBe("Talk with Muxxy: choose a model for it");
  fireEvent.click(button());
  expect((await screen.findByTestId("talk-barred")).textContent).toBe("Talking with Muxxy needs a model. Choose one for the job Talk with Muxxy.");
  expect(screen.getByTestId("talk-fix").getAttribute("href")).toBe("/config?kind=ai_models");
  cleanup();

  show(NO_MODEL);
  await waitFor(() => expect(button().dataset.state).toBe("barred"));
  expect(button().getAttribute("aria-label")).toBe("Talk with Muxxy: an admin has to choose a model for it");
  fireEvent.click(button());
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
