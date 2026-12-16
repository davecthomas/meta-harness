import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { retries, SIGNED_OUT } from "../../client";
import { api } from "../../api";
import { useData } from "../../data";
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

// Another part that shows the keys, as new user setup's step does.
function KeysCount() {
  const { data } = useData(api.modelKeys());
  return <p data-testid="keys-set">{data ? data.keys.filter((key) => key.set).length : "loading"}</p>;
}

// reads: every read of the keys, counted.
function show(first: ModelKeys, answer?: (method: string, url: string) => Response, more = false) {
  const asked: { method: string; url: string; body: unknown }[] = [];
  const reads: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (method !== "GET") asked.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
    else if (url === "/v1/me/keys") reads.push(url);
    const said = answer?.(method, url) ?? new Response(JSON.stringify(method === "GET" ? first : KEYS(method === "PUT" ? ["anthropic"] : [])), { status: 200, headers: { "Content-Type": "application/json" } });
    return Promise.resolve(said);
  });
  render(<MantineProvider theme={theme}><MemoryRouter><ModelKeysSection />{more && <KeysCount />}</MemoryRouter></MantineProvider>);
  return { asked, reads };
}

test("a user pastes a key, saves it, and then sees it as stars and its last four characters", async () => {
  const { asked } = show(KEYS());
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

test("a key saved shows in every part that shows the keys, with no read after the save", async () => {
  const { reads } = show(KEYS(), undefined, true);
  const row = await screen.findByTestId("model-key-anthropic");
  await waitFor(() => expect(screen.getByTestId("keys-set").textContent).toBe("0"));
  // Two parts show the keys, from one read.
  expect(reads).toHaveLength(1);
  fireEvent.change(within(row).getByLabelText("Anthropic API key"), { target: { value: "sk-ant-secret-key-1234WXYZ" } });
  // Enter in the field saves, as Save does.
  fireEvent.submit(within(row).getByLabelText("Anthropic API key").closest("form")!);
  await waitFor(() => expect(screen.getByTestId("keys-set").textContent).toBe("1"));
  expect((within(screen.getByTestId("model-key-anthropic")).getByLabelText("Anthropic API key") as HTMLInputElement).value).toBe("*********WXYZ");
  expect(reads).toHaveLength(1);
});

test("a set key can be removed, and one that is not set offers no Remove", async () => {
  const { asked } = show(KEYS(["anthropic"]));
  const row = await screen.findByTestId("model-key-anthropic");
  expect(within(screen.getByTestId("model-key-openai")).queryByRole("button", { name: "Remove" })).toBeNull();
  fireEvent.click(within(row).getByRole("button", { name: "Remove" }));
  await waitFor(() => expect(asked).toEqual([{ method: "DELETE", url: "/v1/me/keys/anthropic", body: null }]));
  await waitFor(() => expect(screen.getByTestId("model-key-anthropic").textContent).toContain("Not set"));
});

test("a refusal shows beside the row's Save with its reason and that nothing changed, and the typed key stays", async () => {
  show(KEYS(), (method) => (method === "PUT" ? new Response(JSON.stringify({ detail: "that does not read as an API key" }), { status: 422, headers: { "Content-Type": "application/json" } }) : new Response(JSON.stringify(KEYS()), { status: 200, headers: { "Content-Type": "application/json" } })));
  const row = await screen.findByTestId("model-key-openai");
  const field = within(row).getByLabelText("OpenAI API key") as HTMLInputElement;
  fireEvent.change(field, { target: { value: "nope" } });
  fireEvent.click(within(row).getByRole("button", { name: "Save" }));
  const failed = await within(screen.getByTestId("model-key-openai")).findByTestId("action-failed");
  expect(failed.textContent).toBe("that does not read as an API key. Nothing changed.");
  // Only the row that failed says so.
  expect(within(screen.getByTestId("model-key-anthropic")).queryByTestId("action-failed")).toBeNull();
  expect(field.value).toBe("nope");
});

test("a save refused because the session ended tells the app, which shows the sign-in screen", async () => {
  const heard = vi.fn();
  window.addEventListener(SIGNED_OUT, heard);
  show(KEYS(), (method) => (method === "PUT" ? new Response(JSON.stringify({ detail: "not signed in" }), { status: 401, headers: { "Content-Type": "application/json" } }) : new Response(JSON.stringify(KEYS()), { status: 200, headers: { "Content-Type": "application/json" } })));
  const row = await screen.findByTestId("model-key-openai");
  fireEvent.change(within(row).getByLabelText("OpenAI API key"), { target: { value: "sk-new" } });
  fireEvent.click(within(row).getByRole("button", { name: "Save" }));
  await waitFor(() => expect(heard).toHaveBeenCalledTimes(1));
  window.removeEventListener(SIGNED_OUT, heard);
});

test("with users' keys off in the deployment, the section is not shown", async () => {
  show({ enabled: false, keys: [] });
  await waitFor(() => expect(screen.queryByTestId("model-keys")).toBeNull());
});

test("keys that cannot be read say why", async () => {
  show(KEYS(), (method) => (method === "GET" ? new Response(JSON.stringify({ detail: "the planner refused" }), { status: 400, headers: { "Content-Type": "application/json" } }) : new Response("{}", { status: 200 })));
  expect((await screen.findByTestId("error-alert")).textContent).toContain("the planner refused");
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
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("Muxxy could not be reached. Try again.");
  const details = screen.getByTestId("said-details");
  expect(details.textContent).toContain("Failed to fetch");
  expect(screen.getAllByText(/Failed to fetch/).filter((n) => !details.contains(n))).toHaveLength(0);
});
