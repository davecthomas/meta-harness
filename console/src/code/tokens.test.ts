import { expect, test, vi } from "vitest";
import { inWorker, TokenCache, type Ask, type Tokens } from "./tokens";

const block = (text: string) => ({ language: "py", text });
const found = (text: string): Tokens => ({ color: "#fff", lines: [[[text.length, "#f00", 0, ""]]] });

// A tokenizer whose answers come when the test gives them.
function held() {
  const asked: string[] = [];
  const answers: ((tokens: Tokens | null) => void)[] = [];
  const cache = new TokenCache(({ text }) => {
    asked.push(text);
    return new Promise((done) => answers.push(done));
  });
  return { asked, answers, cache };
}

test("a block asked for in several places is colored once, and its answer is kept", async () => {
  const { asked, answers, cache } = held();
  const places = [0, 1].map(() => new Promise((done) => void cache.ask(block("a"), "dark", done)));
  expect(cache.get(block("a"), "dark")).toBeUndefined();
  answers[0](found("a"));
  expect(await Promise.all(places)).toEqual([found("a"), found("a")]);
  expect(cache.get(block("a"), "dark")).toEqual(found("a"));
  expect(asked).toEqual(["a"]);
  // The same text in the other theme is another block.
  expect(cache.get(block("a"), "light")).toBeUndefined();
});

test("a block that leaves before its turn is not colored", async () => {
  const { asked, answers, cache } = held();
  const first = new Promise((done) => void cache.ask(block("a"), "dark", done));
  const takeBack = ["b", "c", "d", "e", "f"].map((text) => cache.ask(block(text), "dark", () => undefined));
  expect(asked).toEqual(["a", "b", "c", "d"]);
  takeBack[3]();
  answers[0](null);
  await first;
  expect(asked).toEqual(["a", "b", "c", "d", "f"]);
});

test("a block whose answer came while it was out of view has its colors when it is back", async () => {
  const { asked, answers, cache } = held();
  cache.ask(block("a"), "dark", () => undefined)();
  answers[0](found("a"));
  await vi.waitFor(() => expect(cache.get(block("a"), "dark")).toEqual(found("a")));
  expect(await new Promise((done) => void cache.ask(block("a"), "dark", done))).toEqual(found("a"));
  expect(asked).toEqual(["a"]);
});

test("a block that failed is asked for again, and one that stays plain is not", async () => {
  let fails = true;
  const tokenize = vi.fn(() => (fails ? Promise.reject(new Error("stopped")) : Promise.resolve(null)));
  const cache = new TokenCache(tokenize);
  const ask = () => new Promise((done) => void cache.ask(block("a"), "dark", done));
  expect(await ask()).toBeNull();
  expect(cache.get(block("a"), "dark")).toBeUndefined();
  fails = false;
  expect(await ask()).toBeNull();
  expect(cache.get(block("a"), "dark")).toBeNull();
  expect(tokenize).toHaveBeenCalledTimes(2);
});

test("the oldest colors go once too many are kept, and one just used stays", async () => {
  const cache = new TokenCache(async ({ text }) => found(text));
  const ask = (text: string) => new Promise((done) => void cache.ask(block(text), "dark", done));
  const long = (letter: string) => letter.repeat(190_000);
  for (const letter of ["a", "b", "c", "d", "e"]) await ask(long(letter));
  expect(cache.get(block(long("a")), "dark")).toBeTruthy();
  await ask(long("f"));
  expect(cache.get(block(long("b")), "dark")).toBeUndefined();
  expect(cache.get(block(long("a")), "dark")).toBeTruthy();
});

test("a block with no language, no text or too much of it stays plain and is never sent", () => {
  const { asked, cache } = held();
  expect(cache.get({ language: "", text: "words" }, "dark")).toBeNull();
  expect(cache.get(block(" \n"), "dark")).toBeNull();
  expect(cache.get(block("x".repeat(200_001)), "dark")).toBeNull();
  expect(asked).toEqual([]);
});

// A worker that answers what it is asked, until the test stops it.
class FakeWorker {
  onmessage: ((message: { data: unknown }) => void) | null = null;
  onerror: (() => void) | null = null;
  asks: Ask[] = [];
  terminate = vi.fn();
  postMessage(ask: Ask) { this.asks.push(ask); }
  answer(ask: Ask) { this.onmessage!({ data: { id: ask.id, tokens: found(ask.block.text) } }); }
}

test("one worker colors every block, and each answer goes to its own", async () => {
  const workers: FakeWorker[] = [];
  const tokenize = inWorker(() => (workers.push(new FakeWorker()), workers.at(-1) as unknown as Worker));
  expect(workers).toHaveLength(0);
  const [a, bb] = [tokenize(block("a"), "dark"), tokenize(block("bb"), "dark")];
  expect(workers).toHaveLength(1);
  workers[0].asks.slice().reverse().forEach((ask) => workers[0].answer(ask));
  expect(await a).toEqual(found("a"));
  expect(await bb).toEqual(found("bb"));
});

test("a worker that stops fails its blocks, and is started again three times at most", async () => {
  const workers: FakeWorker[] = [];
  const tokenize = inWorker(() => (workers.push(new FakeWorker()), workers.at(-1) as unknown as Worker));
  for (let n = 0; n < 3; n++) {
    const asked = tokenize(block("a"), "dark");
    workers[n].onerror!();
    await expect(asked).rejects.toThrow("stopped");
    expect(workers[n].terminate).toHaveBeenCalled();
  }
  expect(await tokenize(block("a"), "dark")).toBeNull();
  expect(workers).toHaveLength(3);
});
