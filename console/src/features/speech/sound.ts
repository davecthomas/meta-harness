/// <reference types="vite/client" />
import { NotSent } from "../../action";
import type { Sound } from "./conversation";
// The address of the file the browser runs apart from the page. The build ships it as a file of its own
// (vite.config.ts), since the page's content policy takes a script only from the console's own address.
import microphoneModule from "./microphone.worklet.js?url";

// The sound of a spoken conversation in a browser: the microphone going up in pieces, and Muxxy's voice played
// as its pieces arrive. Sound is 16-bit mono PCM, little-endian, both ways. One player and one microphone share
// the browser's one sound clock, so the browser can take Muxxy's voice out of what the microphone hears.

// How long one piece of the microphone's sound lasts: 512 samples at 16,000 a second, the size the gateway asks.
export const PIECE_SECONDS = 0.032;
// How far ahead the first piece of a reply starts, so the next has arrived before it ends.
export const LEAD_SECONDS = 0.05;

// Why the browser gave no microphone, with what to do next.
function refusal(err: unknown): NotSent {
  const name = err instanceof Error ? err.name : "";
  if (name === "NotFoundError" || name === "OverconstrainedError") return new NotSent("The browser found no microphone.", "Plug one in or turn one on, then press Talk again.");
  if (name === "NotReadableError") return new NotSent("Another program is using the microphone.", "Close what is using it, then press Talk again.");
  return new NotSent("The browser did not allow the microphone.", "Allow it for this site in the address bar, then press Talk again.");
}

// playing: told when Muxxy's voice starts, and when the last of it has played or was stopped.
export function browserSound(playing: (now: boolean) => void): Sound {
  let context: AudioContext | null = null;
  let stream: MediaStream | null = null;
  let microphone: AudioWorkletNode | null = null;
  let closed = false;
  // The pieces of Muxxy's voice still to play or playing, and when the last of them ends on the sound clock.
  const queued = new Set<AudioBufferSourceNode>();
  let ends = 0;

  function stop(): void {
    const was = queued.size;
    for (const piece of queued) {
      piece.onended = null;
      piece.stop();
      piece.disconnect();
    }
    queued.clear();
    ends = 0;
    if (was) playing(false);
  }

  function close(): void {
    closed = true;
    stop();
    microphone?.port.close();
    microphone?.disconnect();
    microphone = null;
    for (const track of stream?.getTracks() ?? []) track.stop();
    stream = null;
    // Closing twice, or while the browser is still closing, is refused, and nothing is left to do about it.
    if (context && context.state !== "closed") void context.close().catch(() => undefined);
    context = null;
  }

  return {
    async open() {
      if (!navigator.mediaDevices?.getUserMedia || typeof AudioContext === "undefined" || typeof AudioWorkletNode === "undefined") {
        throw new NotSent("This browser cannot hold a spoken conversation.", "Use a current Chrome, Safari, Edge or Firefox.");
      }
      // Made and started at the press, which is when a browser lets a page start sound.
      context = new AudioContext();
      void context.resume().catch(() => undefined);
      let given: MediaStream;
      try {
        // The browser takes the speakers' sound out of the microphone's, so Muxxy does not hear itself.
        given = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      } catch (err) {
        close();
        throw refusal(err);
      }
      // Closed while the browser asked: the microphone goes straight back.
      if (closed) return given.getTracks().forEach((track) => track.stop());
      stream = given;
    },

    async listen(rate, frame) {
      if (!context || !stream) return;
      await context.audioWorklet.addModule(microphoneModule);
      if (closed || !context || !stream) return;
      microphone = new AudioWorkletNode(context, "microphone", {
        numberOfInputs: 1,
        numberOfOutputs: 1,
        channelCount: 1,
        channelCountMode: "explicit",
        processorOptions: { rate, size: Math.round(rate * PIECE_SECONDS) },
      });
      microphone.port.onmessage = (event: MessageEvent<ArrayBuffer>) => frame(event.data);
      context.createMediaStreamSource(stream).connect(microphone);
      // Its output is silence. It is joined to the speakers because a browser may run only what reaches them.
      microphone.connect(context.destination);
    },

    play(pcm, rate) {
      const count = pcm.byteLength >> 1;
      if (!context || closed || !count) return;
      const piece = context.createBuffer(1, count, rate);
      const levels = piece.getChannelData(0);
      const samples = new DataView(pcm);
      for (let i = 0; i < count; i++) levels[i] = samples.getInt16(i * 2, true) / 32768;
      const source = context.createBufferSource();
      source.buffer = piece;
      source.connect(context.destination);
      // Each piece starts where the one before it ends, so the voice has no gap. The first of a reply, and one
      // that arrived after the last had played, starts a moment ahead.
      const at = ends > context.currentTime ? ends : context.currentTime + LEAD_SECONDS;
      source.start(at);
      ends = at + piece.duration;
      source.onended = () => {
        queued.delete(source);
        if (!queued.size) playing(false);
      };
      if (!queued.size) playing(true);
      queued.add(source);
    },

    stop,
    close,
  };
}
