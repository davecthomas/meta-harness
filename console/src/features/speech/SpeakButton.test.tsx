import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { retries } from "../../client";
import { theme } from "../../theme";
import { SpeakButton, forgetSpeech, type Speech } from "./SpeakButton";

retries.baseMs = 0;
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forgetSpeech();
});

const PROVIDERS = (set: string[]): Speech["providers"] => [
  { provider: "openai", name: "OpenAI", set: set.includes("openai") },
  { provider: "google", name: "Google", set: set.includes("google") },
];

function show(mine: Speech, heard: () => Response = () => new Response(JSON.stringify({ text: " Fix the login page. " }), { status: 200 })) {
  const sent: { type: string | undefined; body: unknown }[] = [];
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    if ((init?.method ?? "GET") === "GET") return Promise.resolve(new Response(JSON.stringify(mine), { status: 200 }));
    sent.push({ type: (init?.headers as Record<string, string>)["Content-Type"], body: init?.body });
    return Promise.resolve(heard());
  });
  const onText = vi.fn();
  render(<MantineProvider theme={theme}><SpeakButton onText={onText} /></MantineProvider>);
  return { onText, sent };
}

// A recorder that hands over one piece of sound when stopped.
function recording() {
  const stop = vi.fn();
  class Recorder {
    state = "inactive";
    mimeType = "audio/webm";
    stream: unknown;
    ondataavailable: ((e: { data: Blob }) => void) | null = null;
    onstop: (() => void) | null = null;
    constructor(stream: unknown) {
      this.stream = stream;
    }
    start() {
      this.state = "recording";
    }
    stop() {
      this.state = "inactive";
      this.ondataavailable?.({ data: new Blob(["sound"], { type: "audio/webm" }) });
      this.onstop?.();
    }
  }
  vi.stubGlobal("MediaRecorder", Recorder);
  vi.stubGlobal("navigator", { ...navigator, mediaDevices: { getUserMedia: () => Promise.resolve({ getTracks: () => [{ stop }] }) } });
  return { stop };
}

test("with no key for it, the microphone is dimmed and a press says which keys turn it on", async () => {
  const { onText, sent } = show({ enabled: false, providers: PROVIDERS([]), max_seconds: 120 });

  const button = await screen.findByTestId("speak");
  expect(button.getAttribute("aria-disabled")).toBe("true");
  expect(button.getAttribute("data-state")).toBe("off");
  fireEvent.click(button);

  expect((await screen.findByTestId("speak-needs-key")).textContent).toBe("To speak instead of typing, add an API key for OpenAI or Google.");
  expect(screen.getByTestId("speak-add-key").getAttribute("href")).toBe("/settings#model-keys");
  expect(sent).toEqual([]);
  expect(onText).not.toHaveBeenCalled();
});

test("a press records, a second press sends the sound, and what was said goes to the field", async () => {
  const mic = recording();
  const { onText, sent } = show({ enabled: true, providers: PROVIDERS(["openai"]), max_seconds: 120 });

  const button = await screen.findByTestId("speak");
  fireEvent.click(button);
  await waitFor(() => expect(button.getAttribute("data-state")).toBe("recording"));
  fireEvent.click(button);

  await waitFor(() => expect(onText).toHaveBeenCalledWith("Fix the login page."));
  expect(sent).toHaveLength(1);
  expect(sent[0].type).toBe("audio/webm");
  expect(sent[0].body).toBeInstanceOf(Blob);
  expect(mic.stop).toHaveBeenCalled();
  expect(button.getAttribute("data-state")).toBe("idle");
});

test("a refusal says why and how to go on, and writes nothing", async () => {
  recording();
  const { onText } = show(
    { enabled: true, providers: PROVIDERS(["google"]), max_seconds: 120 },
    () => new Response(JSON.stringify({ detail: "Google refused the key" }), { status: 422 }),
  );

  const button = await screen.findByTestId("speak");
  fireEvent.click(button);
  await waitFor(() => expect(button.getAttribute("data-state")).toBe("recording"));
  fireEvent.click(button);

  expect((await screen.findByTestId("speak-said")).textContent).toBe("Google refused the key. Press the microphone to try again.");
  expect(onText).not.toHaveBeenCalled();
});

test("a microphone the browser refuses says how to allow it", async () => {
  vi.stubGlobal("MediaRecorder", class {});
  vi.stubGlobal("navigator", { ...navigator, mediaDevices: { getUserMedia: () => Promise.reject(new Error("denied")) } });
  show({ enabled: true, providers: PROVIDERS(["openai"]), max_seconds: 120 });

  fireEvent.click(await screen.findByTestId("speak"));

  expect((await screen.findByTestId("speak-said")).textContent).toContain("Allow it for this site");
});

test("a deployment with no speech to text shows no microphone", async () => {
  show({ enabled: false, providers: [], max_seconds: 120 });
  await waitFor(() => expect(screen.queryByTestId("speak")).toBeNull());
});
