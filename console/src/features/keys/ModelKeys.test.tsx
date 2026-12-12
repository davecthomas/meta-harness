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

test("a user pastes a key, saves it, and then sees it as stars and its last four characters", async () => {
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
  // The stored key shows so its owner knows it, never the key itself, and with no eye that could show nothing.
  await waitFor(() => expect((within(screen.getByTestId("model-key-anthropic")).getByLabelText("Anthropic API key") as HTMLInputElement).value).toBe("*********WXYZ"));
  const stored = within(screen.getByTestId("model-key-anthropic")).getByLabelText("Anthropic API key") as HTMLInputElement;
  expect(stored.readOnly).toBe(true);
  expect(stored.type).toBe("text");
  expect(within(screen.getByTestId("model-key-anthropic")).getByRole("button", { name: "Replace" })).toBeTruthy();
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
  expect(await screen.findByText('that does not read as an API key')).toBeTruthy();
  expect(screen.getByText('Press Save to try again.')).toBeTruthy();
  // The alert's own remedies stay beside the page's.
  expect(screen.getByText("Reload to try again")).toBeTruthy();
  expect(field.value).toBe("nope");
});

test("a save refused because the session ended offers Sign in again, not another press of Save", async () => {
  show(KEYS(), (method) => (method === "PUT" ? new Response(JSON.stringify({ detail: "not signed in" }), { status: 401, headers: { "Content-Type": "application/json" } }) : new Response(JSON.stringify(KEYS()), { status: 200, headers: { "Content-Type": "application/json" } })));
  const row = await screen.findByTestId("model-key-openai");
  fireEvent.change(within(row).getByLabelText("OpenAI API key"), { target: { value: "sk-new" } });
  fireEvent.click(within(row).getByRole("button", { name: "Save" }));
  expect(await screen.findByText("Sign in again")).toBeTruthy();
  expect(screen.getByText("Your session ended")).toBeTruthy();
  expect(screen.queryByText("Press Save to try again.")).toBeNull();
});

test("with users' keys off in the deployment, the section is not shown", async () => {
  show({ enabled: false, keys: [] });
  await waitFor(() => expect(screen.queryByTestId("model-keys")).toBeNull());
});

test("an admin on the deployment's keys is told so, with no empty box that reads as a missing key", async () => {
  show({ ...KEYS(), deployment_keys: true });
  const row = await screen.findByTestId("model-key-anthropic");
  expect((within(row).getByLabelText("Anthropic API key") as HTMLInputElement).value).toBe("The deployment's key");
  expect(row.textContent).not.toContain("Not set");
  expect(screen.getByTestId("model-keys").textContent).toContain("Your work uses the deployment's keys.");
  // Their own key is one press away, and the eye shows what they type.
  fireEvent.click(within(row).getByRole("button", { name: "Use my own key" }));
  expect((within(screen.getByTestId("model-key-anthropic")).getByLabelText("Anthropic API key") as HTMLInputElement).type).toBe("password");
  fireEvent.click(within(screen.getByTestId("model-key-anthropic")).getByRole("button", { name: "Cancel" }));
  expect((within(screen.getByTestId("model-key-anthropic")).getByLabelText("Anthropic API key") as HTMLInputElement).value).toBe("The deployment's key");
});

test("a key save that cannot reach Muxxy shows no raw message outside Details", async () => {
  show(KEYS(), (method) => {
    if (method === "PUT") throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(KEYS()), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  const row = await screen.findByTestId("model-key-anthropic");
  fireEvent.change(within(row).getByLabelText("Anthropic API key"), { target: { value: "sk-ant-secret" } });
  fireEvent.click(within(row).getByRole("button", { name: "Save" }));
  await screen.findByText("Muxxy could not be reached. Try again.");
  const details = screen.getByTestId("said-details");
  expect(details.textContent).toContain("Failed to fetch");
  expect(screen.getAllByText(/Failed to fetch/).filter((n) => !details.contains(n))).toHaveLength(0);
});
