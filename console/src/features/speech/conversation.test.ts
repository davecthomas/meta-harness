import { afterEach, expect, test, vi } from "vitest";
import { NotSent, unsent, type Failure } from "../../action";
import { ApiError, KINDS, retries } from "../../client";
import { opens, sending, sends, type Command, type Given } from "../../commands";
import { fakeTime, pass } from "../../testClock";
import { LAST_FRAME_MS, talkAddress, type Barred } from "./conversation";
import { fakeTalk, PCM, STARTED } from "./fakeTalk";

afterEach(() => vi.restoreAllMocks());

const texts = (sent: (string | ArrayBuffer)[]) => sent.filter((frame): frame is string => typeof frame === "string").map((frame) => JSON.parse(frame));

test("a press opens the socket on the edge's address with the ticket as its first frame, and a second press ends it", async () => {
  const { conversation, sockets, sounds, open } = fakeTalk();
  conversation.press();
  expect(conversation.shown().state).toBe("opening");
  const socket = await open();
  expect(socket.address).toBe("wss://edge.test/v1/me/talk");
  expect(texts(socket.sent)).toEqual([{ type: "ticket", ticket: "ticket-1" }, { type: "commands", commands: [] }, { type: "pages", pages: [] }]);
  socket.hears.frame(STARTED);
  expect(conversation.shown().state).toBe("listening");
  expect(sounds[0].listening?.rate).toBe(16000);

  conversation.press();
  expect(texts(socket.sent).at(-1)).toEqual({ type: "end" });
  // The microphone goes back at the press, before the planner answers.
  expect(sounds[0].closed).toBe(true);
  expect(conversation.shown()).toMatchObject({ state: "ended", ended: null, failed: null });
  socket.hears.frame(JSON.stringify({ type: "ended", reason: "you", says: "You ended the conversation.", usd: "0.1234" }));
  expect(conversation.shown().ended).toEqual({ reason: "you", says: "You ended the conversation.", usd: "0.1234" });
  expect(socket.closed).toBe(true);
  expect(sockets).toHaveLength(1);
});

test("locally the socket opens on the page's own address, and the first frame is still the ticket, which is null", async () => {
  const { conversation, open } = fakeTalk({ ticket: () => Promise.resolve({ base: "", ticket: null }) });
  conversation.press();
  const socket = await open();
  expect(socket.address).toBe(`${window.location.origin.replace(/^http/, "ws")}/v1/me/talk`);
  expect(texts(socket.sent)[0]).toEqual({ type: "ticket", ticket: null });
  expect(talkAddress("", "https://muxxy.example")).toBe("wss://muxxy.example/v1/me/talk");
});

test("the microphone's sound goes up the whole time, silence included, and no sound goes up before Muxxy has started", async () => {
  const { conversation, sounds, started } = fakeTalk();
  conversation.press();
  const socket = await started();
  const silence = new ArrayBuffer(1024);
  sounds[0].listening?.frame(silence);
  // While Muxxy speaks too: the gateway keeps time by the sound it receives.
  socket.hears.frame(PCM(4));
  expect(conversation.shown().state).toBe("speaking");
  sounds[0].listening?.frame(silence);
  expect(socket.sent.filter((frame) => frame === silence)).toHaveLength(2);
});

test("Muxxy's voice plays as it arrives, and `interrupted` stops it at once", async () => {
  const { conversation, sounds, started } = fakeTalk();
  conversation.press();
  const socket = await started();
  const voice = PCM(8);
  socket.hears.frame(voice);
  expect(sounds[0].played).toEqual([{ pcm: voice, rate: 24000 }]);
  expect(conversation.shown().state).toBe("speaking");
  socket.hears.frame(JSON.stringify({ type: "interrupted" }));
  expect(sounds[0].stopped).toBe(1);
  expect(conversation.shown().state).toBe("listening");
  // Its voice ending by itself gives the turn back too.
  socket.hears.frame(voice);
  sounds[0].playing(false);
  expect(conversation.shown().state).toBe("listening");
});

test("the words of both sides are kept oldest first, and a line that may still change is replaced where it stands", async () => {
  const { conversation, started } = fakeTalk();
  conversation.press();
  const socket = await started();
  const say = (role: string, text: string, final: boolean) => socket.hears.frame(JSON.stringify({ type: "transcript", role, text, final }));
  say("assistant", "Two things need you. The first is a plan to approve.", false);
  say("user", "Approve", false);
  say("user", "Approve it.", true);
  // Muxxy's words are final once its voice has played, after the person has answered.
  say("assistant", "Two things need you.", true);
  expect(conversation.shown().words).toEqual([
    { role: "assistant", text: "Two things need you.", final: true },
    { role: "user", text: "Approve it.", final: true },
  ]);
  // Words cut to nothing leave no line.
  say("assistant", "Done", false);
  say("assistant", "", true);
  expect(conversation.shown().words).toHaveLength(2);
  socket.hears.frame(JSON.stringify({ type: "user_speech_started" }));
  expect(conversation.shown().you).toBe(true);
  socket.hears.frame(JSON.stringify({ type: "user_speech_ended" }));
  expect(conversation.shown().you).toBe(false);
});

test("up to four things to say are kept, and saying one sends its words as a `text` frame", async () => {
  const { conversation, started } = fakeTalk();
  conversation.press();
  const socket = await started();
  socket.hears.frame(JSON.stringify({ type: "suggest", say: ["Approve it.", "Tell me more.", "Next.", "What else needs me?", "Stop.", 7] }));
  expect(conversation.shown().say).toEqual(["Approve it.", "Tell me more.", "Next.", "What else needs me?"]);
  conversation.say("Tell me more.");
  expect(texts(socket.sent).at(-1)).toEqual({ type: "text", text: "Tell me more." });
});

test("Muxxy is told the open page at the start and at each change, once each", async () => {
  const { conversation, started } = fakeTalk();
  conversation.page({ title: "Overview" });
  conversation.press();
  const socket = await started();
  const pages = () => texts(socket.sent).filter((frame) => frame.type === "page");
  expect(pages()).toEqual([{ type: "page", title: "Overview", goal: "", task: "" }]);
  // It goes before Muxxy has answered, right after the ticket and the commands, which the planner waits for.
  expect(texts(socket.sent).map((frame) => frame.type)).toEqual(["ticket", "commands", "pages", "page"]);
  conversation.page({ title: "Overview" });
  expect(pages()).toHaveLength(1);
  conversation.page({ title: "Speed up the build · Goal", goal: "g-1" });
  conversation.page({ title: "Fix the cache · Task", task: "t-1" });
  expect(pages().slice(1)).toEqual([
    { type: "page", title: "Speed up the build · Goal", goal: "g-1", task: "" },
    { type: "page", title: "Fix the cache · Task", goal: "", task: "t-1" },
  ]);
});

test("the planner's `ended` frame ends the conversation with its sentence and its cost, and the microphone goes back", async () => {
  const { conversation, sounds, started } = fakeTalk();
  conversation.press();
  const socket = await started();
  socket.hears.frame(JSON.stringify({ type: "suggest", say: ["Next."] }));
  socket.hears.frame(JSON.stringify({ type: "ended", reason: "time", says: "The conversation reached its time limit. Press Talk to start another.", usd: "0.4189" }));
  expect(conversation.shown()).toMatchObject({ state: "ended", say: [], ended: { reason: "time", usd: "0.4189" } });
  expect(sounds[0].closed).toBe(true);
  expect(socket.closed).toBe(true);
  // Its own closing of the socket says nothing more.
  socket.hears.closed();
  expect(conversation.shown().failed).toBeNull();
});

test("a conversation the planner never opened says the planner's own sentence, and is not tried again", async () => {
  const { conversation, sockets, open } = fakeTalk();
  conversation.press();
  const socket = await open();
  socket.hears.frame(JSON.stringify({ type: "ended", reason: "off", says: "Add an API key for OpenAI on the Settings page, then press Talk.", usd: "0" }));
  socket.hears.closed();
  expect(conversation.shown()).toMatchObject({ state: "ended", ended: { reason: "off", says: "Add an API key for OpenAI on the Settings page, then press Talk." } });
  expect(sockets).toHaveLength(1);
});

test("a socket that does not open is opened again with a new ticket, and after the last try the failure says what to do", async () => {
  vi.spyOn(console, "warn").mockImplementation(() => {});
  const { conversation, sockets, sounds } = fakeTalk();
  conversation.press();
  for (let attempt = 1; attempt <= retries.attempts; attempt++) {
    await vi.waitFor(() => expect(sockets).toHaveLength(attempt));
    expect(conversation.shown().state).toBe("opening");
    // A handshake refused with 403 and a network that fails look the same to a page: the socket closes.
    sockets[attempt - 1].hears.closed();
  }
  expect(sockets.map((socket) => socket.ticket)).toEqual(["ticket-1", "ticket-2", "ticket-3", "ticket-4"]);
  expect(conversation.shown().failed).toMatchObject({ said: "Muxxy could not open the conversation.", next: "Check your connection, then press Talk again. If it keeps failing, reload the page." });
  expect(conversation.shown().state).toBe("ended");
  expect(sounds[0].closed).toBe(true);
  expect(console.warn).toHaveBeenCalledTimes(retries.attempts - 1);
});

test("a socket the browser refuses to make at all is not tried again, and the failure says what to do", async () => {
  const { conversation, sounds, asked } = fakeTalk({
    socket: () => {
      throw new DOMException("An insecure WebSocket connection may not be initiated from a page loaded over HTTPS.", "SecurityError");
    },
  });
  conversation.press();
  await vi.waitFor(() => expect(conversation.shown().state).toBe("ended"));
  expect(conversation.shown().failed).toMatchObject({ said: "Muxxy could not open the conversation." });
  expect(asked()).toBe(1);
  expect(sounds[0].closed).toBe(true);
});

test("a ticket that is refused is not asked for again, and one that fails for a moment is", async () => {
  vi.spyOn(console, "warn").mockImplementation(() => {});
  const refusedOnce = fakeTalk({ ticket: () => Promise.reject(new ApiError(403, "You cannot talk with Muxxy from this address.")) });
  refusedOnce.conversation.press();
  await vi.waitFor(() => expect(refusedOnce.conversation.shown().state).toBe("ended"));
  expect(refusedOnce.asked()).toBe(1);
  expect(refusedOnce.conversation.shown().failed).toMatchObject({ said: "You cannot talk with Muxxy from this address.", next: "Press Talk to try again." });

  let fails = 1;
  const flaky = fakeTalk({ ticket: () => (fails-- > 0 ? Promise.reject(new TypeError("Failed to fetch")) : Promise.resolve({ base: "", ticket: "second" })) });
  flaky.conversation.press();
  const socket = await flaky.open();
  expect(socket.ticket).toBe("second");
  expect(flaky.asked()).toBe(2);
});

test("a browser that gives no microphone opens no socket, and the failure is the sound's own, with what to do", async () => {
  const { conversation, sockets, asked } = fakeTalk({ microphone: () => Promise.reject(new NotSent("The browser did not allow the microphone.", "Allow it for this site in the address bar, then press Talk again.")) });
  await conversation.start();
  expect(conversation.shown()).toMatchObject({ state: "ended", failed: { said: "The browser did not allow the microphone.", next: "Allow it for this site in the address bar, then press Talk again." } });
  expect(sockets).toHaveLength(0);
  expect(asked()).toBe(0);
});

test("a person who cannot talk is told why at the press, and nothing is opened", async () => {
  const barred: Barred = { tip: "Talk with Muxxy: add an API key for OpenAI", said: "To talk with Muxxy, add an API key for OpenAI.", fix: { label: "Add a model key", to: "/settings#model-keys" } };
  const { conversation, sockets, sounds } = fakeTalk({ barred });
  conversation.press();
  expect(conversation.shown()).toMatchObject({ state: "ended", barred });
  expect(sounds).toHaveLength(0);
  expect(sockets).toHaveLength(0);
  conversation.dismiss();
  expect(conversation.shown().state).toBe("off");
});

test("a second press before Muxxy has answered opens nothing more and shows nothing", async () => {
  const { conversation, sockets, sounds, open } = fakeTalk();
  conversation.press();
  const socket = await open();
  conversation.press();
  expect(conversation.shown().state).toBe("off");
  expect(socket.closed).toBe(true);
  expect(sounds[0].closed).toBe(true);
  // What the closed socket still says is not heard.
  socket.hears.frame(STARTED);
  socket.hears.closed();
  expect(conversation.shown().state).toBe("off");
  expect(sockets).toHaveLength(1);
});

test("a connection lost while talking ends the conversation and says so, and is not opened again", async () => {
  const { conversation, sockets, sounds, started } = fakeTalk();
  conversation.press();
  const socket = await started();
  socket.hears.closed();
  expect(conversation.shown()).toMatchObject({ state: "ended", failed: { said: "The connection to Muxxy was lost, so the conversation ended.", next: "Press Talk to start another." } });
  expect(sounds[0].closed).toBe(true);
  expect(sockets).toHaveLength(1);
});

test("when the planner's last frame never comes, the conversation the person ended still says it ended", async () => {
  const { conversation, started } = fakeTalk();
  conversation.press();
  const socket = await started();
  fakeTime();
  conversation.end();
  expect(conversation.shown().ended).toBeNull();
  await pass(LAST_FRAME_MS);
  expect(conversation.shown()).toMatchObject({ state: "ended", ended: { reason: "you", says: "You ended the conversation.", usd: "" } });
  expect(socket.closed).toBe(true);
});

test("closing the panel while talking tells the planner, lets go of everything and shows nothing", async () => {
  const { conversation, sounds, started } = fakeTalk();
  const told = vi.fn();
  conversation.watch(told);
  conversation.press();
  const socket = await started();
  conversation.dismiss();
  expect(texts(socket.sent).at(-1)).toEqual({ type: "end" });
  expect(socket.closed).toBe(true);
  expect(sounds[0].closed).toBe(true);
  expect(conversation.shown().state).toBe("off");
  expect(told).toHaveBeenCalled();
});

const MERGE = sending("test.merge", "Merge the task's pull request", "Merges it.", ["task"], sends("mergeTask", (given) => [given.task ?? ""]), { title: "Merge?", says: "Merges it.", confirm: "Merge" });
const RAISE = sending("test.raise", "Raise the task's spend limit", "Raises it.", ["task", "amount"], sends("decideBudget", (given) => [given.task ?? "", "raise", given.amount]));
const TASKS: Command = { id: "test.tasks", label: "Tasks", says: "Opens the Tasks page.", takes: [], changes: false, runs: opens(() => "/tasks") };

// A conversation that has started on a console that can run the three commands above. run: what comes of each run,
// in place of one that is done at once. ran: each command run, with what it was given. answers: the `ran` frames sent.
async function runner(run: (command: Command, given: Given) => Promise<Failure | null> = () => Promise.resolve(null)) {
  const fake = fakeTalk();
  const ran: [string, Given][] = [];
  fake.conversation.can({
    commands: [MERGE, RAISE, TASKS],
    run: (command, given) => {
      ran.push([command.id, given]);
      return run(command, given);
    },
    pages: [],
    open: () => Promise.resolve(true),
  });
  fake.conversation.press();
  const socket = await fake.started();
  const hear = (frame: object) => socket.hears.frame(JSON.stringify(frame));
  const answers = () => texts(socket.sent).filter((frame) => frame.type === "ran");
  const done = (count: number) => vi.waitFor(() => expect(answers()).toHaveLength(count));
  return { ...fake, socket, hear, ran, answers, done };
}

test("Muxxy is told the commands the console can run as the first frame after the ticket, on every socket opened", async () => {
  vi.spyOn(console, "warn").mockImplementation(() => {});
  const { conversation, sockets, open } = fakeTalk();
  conversation.page({ title: "Overview" });
  conversation.can({ commands: [RAISE, TASKS], run: () => Promise.resolve(null), pages: [], open: () => Promise.resolve(true) });
  conversation.press();
  const first = await open();
  expect(texts(first.sent).map((frame) => frame.type)).toEqual(["ticket", "commands", "pages", "page"]);
  expect(texts(first.sent)[1].commands).toEqual([
    { id: "test.raise", label: "Raise the task's spend limit", says: "Raises it.", takes: ["task", "amount"], may: [], asks: true, changes: true },
    { id: "test.tasks", label: "Tasks", says: "Opens the Tasks page.", takes: [], may: [], asks: false, changes: false },
  ]);
  first.hears.closed();
  await vi.waitFor(() => expect(sockets).toHaveLength(2));
  sockets[1].hears.open();
  expect(texts(sockets[1].sent).map((frame) => frame.type)).toEqual(["ticket", "commands", "pages", "page"]);
});

test("a command Muxxy names runs at once with what it was given, and its line stands where it ran among the words", async () => {
  let finish: (why: null) => void = () => undefined;
  const { conversation, hear, ran, answers, done } = await runner(() => new Promise((resolve) => (finish = resolve)));
  hear({ type: "transcript", role: "user", text: "Raise it to $40.", final: true });
  hear({ type: "run", id: "c-1", command: "test.raise", given: { task: "t-1", amount: 40 } });
  await vi.waitFor(() => expect(ran).toEqual([["test.raise", { task: "t-1", amount: 40 }]]));
  hear({ type: "transcript", role: "assistant", text: "Raising it.", final: true });
  expect(conversation.shown().words[1]).toMatchObject({ role: "did", command: RAISE, doing: true, failure: null });
  expect(answers()).toEqual([]);
  finish(null);
  await done(1);
  expect(answers()).toEqual([{ type: "ran", id: "c-1", ok: true, says: "" }]);
  expect(conversation.shown().words.map((line) => line.role)).toEqual(["user", "did", "assistant"]);
  expect(conversation.shown().words[1]).toMatchObject({ doing: false, failure: null });
});

test("what Muxxy understood stands among the words, and a command the console ran keeps its one line", async () => {
  const { conversation, hear, done } = await runner();
  hear({ type: "transcript", role: "user", text: "Open the tasks, then tell me about the export.", final: true });
  hear({ type: "run", id: "c-1", command: "test.tasks", given: {} });
  await done(1);
  hear({ type: "understood", call: "c-1", ended: "ran", says: "Understood: Tasks. Done." });
  hear({ type: "understood", call: "c-2", ended: "answered", says: "Understood a question about the goal 'Export', and answered it." });
  // One the console was never asked to run, such as a command Muxxy had to ask about first, has the planner's line.
  hear({ type: "understood", call: "c-3", ended: "asked", says: "Understood: Merge the task's pull request, 'Export'. Asked you first." });
  // A frame with no sentence shows nothing.
  hear({ type: "understood", call: "c-4", ended: "ran" });
  expect(conversation.shown().words.map((line) => (line.role === "did" ? line.command.id : line.role === "understood" ? line.says : line.role))).toEqual([
    "user",
    "test.tasks",
    "Understood a question about the goal 'Export', and answered it.",
    "Understood: Merge the task's pull request, 'Export'. Asked you first.",
  ]);
});

test("commands run one at a time, in the order they came", async () => {
  const finish: (() => void)[] = [];
  const { hear, ran, answers, done } = await runner(() => new Promise((resolve) => finish.push(() => resolve(null))));
  hear({ type: "run", id: "c-1", command: "test.merge", given: { task: "t-1" } });
  hear({ type: "run", id: "c-2", command: "test.tasks", given: {} });
  await vi.waitFor(() => expect(finish).toHaveLength(1));
  await Promise.resolve();
  expect(ran.map(([id]) => id)).toEqual(["test.merge"]);
  finish[0]();
  await vi.waitFor(() => expect(finish).toHaveLength(2));
  finish[1]();
  await done(2);
  expect(answers().map((frame) => frame.id)).toEqual(["c-1", "c-2"]);
});

test("every command that did not run is answered with why and what to do, and the next one still runs", async () => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  let turn = 0;
  const { conversation, hear, ran, answers, done } = await runner(() => {
    turn++;
    if (turn === 1) return Promise.resolve(unsent("Two checks are still running.", "Nothing changed."));
    if (turn === 2) return Promise.reject(new Error("A command ran without its round."));
    return Promise.resolve(null);
  });
  hear({ type: "run", id: "refused", command: "test.merge", given: { task: "t-1" } });
  hear({ type: "run", id: "broke", command: "test.merge", given: { task: "t-1" } });
  hear({ type: "run", id: "unknown", command: "goals.delete_everything", given: {} });
  hear({ type: "run", id: "lacks", command: "test.raise", given: { task: "t-1", amount: "forty" } });
  hear({ type: "run", id: "bare", command: "test.raise" });
  hear({ type: "run", id: "well", command: "test.tasks" });
  await done(6);
  expect(answers()).toEqual([
    { type: "ran", id: "refused", ok: false, says: "Two checks are still running. Nothing changed." },
    { type: "ran", id: "broke", ok: false, says: "Muxxy cannot do that from a conversation. Do it on the page." },
    { type: "ran", id: "unknown", ok: false, says: "Muxxy cannot do that from a conversation. Do it on the page." },
    { type: "ran", id: "lacks", ok: false, says: '"Raise the task\'s spend limit" was not told all it needs. Say how much, in dollars.' },
    { type: "ran", id: "bare", ok: false, says: '"Raise the task\'s spend limit" was not told all it needs. Say which task it is for. Say how much, in dollars.' },
    { type: "ran", id: "well", ok: true, says: "" },
  ]);
  // One that lacked something was never run, and one the console does not have leaves no line.
  expect(ran.map(([id]) => id)).toEqual(["test.merge", "test.merge", "test.tasks"]);
  expect(conversation.shown().words).toHaveLength(5);
});

test("a command that was under way when the conversation ended still says what came of it, and one that waited does not run", async () => {
  const finish: (() => void)[] = [];
  const { conversation, socket, hear, ran, answers, done } = await runner(() => new Promise((resolve) => finish.push(() => resolve(null))));
  hear({ type: "run", id: "c-1", command: "test.merge", given: { task: "t-1" } });
  hear({ type: "run", id: "c-2", command: "test.merge", given: { task: "t-2" } });
  await vi.waitFor(() => expect(finish).toHaveLength(1));
  conversation.end();
  finish[0]();
  await done(2);
  expect(ran).toHaveLength(1);
  expect(answers()).toEqual([
    { type: "ran", id: "c-1", ok: true, says: "" },
    { type: "ran", id: "c-2", ok: false, says: "The conversation ended before this was done. Do it on the page." },
  ]);
  expect(conversation.shown().words).toMatchObject([{ role: "did", doing: false, failure: null }]);
  // A conversation started since holds nothing of it.
  socket.hears.frame(JSON.stringify({ type: "ended", reason: "you", says: "You ended the conversation.", usd: "0" }));
  expect(conversation.shown().words).toHaveLength(1);
  conversation.press();
  expect(conversation.shown().words).toEqual([]);
});

test("a question shows from `ask` to `answered`, and its Yes and No are not offered again among what to say", async () => {
  const { conversation, hear } = await runner();
  hear({ type: "suggest", say: ["Yes", "Next"] });
  expect(conversation.shown().say).toEqual(["Yes", "Next"]);
  hear({ type: "ask", id: "c-1", command: "test.merge", given: { task: "t-1" }, about: "Export button" });
  hear({ type: "suggest", say: ["Yes", "No"] });
  expect(conversation.shown()).toMatchObject({ asked: { id: "c-1", command: MERGE, given: { task: "t-1" }, about: "Export button" }, say: [] });
  // Another question's answer leaves this one.
  hear({ type: "answered", id: "c-0" });
  expect(conversation.shown().asked?.id).toBe("c-1");
  hear({ type: "answered", id: "c-1" });
  expect(conversation.shown()).toMatchObject({ asked: null, say: [] });
  // One about nothing has no title, and one Muxxy was never told of leaves the planner's Yes and No to press.
  hear({ type: "ask", id: "c-2", command: "test.tasks", given: {}, about: null });
  expect(conversation.shown().asked).toMatchObject({ id: "c-2", about: "" });
});

test("a question from `do` shows its words and every input, and Yes and No answer it", async () => {
  const { conversation, sockets, hear } = await runner();
  const given = { title: "Speed up the build", "spec.path": "docs/spec.md", "spec.repo": "acme/api", repos: ["acme/api", "acme/web"], autonomy: "full" };
  hear({ type: "ask", id: "q-1", command: "goals.create", says: "Creates the goal.", about: "Speed up the build", given });
  hear({ type: "suggest", say: ["Yes", "No", "Later"] });
  expect(conversation.shown().asked).toEqual({ id: "q-1", says: "Creates the goal.", command: undefined, about: "Speed up the build", given });
  expect(conversation.shown().say).toEqual(["Later"]);
  conversation.say("Yes");
  conversation.say("No");
  expect(sockets[0].sent.slice(-2)).toEqual([JSON.stringify({ type: "text", text: "Yes" }), JSON.stringify({ type: "text", text: "No" })]);
  hear({ type: "answered", id: "q-1" });
  expect(conversation.shown().asked).toBeNull();
});

test("a question goes when the conversation ends, however it ends", async () => {
  const asks = { type: "ask", id: "c-1", command: "test.merge", given: { task: "t-1" }, about: "Export button" };
  const byPerson = await runner();
  byPerson.hear(asks);
  byPerson.conversation.end();
  expect(byPerson.conversation.shown()).toMatchObject({ state: "ended", asked: null });
  const byPlanner = await runner();
  byPlanner.hear(asks);
  byPlanner.hear({ type: "ended", reason: "time", says: "The conversation reached its time limit.", usd: "0.1" });
  expect(byPlanner.conversation.shown()).toMatchObject({ state: "ended", asked: null });
});

test("a changed frame tells the store of the goal or the task it names with every kind, and an empty one tells it nothing", async () => {
  const changed = vi.fn();
  const { conversation, started } = fakeTalk({ changed });
  conversation.press();
  const socket = await started();
  socket.hears.frame(JSON.stringify({ type: "changed", goal: "g-1", task: "" }));
  socket.hears.frame(JSON.stringify({ type: "changed", goal: "", task: "t-2" }));
  socket.hears.frame(JSON.stringify({ type: "changed", goal: "", task: "" }));
  expect(changed).toHaveBeenCalledTimes(2);
  expect(changed).toHaveBeenNthCalledWith(1, { kinds: KINDS, goal: "g-1", task: null });
  expect(changed).toHaveBeenNthCalledWith(2, { kinds: KINDS, goal: null, task: "t-2" });
});

test("an open frame is answered with whether the page opened, and with false when the call throws or the conversation has ended", async () => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  const { conversation, started } = fakeTalk();
  const opened: string[] = [];
  conversation.can({
    commands: [],
    run: () => Promise.resolve(null),
    pages: [],
    open: (address) => {
      opened.push(address);
      if (address === "/boom") return Promise.reject(new Error("no"));
      return Promise.resolve(address !== "/nowhere");
    },
  });
  conversation.press();
  const socket = await started();
  const answers = () => texts(socket.sent).filter((frame) => frame.type === "opened");
  for (const [id, address] of [["o-1", "/goals"], ["o-2", "/nowhere"], ["o-3", "/boom"]]) socket.hears.frame(JSON.stringify({ type: "open", id, address }));
  await vi.waitFor(() => expect(answers()).toHaveLength(3));
  expect(answers()).toEqual([
    { type: "opened", id: "o-1", ok: true },
    { type: "opened", id: "o-2", ok: false },
    { type: "opened", id: "o-3", ok: false },
  ]);
  conversation.end();
  socket.hears.frame(JSON.stringify({ type: "open", id: "o-4", address: "/goals" }));
  await vi.waitFor(() => expect(answers()).toHaveLength(4));
  expect(answers()[3]).toEqual({ type: "opened", id: "o-4", ok: false });
  expect(opened).toEqual(["/goals", "/nowhere", "/boom"]);
});
