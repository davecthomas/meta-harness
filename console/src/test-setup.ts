import { configure } from "@testing-library/dom";
import { afterEach, vi } from "vitest";

// Node 26 provides a localStorage that is missing until a file is named, and it hides jsdom's. Tests that
// keep a choice in it (the task page's diagram) need one that stores.
if (typeof localStorage === "undefined" || typeof localStorage.setItem !== "function") {
  const store = new Map<string, string>();
  const memory: Storage = {
    getItem: (key) => store.get(key) ?? null,
    setItem: (key, value) => { store.set(key, String(value)); },
    removeItem: (key) => { store.delete(key); },
    clear: () => { store.clear(); },
    key: (index) => [...store.keys()][index] ?? null,
    get length() { return store.size; },
  };
  Object.defineProperty(globalThis, "localStorage", { value: memory, configurable: true });
  Object.defineProperty(window, "localStorage", { value: memory, configurable: true });
}
import { retries } from "./client";
import { forget as forgetData } from "./data";

// Retries run in tests, without their backoff.
retries.baseMs = 0;

// How long findBy and waitFor wait for what they look for before they fail. On real time, a page's own timers
// (the pause after typing, the read after it) and its rendering take several times longer on a machine running
// the whole suite at once than they do alone, and Testing Library's own limit of one second failed tests that
// pass alone. A wait ends as soon as the page shows what it looks for, so a longer limit slows no passing test.
// The limit for a whole test is in vite.config.ts.
configure({ asyncUtilTimeout: 5000 });

// On fake time (testClock.ts), findBy and waitFor move the clock while they wait. Testing Library does this only
// when it finds Jest, so this gives it Vitest's clock under Jest's name. On real time it changes nothing.
// Each test ends on real time. This hook runs last, after the page and its timers are gone.
(globalThis as { jest?: unknown }).jest = { advanceTimersByTime: (ms: number) => vi.advanceTimersByTime(ms) };
afterEach(() => {
  vi.useRealTimers();
});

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
// jsdom lays nothing out: the page and everything on it measure 0 by 0. Mantine takes a field of that size for one
// scrolled out of view and hides its open dropdown, whose options then have no name to be found by. So the page has
// the window's size, and everything on it is in view.
Object.defineProperties(document.documentElement, {
  clientWidth: { configurable: true, get: () => window.innerWidth },
  clientHeight: { configurable: true, get: () => window.innerHeight },
});
Element.prototype.getBoundingClientRect = () => new DOMRect(0, 0, 100, 20);
// A combobox scrolls its selected option into view, which jsdom does not implement.
Element.prototype.scrollIntoView = function scrollIntoView() {};

// Every page reads what is true now and which outside systems are down (components/NoticesFor.tsx, Outside.tsx). A
// test that serves no answer of its own is answered "nothing" here, so no page's test reaches the network for it or logs a failed read
// after the test has ended. A test that stubs fetch answers it itself.
const network = globalThis.fetch;
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  if (url.startsWith("/v1/conditions")) return Promise.resolve(new Response(JSON.stringify({ conditions: [], checked_at: "" }), { status: 200 }));
  if (url.startsWith("/v1/outside")) return Promise.resolve(new Response(JSON.stringify({ down: [], checked_at: "" }), { status: 200, headers: { "Content-Type": "application/json" } }));
  return network(input, init);
}) as typeof fetch;

// What pages read through useData is kept between renders (data.ts): each test starts with none of it.
afterEach(() => forgetData());
