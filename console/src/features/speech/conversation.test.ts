import { afterEach, expect, test, vi } from "vitest";
import { NotSent } from "../../action";
import { ApiError, retries } from "../../client";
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
  expect(socket.sent).toEqual([JSON.stringify({ type: "ticket", ticket: "ticket-1" })]);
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
  expect(socket.sent).toEqual([JSON.stringify({ type: "ticket", ticket: null })]);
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
  // It goes right after the ticket, before Muxxy has answered, so the planner opens the conversation on it
  // without waiting for a frame.
  expect(texts(socket.sent).slice(0, 2).map((frame) => frame.type)).toEqual(["ticket", "page"]);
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
