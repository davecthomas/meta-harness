import { startTransition, useEffect, useState, type RefObject } from "react";
import type { Block } from "./parts";

// The colors of code, worked out away from the page: a block shows at once as plain text, and gets its colors when they
// arrive. This file is the page's side. It asks for the blocks in view, each once, and keeps the answers.

export type Theme = "dark" | "light";
// How many characters are drawn one way, in which color ("" for the text's own), which of Shiki's style bits (1 italic,
// 2 bold, 4 underlined, 8 struck through) and on what background. The characters are the page's own: an answer holds
// only their number, so colors never change what a text says.
export type Token = [length: number, color: string, style: number, background: string];
export interface Tokens {
  // The color of the code no token colors; "" keeps the color of the text around it.
  color: string;
  lines: Token[][];
}
// The colors of a block, or null for one that stays plain.
export type Tokenize = (block: Block, theme: Theme) => Promise<Tokens | null>;

export interface Ask {
  id: number;
  block: Block;
  theme: Theme;
}
export interface Answer {
  id: number;
  tokens: Tokens | null;
}

// Blocks sent to be colored at one time. The rest wait here, where one that has left the page can still be dropped.
const AT_ONCE = 4;
// Characters of code whose colors are kept.
const KEPT_CHARS = 1_000_000;
// A block longer than this stays plain.
const LONGEST_BLOCK = 200_000;

const keyOf = (block: Block, theme: Theme) => `${theme} ${block.language} ${block.text}`;

interface Waiting {
  block: Block;
  theme: Theme;
  sent: boolean;
  tell: Set<(tokens: Tokens | null) => void>;
}

// Asks for each block's colors once, however many places show it, and keeps the newest answers.
export class TokenCache {
  private kept = new Map<string, Tokens | null>();
  private chars = 0;
  private waiting = new Map<string, Waiting>();
  private sent = 0;

  constructor(private tokenize: Tokenize) {}

  // A block's colors, null when it stays plain, or undefined when nobody has asked yet.
  get(block: Block, theme: Theme): Tokens | null | undefined {
    if (!block.language || !block.text.trim() || block.text.length > LONGEST_BLOCK) return null;
    const key = keyOf(block, theme);
    const tokens = this.kept.get(key);
    if (tokens !== undefined) this.kept.delete(key), this.kept.set(key, tokens);
    return tokens;
  }

  // Asks for a block's colors. The function it returns takes the ask back: a block nobody waits for is not colored.
  ask(block: Block, theme: Theme, tell: (tokens: Tokens | null) => void): () => void {
    const kept = this.get(block, theme);
    if (kept !== undefined) return tell(kept), () => undefined;
    const key = keyOf(block, theme);
    const asked = this.waiting.get(key) ?? { block, theme, sent: false, tell: new Set() };
    asked.tell.add(tell);
    this.waiting.set(key, asked);
    this.send();
    return () => {
      asked.tell.delete(tell);
      if (!asked.tell.size && !asked.sent) this.waiting.delete(key);
    };
  }

  private send(): void {
    for (const [key, asked] of this.waiting) {
      if (this.sent >= AT_ONCE) return;
      if (asked.sent) continue;
      asked.sent = true;
      this.sent++;
      const answered = (tokens: Tokens | null) => {
        this.sent--;
        this.waiting.delete(key);
        for (const tell of asked.tell) tell(tokens);
        this.send();
      };
      // An ask that failed is not kept, so the next place that shows the block asks again.
      this.tokenize(asked.block, asked.theme).then((tokens) => (this.keep(key, tokens), answered(tokens)), () => answered(null));
    }
  }

  private keep(key: string, tokens: Tokens | null): void {
    this.kept.set(key, tokens);
    this.chars += key.length;
    for (const oldest of this.kept.keys()) {
      if (this.chars <= KEPT_CHARS) break;
      this.kept.delete(oldest);
      this.chars -= oldest.length;
    }
  }
}

// Colors blocks in a worker, started on the first one. A worker that stops leaves its blocks plain, and the next block
// starts another, a few times at most: after a deploy the page's own worker file may be gone.
export function inWorker(start: () => Worker): Tokenize {
  let worker: Worker | null = null;
  let starts = 0;
  let asked = 0;
  const waiting = new Map<number, { done: (tokens: Tokens | null) => void; failed: (why: Error) => void }>();
  const stopped = () => {
    worker?.terminate();
    worker = null;
    const left = [...waiting.values()];
    waiting.clear();
    for (const { failed } of left) failed(new Error("the worker that colors code stopped"));
  };
  return (block, theme) =>
    new Promise((done, failed) => {
      if (!worker) {
        if (starts++ >= 3) return done(null);
        worker = start();
        worker.onerror = stopped;
        worker.onmessage = ({ data }: MessageEvent<Answer>) => {
          waiting.get(data.id)?.done(data.tokens);
          waiting.delete(data.id);
        };
      }
      waiting.set(++asked, { done, failed });
      worker.postMessage({ id: asked, block, theme } satisfies Ask);
    });
}

// A browser with no workers, and a test that brings no tokenizer, show code plain.
let cache = new TokenCache(typeof Worker === "undefined" ? async () => null : inWorker(() => new Worker(new URL("./tokenizer.worker.ts", import.meta.url), { type: "module" })));

// How far outside the view an element counts as in it, inside a box that scrolls too, so a reader who scrolls meets
// colors. A browser without scrollMargin colors what is in the box's view.
const NEAR = { rootMargin: "400px", scrollMargin: "400px" };
const watched = new Map<Element, Set<(near: boolean) => void>>();
let observer: IntersectionObserver | undefined;

// Tells when an element comes into view and leaves it, until the function it returns is called.
function whileNear(element: Element, tell: (near: boolean) => void): () => void {
  observer ??= new IntersectionObserver((entries) => {
    for (const entry of entries) for (const told of watched.get(entry.target) ?? []) told(entry.isIntersecting);
  }, NEAR);
  const tells = watched.get(element) ?? new Set();
  watched.set(element, tells.add(tell));
  // Observed again for each one that listens, since the browser tells only a new target where it is.
  observer.unobserve(element);
  observer.observe(element);
  return () => {
    tells.delete(tell);
    if (tells.size) return;
    watched.delete(element);
    observer?.unobserve(element);
  };
}

// Starts over with another way to color code: a test's, in place of the worker.
export function tokenizeWith(tokenize: Tokenize): void {
  cache = new TokenCache(tokenize);
  observer = undefined;
}

// A block's colors, asked for while `near`, the element that shows it, is in view or close to it. Null until they are
// here, and for a block that stays plain. Another text or theme is another block: its colors are never the last one's.
export function useTokens(near: RefObject<Element | null>, block: Block | null, theme: Theme): Tokens | null {
  const language = block?.language ?? "";
  const text = block?.text ?? "";
  const [held, hold] = useState<{ language: string; text: string; theme: Theme; tokens: Tokens | null } | null>(null);
  const own = held && held.text === text && held.language === language && held.theme === theme ? held.tokens : undefined;
  const tokens = own === undefined ? cache.get({ language, text }, theme) : own;
  const missing = tokens === undefined;
  useEffect(() => {
    if (!missing || !near.current) return;
    let takeBack: (() => void) | null = null;
    const leave = whileNear(near.current, (inView) => {
      if (inView) {
        // Drawing the colors gives way to a press or a key, as it is never urgent.
        takeBack ??= cache.ask({ language, text }, theme, (answer) => startTransition(() => hold({ language, text, theme, tokens: answer })));
      } else {
        takeBack?.();
        takeBack = null;
      }
    });
    return () => {
      leave();
      takeBack?.();
    };
  }, [near, language, text, theme, missing]);
  return tokens ?? null;
}
