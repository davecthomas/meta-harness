import { afterEach, expect, test, vi } from "vitest";
import { copyText } from "./copyText";

afterEach(() => vi.unstubAllGlobals());

class Item {
  constructor(public parts: Record<string, Blob>) {}
}

test("formatted text goes on the clipboard with the plain text beside it", async () => {
  const wrote: Record<string, string>[] = [];
  vi.stubGlobal("ClipboardItem", Item);
  vi.stubGlobal("navigator", {
    clipboard: {
      write: async (items: Item[]) => {
        wrote.push(Object.fromEntries(Object.entries(items[0].parts).map(([type, blob]) => [type, `${blob.type}, ${blob.size} bytes`])));
      },
    },
  });
  expect(await copyText("hi", "<b>hi</b>")).toBe(true);
  // The test browser's Blob cannot be read back: its type and size say what was put there.
  expect(wrote).toEqual([{ "text/html": "text/html, 9 bytes", "text/plain": "text/plain, 2 bytes" }]);
});

test("plain text, or formatted text in a browser that takes only plain text, is written as plain text", async () => {
  const wrote: string[] = [];
  vi.stubGlobal("navigator", { clipboard: { writeText: async (text: string) => void wrote.push(text) } });
  expect(await copyText("one")).toBe(true);
  expect(await copyText("two", "<b>two</b>")).toBe(true);
  expect(wrote).toEqual(["one", "two"]);
});

test("a browser that refuses, or has no clipboard, answers false", async () => {
  vi.stubGlobal("navigator", { clipboard: { writeText: () => Promise.reject(new DOMException("Write permission denied.", "NotAllowedError")) } });
  expect(await copyText("hi")).toBe(false);
  vi.stubGlobal("ClipboardItem", Item);
  vi.stubGlobal("navigator", { clipboard: { write: () => Promise.reject(new DOMException("Document is not focused.", "NotAllowedError")) } });
  expect(await copyText("hi", "<b>hi</b>")).toBe(false);
  vi.stubGlobal("navigator", {});
  expect(await copyText("hi")).toBe(false);
});
