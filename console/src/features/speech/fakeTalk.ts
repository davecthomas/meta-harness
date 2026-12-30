import { expect, vi } from "vitest";
import type { Ticket } from "../../api";
import type { Change } from "../../client";
import { converse, type Barred, type Conversation, type Hears } from "./conversation";

// A conversation on a fake socket and fake sound, for the tests of the conversation and of its button. Nothing
// opens by itself: a test says when the socket opened, what the planner sent and when it closed.

export interface FakeSocket {
  address: string;
  // The ticket asked for just before this socket was made.
  ticket: string | null;
  hears: Hears;
  sent: (string | ArrayBuffer)[];
  closed: boolean;
}

export interface FakeSound {
  // Says that Muxxy's voice started or ended, as the browser's sound does.
  playing: (now: boolean) => void;
  listening: { rate: number; frame: (pcm: ArrayBuffer) => void } | null;
  played: { pcm: ArrayBuffer; rate: number }[];
  stopped: number;
  closed: boolean;
}

// Sound of this many samples: 16-bit, so two bytes each.
export const PCM = (samples: number): ArrayBuffer => new ArrayBuffer(samples * 2);

export const STARTED = JSON.stringify({ type: "started", input_rate: 16000, output_rate: 24000, max_seconds: 480 });

export interface FakeTalk {
  conversation: Conversation;
  sockets: FakeSocket[];
  sounds: FakeSound[];
  // How many tickets were asked for.
  asked: () => number;
  // Waits for the next socket and says it opened.
  open: () => Promise<FakeSocket>;
  // The same, and the planner's `started` frame.
  started: () => Promise<FakeSocket>;
}

// barred: what keeps the person from talking. ticket: the answer to each ask for one, in place of a new ticket
// on the edge's address. microphone: the answer to the ask for the microphone, in place of one given. socket: run
// as each socket is made, as a browser that refuses to make one throws. changed: told of each goal or task a
// `changed` frame names.
export function fakeTalk(given: { barred?: Barred | (() => Barred | null); ticket?: () => Promise<Ticket>; microphone?: () => Promise<void>; socket?: () => void; changed?: (what: Change) => void } = {}): FakeTalk {
  const sockets: FakeSocket[] = [];
  const sounds: FakeSound[] = [];
  let asked = 0;
  let last: string | null = null;
  let opened = 0;
  const conversation = converse({
    changed: (what) => given.changed?.(what),
    barred: () => (typeof given.barred === "function" ? given.barred() : given.barred ?? null),
    ticket: async () => {
      asked++;
      const ticket = given.ticket ? await given.ticket() : { base: "https://edge.test", ticket: `ticket-${asked}` };
      last = ticket.ticket;
      return ticket;
    },
    socket: (address, hears) => {
      given.socket?.();
      const socket: FakeSocket = { address, ticket: last, hears, sent: [], closed: false };
      sockets.push(socket);
      return { send: (data) => void socket.sent.push(data), close: () => void (socket.closed = true) };
    },
    sound: (playing) => {
      const sound: FakeSound = { playing, listening: null, played: [], stopped: 0, closed: false };
      sounds.push(sound);
      return {
        open: () => given.microphone?.() ?? Promise.resolve(),
        listen: (rate, frame) => {
          sound.listening = { rate, frame };
          return Promise.resolve();
        },
        play: (pcm, rate) => {
          sound.played.push({ pcm, rate });
          playing(true);
        },
        stop: () => {
          sound.stopped++;
          playing(false);
        },
        close: () => void (sound.closed = true),
      };
    },
  });
  const open = async () => {
    await vi.waitFor(() => expect(sockets.length).toBeGreaterThan(opened));
    opened = sockets.length;
    const socket = sockets[opened - 1];
    socket.hears.open();
    return socket;
  };
  const started = async () => {
    const socket = await open();
    socket.hears.frame(STARTED);
    return socket;
  };
  return { conversation, sockets, sounds, asked: () => asked, open, started };
}
