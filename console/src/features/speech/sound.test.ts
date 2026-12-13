/// <reference types="vite/client" />
import { afterEach, expect, test, vi } from "vitest";
import { NotSent } from "../../action";
import build from "../../../vite.config.ts?raw";
import { browserSound, LEAD_SECONDS } from "./sound";

// The browser's sound, with a fake sound clock and a fake microphone: what plays when, and what goes up.

afterEach(() => vi.unstubAllGlobals());

interface Source {
  buffer: { duration: number; levels: Float32Array; rate: number } | null;
  start: ReturnType<typeof vi.fn>;
  stop: ReturnType<typeof vi.fn>;
  connect: ReturnType<typeof vi.fn>;
  disconnect: ReturnType<typeof vi.fn>;
  onended: (() => void) | null;
}

// What the fake browser made, for a test to look at and to move.
let made: {
  context: { currentTime: number; state: string; close: ReturnType<typeof vi.fn>; modules: string[]; joined: unknown[] } | null;
  sources: Source[];
  nodes: { name: string; options: { processorOptions: { rate: number; size: number } }; port: { onmessage: ((event: { data: ArrayBuffer }) => void) | null; close: ReturnType<typeof vi.fn> }; connect: ReturnType<typeof vi.fn>; disconnect: ReturnType<typeof vi.fn> }[];
  tracks: { stop: ReturnType<typeof vi.fn> }[];
};

// microphone: what the browser answers when asked for one, in place of giving one.
function browser(microphone?: () => Promise<never>): void {
  made = { context: null, sources: [], nodes: [], tracks: [] };
  class Context {
    currentTime = 0;
    state = "running";
    destination = {};
    modules: string[] = [];
    joined: unknown[] = [];
    close = vi.fn(() => Promise.resolve());
    audioWorklet = { addModule: (address: string) => (this.modules.push(address), Promise.resolve()) };
    constructor() {
      made.context = this;
    }
    resume() {
      return Promise.resolve();
    }
    createBuffer(_channels: number, length: number, rate: number) {
      const levels = new Float32Array(length);
      return { duration: length / rate, levels, rate, getChannelData: () => levels };
    }
    createBufferSource() {
      const source: Source = { buffer: null, start: vi.fn(), stop: vi.fn(), connect: vi.fn(), disconnect: vi.fn(), onended: null };
      made.sources.push(source);
      return source;
    }
    createMediaStreamSource(stream: unknown) {
      return { connect: (to: unknown) => void this.joined.push([stream, to]) };
    }
  }
  class Node {
    port = { onmessage: null, close: vi.fn() };
    connect = vi.fn();
    disconnect = vi.fn();
    constructor(_context: unknown, public name: string, public options: { processorOptions: { rate: number; size: number } }) {
      made.nodes.push(this);
    }
  }
  vi.stubGlobal("AudioContext", Context);
  vi.stubGlobal("AudioWorkletNode", Node);
  const give = () => {
    const track = { stop: vi.fn() };
    made.tracks.push(track);
    return Promise.resolve({ getTracks: () => [track] });
  };
  vi.stubGlobal("navigator", { ...navigator, mediaDevices: { getUserMedia: microphone ?? give } });
}

// Sound of these levels, each from -1 to 1, as the planner sends it.
function pcm(levels: number[]): ArrayBuffer {
  const view = new DataView(new ArrayBuffer(levels.length * 2));
  levels.forEach((level, at) => view.setInt16(at * 2, Math.round(level * 32767), true));
  return view.buffer;
}

const tenth = (rate: number) => pcm(new Array(rate / 10).fill(0.5));

test("pieces of Muxxy's voice play one after another with no gap, and its turn is told once", async () => {
  browser();
  const playing = vi.fn();
  const sound = browserSound(playing);
  await sound.open();
  sound.play(tenth(24000), 24000);
  sound.play(tenth(24000), 24000);
  sound.play(tenth(24000), 24000);
  const starts = made.sources.map((source) => source.start.mock.calls[0][0]);
  expect(starts[0]).toBeCloseTo(LEAD_SECONDS);
  expect(starts[1]).toBeCloseTo(LEAD_SECONDS + 0.1);
  expect(starts[2]).toBeCloseTo(LEAD_SECONDS + 0.2);
  expect(made.sources[0].buffer).toMatchObject({ rate: 24000, duration: 0.1 });
  expect(made.sources[0].buffer?.levels[0]).toBeCloseTo(0.5, 3);
  expect(playing.mock.calls).toEqual([[true]]);
  // The voice has ended once the last piece has played, and not before.
  made.sources[0].onended?.();
  made.sources[1].onended?.();
  expect(playing).toHaveBeenCalledTimes(1);
  made.sources[2].onended?.();
  expect(playing.mock.calls).toEqual([[true], [false]]);
});

test("a piece that arrives after the last has played starts a moment ahead of now", async () => {
  browser();
  const sound = browserSound(() => undefined);
  await sound.open();
  sound.play(tenth(24000), 24000);
  made.sources[0].onended?.();
  made.context!.currentTime = 5;
  sound.play(tenth(24000), 24000);
  expect(made.sources[1].start.mock.calls[0][0]).toBeCloseTo(5 + LEAD_SECONDS);
});

test("stop ends every piece at once, drops what waited, and says the voice ended", async () => {
  browser();
  const playing = vi.fn();
  const sound = browserSound(playing);
  await sound.open();
  sound.play(tenth(24000), 24000);
  sound.play(tenth(24000), 24000);
  sound.stop();
  expect(made.sources.map((source) => source.stop.mock.calls.length)).toEqual([1, 1]);
  expect(playing.mock.calls).toEqual([[true], [false]]);
  // The next reply starts from now, not after what was dropped.
  made.context!.currentTime = 0.02;
  sound.play(tenth(24000), 24000);
  expect(made.sources[2].start.mock.calls[0][0]).toBeCloseTo(0.02 + LEAD_SECONDS);
  // Stopping with nothing playing says nothing.
  sound.stop();
  sound.stop();
  expect(playing.mock.calls).toEqual([[true], [false], [true], [false]]);
});

test("listening loads the microphone's file from the console's own address and hands on each piece it sends", async () => {
  browser();
  const sound = browserSound(() => undefined);
  await sound.open();
  const heard: ArrayBuffer[] = [];
  await sound.listen(16000, (piece) => void heard.push(piece));
  expect(made.context!.modules).toHaveLength(1);
  expect(made.context!.modules[0]).toMatch(/microphone\.worklet.*\.js$/);
  expect(made.context!.modules[0]).not.toMatch(/^(data|blob):/);
  // 32 ms at a time, at the rate the planner asked for.
  expect(made.nodes[0]).toMatchObject({ name: "microphone", options: { processorOptions: { rate: 16000, size: 512 } } });
  expect(made.context!.joined).toHaveLength(1);
  const piece = new ArrayBuffer(1024);
  made.nodes[0].port.onmessage?.({ data: piece });
  expect(heard).toEqual([piece]);
});

test("a browser that gives no microphone says why and what to do next", async () => {
  const named = (name: string) => () => Promise.reject(Object.assign(new Error(name), { name }));
  const cases: [string, string, string][] = [
    ["NotAllowedError", "The browser did not allow the microphone.", "Allow it for this site in the address bar, then press Talk again."],
    ["NotFoundError", "The browser found no microphone.", "Plug one in or turn one on, then press Talk again."],
    ["NotReadableError", "Another program is using the microphone.", "Close what is using it, then press Talk again."],
  ];
  for (const [name, said, next] of cases) {
    browser(named(name));
    const failed = await browserSound(() => undefined).open().catch((err: unknown) => err);
    expect(failed).toBeInstanceOf(NotSent);
    expect(failed).toMatchObject({ said, next });
    expect(made.context!.close).toHaveBeenCalled();
  }
  vi.stubGlobal("navigator", { ...navigator, mediaDevices: undefined });
  expect(await browserSound(() => undefined).open().catch((err: unknown) => err)).toMatchObject({ said: "This browser cannot hold a spoken conversation.", next: "Use a current Chrome, Safari, Edge or Firefox." });
});

test("closing gives the microphone back, at once or as soon as the browser hands it over", async () => {
  browser();
  const sound = browserSound(() => undefined);
  await sound.open();
  await sound.listen(16000, () => undefined);
  sound.close();
  expect(made.tracks[0].stop).toHaveBeenCalled();
  expect(made.nodes[0].disconnect).toHaveBeenCalled();
  expect(made.context!.close).toHaveBeenCalled();
  sound.play(tenth(24000), 24000);
  expect(made.sources).toHaveLength(0);

  browser();
  const early = browserSound(() => undefined);
  const asking = early.open();
  early.close();
  await asking;
  expect(made.tracks[0].stop).toHaveBeenCalled();
});

// The file the browser runs apart from the page, run here with the three names that place gives it.
interface Processor {
  port: { postMessage: ReturnType<typeof vi.fn> };
  process(inputs: Float32Array[][]): boolean;
}
let Microphone: new (options: { processorOptions: { rate: number; size: number } }) => Processor;
const worklet = import.meta.glob("./microphone.worklet.js");

async function microphone(browserRate: number, rate: number): Promise<{ processor: Processor; pieces: () => DataView[] }> {
  vi.stubGlobal("sampleRate", browserRate);
  if (!Microphone) {
    vi.stubGlobal("AudioWorkletProcessor", class { port = { postMessage: vi.fn() }; });
    vi.stubGlobal("registerProcessor", (_name: string, processor: typeof Microphone) => void (Microphone = processor));
    await worklet["./microphone.worklet.js"]();
  }
  const processor = new Microphone({ processorOptions: { rate, size: Math.round(rate * 0.032) } });
  return { processor, pieces: () => processor.port.postMessage.mock.calls.map(([piece]) => new DataView(piece as ArrayBuffer)) };
}

test("the microphone's sound goes up 512 samples at a time at 16,000 a second, 16-bit and little-endian", async () => {
  const { processor, pieces } = await microphone(48000, 16000);
  const block = new Float32Array(128).fill(0.5);
  // 1,536 of the browser's samples make 512 of the planner's.
  for (let turn = 0; turn < 12; turn++) expect(processor.process([[block]])).toBe(true);
  expect(pieces()).toHaveLength(1);
  expect(pieces()[0].byteLength).toBe(1024);
  expect(pieces()[0].getInt16(0, true)).toBe(16384);
  expect(pieces()[0].getInt16(1022, true)).toBe(16384);
});

test("a silent microphone, and one that gives nothing, still send pieces, all zeros", async () => {
  const { processor, pieces } = await microphone(48000, 16000);
  for (let turn = 0; turn < 12; turn++) processor.process([[new Float32Array(128)]]);
  for (let turn = 0; turn < 12; turn++) processor.process([[]]);
  expect(pieces()).toHaveLength(2);
  for (const piece of pieces()) expect(new Int16Array(piece.buffer).every((sample) => sample === 0)).toBe(true);
});

test("a browser whose rate does not divide evenly still sends 16,000 samples for each second, and loud sound is cut at full level", async () => {
  const { processor, pieces } = await microphone(44100, 16000);
  const loud = new Float32Array(128).fill(2);
  // One second of the browser's sound, to the nearest block: 345 blocks are 44,160 samples.
  for (let turn = 0; turn < 345; turn++) processor.process([[loud]]);
  expect(pieces()).toHaveLength(Math.floor((44160 / 44100) * 16000 / 512));
  expect(pieces()[0].getInt16(0, true)).toBe(32767);
});

// The page's content policy takes a script only from the console's own address. Left to itself, the build writes
// a file this small into the script that uses it, as a data: address the browser would refuse.
test("the build ships the microphone's file as a file", () => {
  expect(build, "vite.config.ts keeps a *.worklet.js file out of the script that uses it (build.assetsInlineLimit)").toContain('assetsInlineLimit: (file) => (file.endsWith(".worklet.js") ? false : undefined)');
});
