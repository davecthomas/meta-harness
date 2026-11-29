import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { retries } from "../../client";
import { theme } from "../../theme";
import { ModelKeysSection, type ModelKeys } from "./ModelKeys";

retries.baseMs = 0;
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const KEYS = (set: string[] = []): ModelKeys => ({
  enabled: true,
  keys: [
    { provider: "anthropic", name: "Anthropic", set: set.includes("anthropic"), hint: set.includes("anthropic") ? "WXYZ" : "", set_at: null },
    { provider: "openai", name: "OpenAI", set: set.includes("openai"), hint: "", set_at: null },
    { provider: "google", name: "Google", set: set.includes("google"), hint: "", set_at: null },
  ],
});

function show(first: ModelKeys, answer?: (method: string, url: string) => Response) {
  const asked: { method: string; url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (method !== "GET") asked.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
    const said = answer?.(method, url) ?? new Response(JSON.stringify(method === "GET" ? first : KEYS(method === "PUT" ? ["anthropic"] : [])), { status: 200, headers: { "Content-Type": "application/json" } });
    return Promise.resolve(said);
  });
  render(<MantineProvider theme={theme}><MemoryRouter><ModelKeysSection /></MemoryRouter></MantineProvider>);
  return asked;
}

test("a user pastes a key, saves it, and then sees only that it is set", async () => {
  const asked = show(KEYS());
  const row = await screen.findByTestId("model-key-anthropic");
  expect(row.textContent).toContain("Not set");
  const save = within(row).getByRole("button", { name: "Save" }) as HTMLButtonElement;
  expect(save.disabled).toBe(true);
  const field = within(row).getByLabelText("Anthropic API key") as HTMLInputElement;
  expect(field.type).toBe("password");
  fireEvent.change(field, { target: { value: "sk-ant-secret-key-1234WXYZ" } });
  fireEvent.click(save);
  await waitFor(() => expect(asked).toEqual([{ method: "PUT", url: "/v1/me/keys/anthropic", body: { key: "sk-ant-secret-key-1234WXYZ" } }]));
  await waitFor(() => expect(screen.getByTestId("model-key-anthropic").textContent).toContain("Set, ends in WXYZ"));
  expect((within(screen.getByTestId("model-key-anthropic")).getByLabelText("Anthropic API key") as HTMLInputElement).value).toBe("");
});

test("a set key can be removed, and one that is not set offers no Remove", async () => {
  const asked = show(KEYS(["anthropic"]));
  const row = await screen.findByTestId("model-key-anthropic");
  expect(within(screen.getByTestId("model-key-openai")).queryByRole("button", { name: "Remove" })).toBeNull();
  fireEvent.click(within(row).getByRole("button", { name: "Remove" }));
  await waitFor(() => expect(asked).toEqual([{ method: "DELETE", url: "/v1/me/keys/anthropic", body: null }]));
  await waitFor(() => expect(screen.getByTestId("model-key-anthropic").textContent).toContain("Not set"));
});

test("a refusal is shown with what to press, and the typed key stays", async () => {
  show(KEYS(), (method) => (method === "PUT" ? new Response(JSON.stringify({ detail: "that does not read as an API key" }), { status: 422, headers: { "Content-Type": "application/json" } }) : new Response(JSON.stringify(KEYS()), { status: 200, headers: { "Content-Type": "application/json" } })));
  const row = await screen.findByTestId("model-key-openai");
  const field = within(row).getByLabelText("OpenAI API key") as HTMLInputElement;
  fireEvent.change(field, { target: { value: "nope" } });
  fireEvent.click(within(row).getByRole("button", { name: "Save" }));
  expect(await screen.findByText(/that does not read as an API key\. Press Save to try again\./)).toBeTruthy();
  expect(field.value).toBe("nope");
});

test("with users' keys off in the deployment, the section is not shown", async () => {
  show({ enabled: false, keys: [] });
  await waitFor(() => expect(screen.queryByTestId("model-keys")).toBeNull());
});
