import { failureText, NotSent, unsent, type Failure } from "../../action";
import type { Ticket } from "../../api";
import { KINDS, refused, retries, waitBefore, type Change } from "../../client";
import type { Command, Given } from "../../commands";
import { errorMore, errorText } from "../../errorText";
import type { PageEntry } from "./pages";
import { commandFrame, givenIn, missing } from "./spoken";

// A spoken conversation with Muxxy, as the console holds it: one socket to the planner (WS /v1/me/talk), the
// microphone's sound going up and Muxxy's voice coming down. Nothing here draws: TalkButton shows what `shown`
// returns. The socket and the sound are parts handed in, so a test holds a conversation with neither. So is what
// the console can do for the person (Can).
//
// What goes over the socket is the planner's contract (src/meta_harness/planner/talk.py). The console sends the
// ticket first and the commands it can run second, then sound as bytes the whole time, `text` for a suggestion or
// an answer pressed, `page` when the open page changes, `pages` right after the commands, `opened` for each page it was told to open, `ran` for each command it was told to run and `end`. The
// planner sends `started`, the words of both sides, whose turn it is, what to say next, Muxxy's voice as bytes,
// `understood` for what it took each thing said to mean, `ask` and `answered` around a question about a command,
// `run` for a command to run now, and last `ended`.

// off: no conversation, and nothing to show. opening: the press was made and Muxxy has not answered yet.
// listening, speaking: the conversation is on, and Muxxy's voice is silent or playing. ended: it is over, or the
// press started none, and the panel says why.
export type State = "off" | "opening" | "listening" | "speaking" | "ended";

// One thing said. final: false while the words may still change.
export interface Line {
  role: "user" | "assistant";
  text: string;
  final: boolean;
}

// A command Muxxy had the console run, in its place among what was said. doing: it is under way. failure: why it
// did not happen, once it has not.
export interface Did {
  role: "did";
  // The id of Muxxy's call to run it.
  call: string;
  command: Command;
  given: Given;
  doing: boolean;
  failure: Failure | null;
}

// What Muxxy took something the person said to mean, in the planner's one sentence, in its place among what was
// said. A command the console ran has its own line (Did) in place of this one.
export interface Understood {
  role: "understood";
  says: string;
}

// A question of Muxxy's: whether to go on with what it was given. says: the question's words. about: the title of
// the goal or the task it is for, "" when it is for neither. given: every input as the planner sent it. command:
// the console's own command it is about, when it is one.
export interface Asked {
  id: string;
  says: string;
  command?: Command;
  given: Record<string, unknown>;
  about: string;
}

// What a press on a question's buttons says for the person.
export const YES = "Yes";
export const NO = "No";

// What the console can do for the person. commands: the ones Muxxy is told of as a conversation opens (spoken.ts).
// run: runs one as its button does, and resolves why it did not happen, or null once it has. pages: the pages Muxxy
// may open, told with the commands (pages.ts). open: goes to the page at an address the planner names, and resolves
// whether it opened.
export interface Can {
  commands: readonly Command[];
  run: (command: Command, given: Given) => Promise<Failure | null>;
  pages: readonly PageEntry[];
  open: (address: string) => Promise<boolean>;
}

// The planner's last frame: why the conversation ended, one sentence to show as it is, and what it cost in
// dollars, "" when Muxxy never said.
export interface Ended {
  reason: string;
  says: string;
  usd: string;
}

// What keeps this person from talking, before any press: the button's tooltip, the sentence under the button
// once pressed, and the page that turns talking on, when this person can open it.
export interface Barred {
  tip: string;
  said: string;
  fix: { label: string; to: string } | null;
}

// What the open page is, for Muxxy to know what "this goal" means.
export interface Page {
  title: string;
  goal?: string;
  task?: string;
}

// What the console shows of a conversation. One of ended, failed and barred says why state is "ended"; with none
// of them, the person ended it and the planner's last frame is still on its way.
export interface Shown {
  state: State;
  // Whether the person is speaking now, as the planner hears it.
  you: boolean;
  // What both sides said, what Muxxy understood and what it had done, oldest first.
  words: readonly (Line | Did | Understood)[];
  // The question Muxxy waits on an answer to.
  asked: Asked | null;
  // Up to four things the person can say next.
  say: readonly string[];
  ended: Ended | null;
  failed: Failure | null;
  barred: Barred | null;
}

// The sound of one conversation (sound.ts). Sound is 16-bit mono PCM, little-endian, both ways.
export interface Sound {
  // Asks the browser for the microphone. Rejects with NotSent when the browser has none to give.
  open(): Promise<void>;
  // From here on, hands the microphone's sound to `frame` in pieces at `rate` samples a second, silence included.
  listen(rate: number, frame: (pcm: ArrayBuffer) => void): Promise<void>;
  // Plays a piece of Muxxy's voice, at `rate` samples a second, right after the piece before it.
  play(pcm: ArrayBuffer, rate: number): void;
  // Stops Muxxy's voice at once and drops what waited to play.
  stop(): void;
  // Gives the microphone back and plays nothing more.
  close(): void;
}

// The socket to the planner: what the conversation does with it.
export interface Socket {
  send(data: string | ArrayBuffer): void;
  close(): void;
}

// What a socket tells the conversation: it opened, a frame arrived, it closed. A socket that never opened
// closes too.
export interface Hears {
  open(): void;
  frame(data: unknown): void;
  closed(): void;
}

// What a conversation is made of. barred: what keeps this person from talking now, or null. ticket: where the
// socket opens and the ticket that opens it, asked at each try. sound: one conversation's sound, which says
// when Muxxy's voice starts and when the last of it has played.
export interface Parts {
  barred: () => Barred | null;
  ticket: () => Promise<Ticket>;
  socket: (address: string, hears: Hears) => Socket;
  sound: (playing: (now: boolean) => void) => Sound;
  // Tells the store that a goal or a task changed, so every view of it reads again (`changed` in data.ts).
  changed: (what: Change) => void;
}

export interface Conversation {
  // The pair useSyncExternalStore takes, as the store's own reads give (data.ts).
  watch: (tell: () => void) => () => void;
  shown: () => Shown;
  // One press of Talk, from the button, the shortcut or the palette: ends the conversation that is on, else
  // starts one.
  press: () => void;
  start: () => Promise<void>;
  // Says the words for the person, as a suggestion pressed does.
  say: (text: string) => void;
  // The open page, told to Muxxy at the start and whenever it changes.
  page: (now: Page) => void;
  // What the console can do for the person now. The next conversation is told of it as it opens.
  can: (now: Can) => void;
  // Ends the conversation, and keeps why it ended and what it cost on show.
  end: () => void;
  // Ends the conversation and shows nothing more: the panel was closed, the person signed out or the page closed.
  dismiss: () => void;
}

// The address a conversation's socket opens on: the edge's own (`base`), or this page's when the edge gave none.
export function talkAddress(base: string, own: string = window.location.origin): string {
  return `${(base || own).replace(/^http/, "ws")}/v1/me/talk`;
}

// How long the console waits for the planner's last frame once the person ends a conversation. The planner
// waits five seconds for the gateway's last report of the cost before it sends it.
export const LAST_FRAME_MS = 8000;

const OFF: Shown = { state: "off", you: false, words: [], asked: null, say: [], ended: null, failed: null, barred: null };
const AGAIN = "Press Talk to try again.";

const NOT_OPENED = unsent("Muxxy could not open the conversation.", "Check your connection, then press Talk again. If it keeps failing, reload the page.");
const LOST = unsent("The connection to Muxxy was lost, so the conversation ended.", "Press Talk to start another.");
const UNREAD = unsent("The console could not read Muxxy's answer.", "Reload the page, then press Talk again.");
// Why a command Muxxy named did not run: the console has none by that name or could not make it out, or the person
// ended the conversation first.
const CANNOT = unsent("Muxxy cannot do that from a conversation.", "Do it on the page.");
const TOO_LATE = unsent("The conversation ended before this was done.", "Do it on the page.");
// Shown when the person ended the conversation and the planner's last frame, with the cost, never came.
const YOU_ENDED: Ended = { reason: "you", says: "You ended the conversation.", usd: "" };

// Why a part failed, in the words it gave: the sound's own (NotSent), or the answer to the ask for a ticket.
function broke(err: unknown): Failure {
  if (err instanceof NotSent) return unsent(err.said, err.next);
  return unsent(errorText(err), AGAIN, errorMore(err));
}

export function converse(parts: Parts): Conversation {
  let shown = OFF;
  const watching = new Set<() => void>();
  const show = (change: Partial<Shown>) => {
    shown = { ...shown, ...change };
    for (const tell of watching) tell();
  };

  // Which conversation this is, by count. A part of an earlier one that answers late is not heard.
  let which = 0;
  let socket: Socket | null = null;
  let sound: Sound | null = null;
  // Samples a second, each way, from the planner's `started` frame: null until the conversation has started.
  let rates: { up: number; down: number } | null = null;
  // Whether the socket is open and has sent its ticket, the open page, and the `page` frame last sent on this
  // socket.
  let ready = false;
  let page: Page | null = null;
  let told = "";
  // What the console can do now, and the commands Muxxy was told of on this socket: the ones it may name.
  let can: Can = { commands: [], run: () => Promise.resolve(CANNOT), pages: [], open: () => Promise.resolve(false) };
  let offered: readonly Command[] = [];
  // Ends once every command Muxxy has named so far has run: they run one at a time, in the order they came.
  let runs: Promise<void> = Promise.resolve();
  let wait: ReturnType<typeof setTimeout> | undefined;

  const on = () => shown.state === "listening" || shown.state === "speaking";

  // Lets go of the socket, the sound and the timers. No part of this conversation is heard after it.
  function release(): void {
    which++;
    clearTimeout(wait);
    sound?.close();
    sound = null;
    socket?.close();
    socket = null;
    rates = null;
    ready = false;
    told = "";
  }

  // The conversation is over: why, in one of ended, failed and barred.
  function over(why: Partial<Pick<Shown, "ended" | "failed" | "barred">>): void {
    release();
    show({ state: "ended", you: false, asked: null, say: [], ...why });
  }

  // Tells Muxxy what the console can run for the person. The planner waits for it before it opens the model's side,
  // so it goes before anything but the ticket.
  function tellCommands(): void {
    offered = can.commands;
    socket?.send(JSON.stringify({ type: "commands", commands: offered.map(commandFrame) }));
    socket?.send(JSON.stringify({ type: "pages", pages: can.pages }));
  }

  // Opens the page at an address Muxxy named and tells it whether it opened. Every `open` frame is answered, since
  // the planner waits on it.
  async function openPage(mine: number, frame: Record<string, unknown>): Promise<void> {
    let ok = false;
    if (mine === which && on() && typeof frame.address === "string") {
      try {
        ok = await can.open(frame.address);
      } catch (err) {
        console.error("Talk with Muxxy: a page could not be opened", err);
      }
    }
    if (mine === which) socket?.send(JSON.stringify({ type: "opened", id: frame.id, ok }));
  }

  // Tells Muxxy the open page: at the start, and whenever the page changes.
  function tellPage(): void {
    if (!socket || !ready || !page || !(shown.state === "opening" || on())) return;
    const frame = JSON.stringify({ type: "page", title: page.title, goal: page.goal ?? "", task: page.task ?? "" });
    if (frame === told) return;
    told = frame;
    socket.send(frame);
  }

  // Words of one side. A line that may still change is replaced by its next version, wherever it stands: Muxxy's
  // words arrive before its voice, and are final only once the voice has played.
  function said(role: Line["role"], text: string, final: boolean): void {
    const words = [...shown.words];
    const open = words.map((line) => line.role === role && !line.final).lastIndexOf(true);
    // Words cut to nothing, as when the person talks over Muxxy's first word, leave no line.
    if (!text.trim()) {
      if (open < 0) return;
      words.splice(open, 1);
    } else if (open >= 0) words[open] = { role, text, final };
    else words.push({ role, text, final });
    show({ words });
  }

  // What Muxxy understood of one thing the person said. The line of a command the console ran says the same, and
  // what came of it.
  function understood(call: unknown, says: unknown): void {
    if (typeof says !== "string" || !says.trim()) return;
    if (shown.words.some((line) => line.role === "did" && line.call === call)) return;
    show({ words: [...shown.words, { role: "understood", says }] });
  }

  // What the person can say next. While a question shows, its own buttons say yes and no.
  function suggest(say: unknown[]): void {
    const asking = shown.asked !== null;
    show({ say: say.filter((words): words is string => typeof words === "string" && words.trim() !== "" && !(asking && (words === YES || words === NO))).slice(0, 4) });
  }

  // A question about a change. One about a command the console has shows that command's own words; one from the
  // planner's `do` tool shows its own.
  function ask(frame: Record<string, unknown>): void {
    const command = offered.find((one) => one.id === frame.command);
    const given = frame.given && typeof frame.given === "object" && !Array.isArray(frame.given) ? (frame.given as Record<string, unknown>) : {};
    show({ asked: { id: String(frame.id), says: String(frame.says ?? ""), command, given, about: String(frame.about ?? "") } });
  }

  // Runs a command Muxxy named and tells it what happened. The person has already said yes to it, so nothing is
  // asked. Every `run` frame is answered, since the planner waits on it.
  async function run(mine: number, frame: Record<string, unknown>): Promise<void> {
    const answer = (why: Failure | null) => {
      if (mine === which) socket?.send(JSON.stringify({ type: "ran", id: frame.id, ok: !why, says: why ? failureText(why) : "" }));
    };
    // The conversation ended while this waited for the command before it.
    if (mine !== which || !on()) return answer(TOO_LATE);
    const command = offered.find((one) => one.id === frame.command);
    if (!command) return answer(CANNOT);
    const given = givenIn(frame.given);
    const did: Did = { role: "did", call: String(frame.id), command, given, doing: true, failure: null };
    show({ words: [...shown.words, did] });
    let failure = missing(command, given);
    try {
      failure ??= await can.run(command, given);
    } catch (err) {
      console.error(`Talk with Muxxy: the command ${command.id} could not run`, err);
      failure = CANNOT;
    }
    // Its line says what happened after the conversation has ended too, until the panel closes.
    if (shown.words.includes(did)) show({ words: shown.words.map((line) => (line === did ? { ...did, doing: false, failure } : line)) });
    answer(failure);
  }

  function started(mine: number, frame: { input_rate?: unknown; output_rate?: unknown }): void {
    const up = Number(frame.input_rate);
    const down = Number(frame.output_rate);
    if (!(up > 0 && down > 0) || !sound) return over({ failed: UNREAD });
    rates = { up, down };
    show({ state: "listening" });
    // Sound goes up from here until the conversation ends, silence included: the gateway keeps time by it.
    sound.listen(up, (pcm) => mine === which && on() && socket?.send(pcm)).catch((err) => mine === which && over({ failed: broke(err) }));
    tellPage();
  }

  // Muxxy changed a goal or a task. The frame has no kinds, and a read skips a change that shares none of its
  // kinds, so it names them all. A frame that names neither changes nothing.
  function changedBy(frame: Record<string, unknown>): void {
    const goal = typeof frame.goal === "string" ? frame.goal : "";
    const task = typeof frame.task === "string" ? frame.task : "";
    if (goal || task) parts.changed({ kinds: KINDS, goal: goal || null, task: task || null });
  }

  function hear(mine: number, data: unknown): void {
    if (typeof data !== "string") {
      // Muxxy's voice. After the person ended the conversation, nothing more plays.
      if (data instanceof ArrayBuffer && rates && on()) sound?.play(data, rates.down);
      return;
    }
    let frame: Record<string, unknown>;
    try {
      frame = JSON.parse(data);
    } catch {
      return;
    }
    if (!frame || typeof frame !== "object") return;
    if (frame.type === "ended") return over({ ended: { reason: String(frame.reason ?? ""), says: String(frame.says ?? ""), usd: String(frame.usd ?? "") } });
    if (frame.type === "started") return shown.state === "opening" ? started(mine, frame) : undefined;
    if (frame.type === "changed") return changedBy(frame);
    if (frame.type === "run") return void (runs = runs.then(() => run(mine, frame)));
    if (frame.type === "open") return void openPage(mine, frame);
    if (!on()) return;
    if (frame.type === "transcript" && (frame.role === "user" || frame.role === "assistant") && typeof frame.text === "string") said(frame.role, frame.text, frame.final === true);
    else if (frame.type === "user_speech_started") show({ you: true });
    else if (frame.type === "user_speech_ended") show({ you: false });
    // The person talked over Muxxy: its voice stops now, with what waited to play.
    else if (frame.type === "interrupted") sound?.stop();
    else if (frame.type === "suggest" && Array.isArray(frame.say)) suggest(frame.say);
    else if (frame.type === "understood") understood(frame.call, frame.says);
    else if (frame.type === "ask") ask(frame);
    else if (frame.type === "answered" && shown.asked?.id === String(frame.id)) show({ asked: null });
  }

  // Opens the socket: a ticket, then the socket, whose first frame is the ticket. A socket that closes before
  // Muxxy answered is opened again, with a new ticket, a few times before the person hears of it. A browser
  // does not say why a socket did not open, so a refusal is tried again like a lost connection.
  function open(mine: number, attempt: number): void {
    const again = (err?: unknown) => {
      if (mine !== which) return;
      if (err !== undefined && refused(err)) return over({ failed: broke(err) });
      if (attempt >= retries.attempts) return over({ failed: err === undefined ? NOT_OPENED : broke(err) });
      const ms = waitBefore(attempt);
      console.warn(`Talk with Muxxy: try ${attempt} of ${retries.attempts} to open the conversation failed, trying again in ${Math.round(ms)}ms`);
      wait = setTimeout(() => mine === which && open(mine, attempt + 1), ms);
    };
    parts.ticket().then(({ base, ticket }) => {
      if (mine !== which) return;
      const hears: Hears = {
        open: () => {
          if (mine !== which || socket !== opened) return;
          opened.send(JSON.stringify({ type: "ticket", ticket }));
          ready = true;
          tellCommands();
          tellPage();
        },
        frame: (data) => mine === which && socket === opened && hear(mine, data),
        closed: () => {
          if (mine !== which || socket !== opened) return;
          socket = null;
          ready = false;
          told = "";
          // The person ended it, and the socket closed before the planner's last frame.
          if (shown.state === "ended") return over({ ended: YOU_ENDED });
          if (rates) return over({ failed: LOST });
          again();
        },
      };
      let opened: Socket;
      try {
        opened = parts.socket(talkAddress(base), hears);
      } catch {
        // The browser would not make a socket to this address at all, and would refuse the next try the same way.
        return over({ failed: NOT_OPENED });
      }
      socket = opened;
    }, again);
  }

  async function start(): Promise<void> {
    if (shown.state === "opening" || on()) return;
    release();
    const barred = parts.barred();
    if (barred) return show({ ...OFF, state: "ended", barred });
    const mine = which;
    show({ ...OFF, state: "opening" });
    // Whose turn it is: Muxxy's while its voice plays, the person's the rest of the time.
    const own = parts.sound((now) => mine === which && on() && show({ state: now ? "speaking" : "listening" }));
    sound = own;
    try {
      // Asked first, and at the press, so the browser's question about the microphone comes at once.
      await own.open();
    } catch (err) {
      if (mine === which) over({ failed: broke(err) });
      return;
    }
    // Ended while the browser asked: the microphone goes back.
    if (mine !== which) return own.close();
    open(mine, 1);
  }

  function end(): void {
    // Nothing has started, so there is nothing to say of it.
    if (shown.state === "opening") return dismiss();
    if (!on()) return;
    // The microphone goes back at the press. The socket stays for the planner's last frame: why it ended and
    // what it cost.
    const mine = which;
    const heard = sound;
    sound = null;
    socket?.send(JSON.stringify({ type: "end" }));
    show({ state: "ended", you: false, asked: null, say: [] });
    heard?.close();
    wait = setTimeout(() => mine === which && over({ ended: YOU_ENDED }), LAST_FRAME_MS);
  }

  function dismiss(): void {
    // The planner is told, so it ends the gateway's side and records what the conversation cost.
    if (socket && on()) socket.send(JSON.stringify({ type: "end" }));
    release();
    if (shown !== OFF) {
      shown = OFF;
      for (const tell of watching) tell();
    }
  }

  return {
    watch: (tell) => {
      watching.add(tell);
      return () => void watching.delete(tell);
    },
    shown: () => shown,
    press: () => (shown.state === "opening" || on() ? end() : void start()),
    start,
    say: (text) => {
      if (socket && rates && on() && text.trim()) socket.send(JSON.stringify({ type: "text", text }));
    },
    page: (now) => {
      page = now;
      tellPage();
    },
    can: (now) => void (can = now),
    end,
    dismiss,
  };
}
