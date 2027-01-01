import { NotSent, unsent, type Failure } from "../../action";
import type { Ticket } from "../../api";
import { KINDS, refused, retries, waitBefore, type Change } from "../../client";
import { viewerZone } from "../../display";
import { errorMore, errorText } from "../../errorText";
import { holds, stateOf, type Filled, type SpokenForm } from "./form";
import type { PageEntry } from "./pages";

// A spoken conversation with Muxxy, as the console holds it: one socket to the planner (WS /v1/me/talk), the
// microphone's sound going up and Muxxy's voice coming down. Nothing here draws: TalkButton shows what `shown`
// returns. The socket and the sound are parts handed in, so a test holds a conversation with neither. So is what
// the console can do for the person (Can).
//
// What goes over the socket is the planner's contract (src/meta_harness/planner/talk.py). The console sends the
// ticket first and the pages it can open with the viewer's time zone second, then sound as bytes the whole time, `text`
// for a suggestion or an answer pressed, `page` when the open page or its tab changes, `form` when the form on it changes and null once it has none,
// `opened` for each page it was told to open, `filled` for each form it was told to fill in and `end`. It sends no
// `commands` frame: Muxxy reaches routes and pages without one. The planner sends `started`, the words of both sides,
// whose turn it is, what to say next, Muxxy's voice as bytes, `understood` for what it took each thing said to mean,
// `ask` and `answered` around a question, `open` for a page to open, `fill` for what to fill in on the form and the
// button to press, `ending` when Muxxy stops listening, and last `ended`. Each side ignores a frame it does not know.

// off: no conversation, and nothing to show. opening: the press was made and the conversation has not started yet.
// listening, speaking: the conversation is on, and Muxxy's voice is silent or playing. ended: it is over, or the
// press started none, and the panel says why.
export type State = "off" | "opening" | "listening" | "speaking" | "ended";

// One thing said. final: false while the words may still change.
export interface Line {
  role: "user" | "assistant";
  text: string;
  final: boolean;
}

// What Muxxy took something the person said to mean, in the planner's one sentence, in its place among what was
// said.
export interface Understood {
  role: "understood";
  says: string;
}

// A question of Muxxy's: whether to go on with what it was given. says: the question's words. about: the title of
// the goal or the task it is for, "" when it is for neither. given: every input as the planner sent it.
export interface Asked {
  id: string;
  says: string;
  given: Record<string, unknown>;
  about: string;
}

// What a press on a question's buttons says for the person.
export const YES = "Yes";
export const NO = "No";

// What the console can do for the person. pages: the pages Muxxy
// may open, told as a conversation opens (pages.ts). open: goes to the page at an address the planner names, and resolves
// whether it opened.
export interface Can {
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

// What the open page is, for Muxxy to know what "this page" and "this task" mean. address: its path, with `?tab=` for
// the open tab (pages.ts addressOf), which the planner reads the page from. title, goal, task: what a page the planner
// has no entry for is known by.
export interface Page {
  address: string;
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
  words: readonly (Line | Understood)[];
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
  // The form on the open page as it is drawn now, and null once the page has none (useSpokenForm.ts).
  form: (now: SpokenForm | null) => void;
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
// How long a form is left alone after a change before Muxxy is told of it: typing is told once it stops.
export const FORM_QUIET_MS = 250;
// How long a page that has a form is waited on to draw it, after the page opened. The planner waits 30 seconds for the
// page (talk_actions.OPENED_WITHIN).
export const FORM_DRAWN_MS = 5000;

const OFF: Shown = { state: "off", you: false, words: [], asked: null, say: [], ended: null, failed: null, barred: null };
const AGAIN = "Press Talk to try again.";

const NOT_OPENED = unsent("Muxxy could not open the conversation.", "Check your connection, then press Talk again. If it keeps failing, reload the page.");
const LOST = unsent("The connection to Muxxy was lost, so the conversation ended.", "Press Talk to start another.");
const UNREAD = unsent("The console could not read Muxxy's answer.", "Reload the page, then press Talk again.");
// Shown when the person ended the conversation and the planner's last frame, with the cost, never came.
const YOU_ENDED: Ended = { reason: "you", says: "You ended the conversation.", usd: "" };
// What the planner is told of each thing it asked of a form that broke while it was filled in.
const NOT_FILLED = "The page could not do this. Ask the person to do it on the screen.";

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
  // What the console can do now.
  let can: Can = { pages: [], open: () => Promise.resolve(false) };
  let wait: ReturnType<typeof setTimeout> | undefined;
  // The open page's form, and its version: one more each time what the person gave it changes. A `fill` names the
  // version Muxxy last heard, so a change of the person's is never written over.
  let form: SpokenForm | null = null;
  let version = 0;
  let held = "";
  // What the planner was last told of the form on this socket, how many fills run now, the wait before a change is
  // told, and who waits for a page's form.
  let toldForm = "null";
  let filling = 0;
  let fills: Promise<void> = Promise.resolve();
  let quiet: ReturnType<typeof setTimeout> | undefined;
  const drawing = new Set<() => void>();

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
    toldForm = "null";
    clearTimeout(quiet);
  }

  // The conversation is over: why, in one of ended, failed and barred.
  function over(why: Partial<Pick<Shown, "ended" | "failed" | "barred">>): void {
    release();
    show({ state: "ended", you: false, asked: null, say: [], ...why });
  }

  // Tells Muxxy the pages the console can open for the person, and the time zone the console writes times in, so Muxxy
  // says a time as the page shows it. It goes before anything but the ticket.
  function tellPages(): void {
    socket?.send(JSON.stringify({ type: "pages", pages: can.pages, zone: viewerZone() }));
  }

  // The form as a frame holds it, with its version, or null when the open page has none.
  const formNow = () => form && { ...stateOf(form.form), version };

  // Tells Muxxy the form, when it differs from what it was last told. While a fill runs, its `filled` frame tells it.
  function tellForm(): void {
    clearTimeout(quiet);
    if (!socket || !ready || filling || !(shown.state === "opening" || on())) return;
    const now = JSON.stringify(formNow());
    if (now === toldForm) return;
    toldForm = now;
    socket.send(JSON.stringify({ type: "form", form: formNow() }));
  }

  // The page's form as it is drawn now. A form that comes or goes is told at once, and a change once it is over.
  function takeForm(now: SpokenForm | null): void {
    const same = form !== null && now !== null;
    form = now;
    const holding = now ? holds(now.form) : "";
    if (now && (!same || holding !== held)) version++;
    held = holding;
    for (const look of drawing) look();
    clearTimeout(quiet);
    if (same) quiet = setTimeout(tellForm, FORM_QUIET_MS);
    else tellForm();
  }

  // Resolves once the page at an address has drawn its form and settled, or after a while without it. Null for a page
  // that has no form, which is not waited on.
  function drawn(address: string): Promise<void> | null {
    const path = address.split("?")[0];
    if (!can.pages.some((page) => page.form && page.address === path)) return null;
    return new Promise((resolve) => {
      const done = () => {
        clearTimeout(late);
        drawing.delete(look);
        resolve();
      };
      const look = () => {
        if (form?.form.page !== path) return;
        drawing.delete(look);
        // A fill of nothing ends once the page shows every change made so far.
        void form.fill({}, "", false).finally(done);
      };
      const late = setTimeout(done, FORM_DRAWN_MS);
      drawing.add(look);
      look();
    });
  }

  // Opens the page at an address Muxxy named and tells it whether it opened, after the form the page has. Every `open`
  // frame is answered, since the planner waits on it.
  async function openPage(mine: number, frame: Record<string, unknown>): Promise<void> {
    let ok = false;
    if (mine === which && on() && typeof frame.address === "string") {
      try {
        ok = await can.open(frame.address);
        const form = ok ? drawn(frame.address) : null;
        if (form) await form;
      } catch (err) {
        console.error("Talk with Muxxy: a page could not be opened", err);
      }
    }
    if (mine !== which) return;
    tellForm();
    socket?.send(JSON.stringify({ type: "opened", id: frame.id, ok }));
  }

  // Fills in the open page's form and tells Muxxy what came of it, with the form as it is after. One made against an
  // older version than the form's does nothing: the person's own change stands, and Muxxy goes on from it. Every
  // `fill` frame is answered, since the planner waits on it.
  async function fillForm(mine: number, frame: Record<string, unknown>): Promise<void> {
    if (mine !== which) return;
    const values = frame.set && typeof frame.set === "object" && !Array.isArray(frame.set) ? (frame.set as Record<string, unknown>) : {};
    const changed = !on() || !form || frame.version !== version;
    let came: Filled = { notSet: [], pressed: false, why: "" };
    if (!changed && form) {
      filling++;
      try {
        came = await form.fill(values, typeof frame.press === "string" ? frame.press : "", frame.yes === true);
      } catch (err) {
        console.error("Talk with Muxxy: a form could not be filled in", err);
        came = { notSet: Object.keys(values).map((name) => ({ name, why: NOT_FILLED })), pressed: false, why: NOT_FILLED };
      } finally {
        filling--;
      }
    }
    if (mine !== which) return;
    clearTimeout(quiet);
    toldForm = JSON.stringify(formNow());
    socket?.send(JSON.stringify({ type: "filled", id: frame.id, changed, not_set: came.notSet, pressed: came.pressed, why: came.why, form: formNow() }));
  }

  // Tells Muxxy the open page: at the start, and whenever the page, its tab or its title changes.
  function tellPage(): void {
    if (!socket || !ready || !page || !(shown.state === "opening" || on())) return;
    const frame = JSON.stringify({ type: "page", address: page.address, title: page.title, goal: page.goal ?? "", task: page.task ?? "" });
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

  // What Muxxy understood of one thing the person said.
  function understood(says: unknown): void {
    if (typeof says !== "string" || !says.trim()) return;
    show({ words: [...shown.words, { role: "understood", says }] });
  }

  // What the person can say next. While a question shows, its own buttons say yes and no.
  function suggest(say: unknown[]): void {
    const asking = shown.asked !== null;
    show({ say: say.filter((words): words is string => typeof words === "string" && words.trim() !== "" && !(asking && (words === YES || words === NO))).slice(0, 4) });
  }

  // A question about a change, in the planner's own words.
  function ask(frame: Record<string, unknown>): void {
    const given = frame.given && typeof frame.given === "object" && !Array.isArray(frame.given) ? (frame.given as Record<string, unknown>) : {};
    show({ asked: { id: String(frame.id), says: String(frame.says ?? ""), given, about: String(frame.about ?? "") } });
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
    if (frame.type === "open") return void openPage(mine, frame);
    // One at a time: each is made against what the one before it left.
    if (frame.type === "fill") return void (fills = fills.then(() => fillForm(mine, frame)));
    if (!on()) return;
    // Muxxy stops listening: the microphone goes back now, as at a press, and the last frame says why.
    if (frame.type === "ending") return end();
    if (frame.type === "transcript" && (frame.role === "user" || frame.role === "assistant") && typeof frame.text === "string") said(frame.role, frame.text, frame.final === true);
    else if (frame.type === "user_speech_started") show({ you: true });
    else if (frame.type === "user_speech_ended") show({ you: false });
    // The person talked over Muxxy: its voice stops now, with what waited to play.
    else if (frame.type === "interrupted") sound?.stop();
    else if (frame.type === "suggest" && Array.isArray(frame.say)) suggest(frame.say);
    else if (frame.type === "understood") understood(frame.says);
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
          tellPages();
          tellPage();
          tellForm();
        },
        frame: (data) => mine === which && socket === opened && hear(mine, data),
        closed: () => {
          if (mine !== which || socket !== opened) return;
          socket = null;
          ready = false;
          told = "";
          toldForm = "null";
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
    form: takeForm,
    end,
    dismiss,
  };
}
