import { afterEach } from "vitest";
import { retries } from "./client";
import { forget as forgetData } from "./data";

// Retries run in tests, without their backoff.
retries.baseMs = 0;

// jsdom lacks the browser APIs Mantine's components read at render.
Object.defineProperty(window, "matchMedia", {
  writable: true,
  value: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  }),
});

class Observer {
  observe() {}
  unobserve() {}
  disconnect() {}
}
window.ResizeObserver = Observer as unknown as typeof ResizeObserver;
// Autosizing text areas re-measure when web fonts finish loading.
Object.defineProperty(document, "fonts", {
  value: { addEventListener: () => {}, removeEventListener: () => {}, ready: Promise.resolve() },
});
window.IntersectionObserver = Observer as unknown as typeof IntersectionObserver;
// A combobox scrolls its selected option into view, which jsdom does not implement.
Element.prototype.scrollIntoView = function scrollIntoView() {};

// Every page reads what outside systems are down (components/Outside.tsx). A test that serves no answer of its
// own is answered "nothing is down" here, so no page's test reaches the network for it or logs a failed read
// after the test has ended. A test that stubs fetch answers it itself.
const network = globalThis.fetch;
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  if (url.startsWith("/v1/outside")) return Promise.resolve(new Response(JSON.stringify({ down: [], checked_at: "" }), { status: 200, headers: { "Content-Type": "application/json" } }));
  return network(input, init);
}) as typeof fetch;

// What pages read through useData is kept between renders (data.ts): each test starts with none of it.
afterEach(() => forgetData());
