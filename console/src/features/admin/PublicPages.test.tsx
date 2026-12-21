import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { retries } from "../../client";
import { AccessProvider, accessOf } from "../../access";
import { theme } from "../../theme";
import { PublicPagesPage, type PublicPage } from "./PublicPages";

retries.baseMs = 0;
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const PRIVACY: PublicPage = { name: "privacy", title: "Privacy policy", path: "/privacy", body: "# Privacy policy\n\nMuxxy keeps your email.\n", shipped: true, saved_by: null, saved_at: null };
const TERMS: PublicPage = { name: "terms", title: "Terms of service", path: "/terms", body: "# Terms of service\n", shipped: true, saved_by: null, saved_at: null };

function show(at = "/sysadmin/pages", level: "read" | "change" = "change") {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[at]}>
        <AccessProvider value={accessOf({ areas: { public_pages: level } })}>
          <PublicPagesPage />
        </AccessProvider>
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("the sysadmin edits the privacy policy, sees it drawn, and saves it", async () => {
  const sent: { url: string; method: string; body: string }[] = [];
  // The planner keeps what was saved, and a read after a save answers it.
  let privacy = PRIVACY;
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    sent.push({ url, method: init?.method ?? "GET", body: String(init?.body ?? "") });
    if (url.endsWith("/preview")) return json({ html: `<h1>drawn ${JSON.parse(String(init?.body)).body.length}</h1>` });
    if (init?.method === "PUT") {
      privacy = { ...PRIVACY, body: JSON.parse(String(init.body)).body, shipped: false, saved_by: "dave@example.com", saved_at: "2026-11-29T10:00:00+00:00" };
      return json(privacy);
    }
    return json({ pages: [privacy, TERMS], max_chars: 20000 });
  }));
  show();

  const text = (await screen.findByLabelText("Text of the privacy policy")) as HTMLTextAreaElement;
  expect(text.value).toBe(PRIVACY.body);
  expect(screen.getByTestId("public-page-source").textContent).toBe("This is the text Muxxy came with.");
  expect(screen.getByTestId("public-page-address").getAttribute("href")).toBe("/privacy");
  // The planner draws the preview, a moment after the text is there.
  const frame = screen.getByTitle("The privacy policy page") as HTMLIFrameElement;
  await waitFor(() => expect(frame.getAttribute("srcdoc")).toBe(`<h1>drawn ${PRIVACY.body.length}</h1>`));
  expect(frame.getAttribute("sandbox")).toBe("");
  expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);

  fireEvent.change(text, { target: { value: "# Ours\n" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));

  expect((await screen.findByTestId("public-page-saved")).textContent).toBe("Saved. Visitors see this text now.");
  const put = sent.find((s) => s.method === "PUT");
  expect(put?.url).toContain("/v1/admin/pages/privacy");
  expect(JSON.parse(put?.body ?? "{}")).toEqual({ body: "# Ours\n" });
  expect(screen.getByTestId("public-page-source").textContent).toContain("Last saved by dave@example.com");
  expect(screen.getByRole("button", { name: "Use Muxxy's own text" })).toBeTruthy();
});

test("the terms have their own tab, and a failed save says what to do", async () => {
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith("/preview")) return json({ html: "<h1>Terms</h1>" });
    if (init?.method === "PUT") return json({ detail: "the page is empty: write its text" }, 422);
    return json({ pages: [PRIVACY, TERMS], max_chars: 20000 });
  }));
  show("/sysadmin/pages?page=terms");

  const text = await screen.findByLabelText("Text of the terms of service");
  expect(screen.getByRole("tab", { name: "Terms of service" }).getAttribute("aria-selected")).toBe("true");
  fireEvent.change(text, { target: { value: "x" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));

  expect((await screen.findByTestId("action-failed")).textContent).toContain("the page is empty: write its text. Nothing changed.");
  expect((screen.getByLabelText("Text of the terms of service") as HTMLTextAreaElement).value).toBe("x");
});

test.each([
  ["Save", "Saving…", () => fireEvent.change(screen.getByLabelText("Text of the privacy policy"), { target: { value: "# Privacy\n" } })],
  ["Use Muxxy's own text", "Restoring…", () => undefined],
])("%s is busy from the press, and a refusal shows under it", async (name, doing, before) => {
  // Each send waits for its answer, so the test sees the button while the send is out.
  const sends: ((status: number, body: unknown) => void)[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url.endsWith("/preview")) return json({ html: "<h1>drawn</h1>" });
    if ((init?.method ?? "GET") === "GET") return json({ pages: [{ ...PRIVACY, shipped: false }, TERMS], max_chars: 20000 });
    return new Promise<Response>((resolve) => sends.push((status, body) => resolve(json(body, status))));
  });
  show();
  await screen.findByLabelText("Text of the privacy policy");
  before();
  const button = screen.getByRole("button", { name });
  fireEvent.click(button);
  expect(button.getAttribute("aria-busy")).toBe("true");
  expect(button.textContent).toBe(doing);
  sends[0](409, { detail: "The planner turned it down." });
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("The planner turned it down. Nothing changed.");
  expect(button.parentElement?.contains(failed)).toBe(true);
});

test("a save whose answer came back shows the saved text, though the read after it fails", async () => {
  let saved = false;
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith("/preview")) return json({ html: "<h1>drawn</h1>" });
    if (init?.method === "PUT") {
      saved = true;
      return json({ ...PRIVACY, body: JSON.parse(String(init.body)).body, shipped: false, saved_by: "dave@example.com", saved_at: "2026-11-29T10:00:00+00:00" });
    }
    return saved ? json({ detail: "The planner is restarting." }, 503) : json({ pages: [PRIVACY, TERMS], max_chars: 20000 });
  }));
  show();
  const text = await screen.findByLabelText("Text of the privacy policy");
  fireEvent.change(text, { target: { value: "# Ours\n" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));

  expect((await screen.findByTestId("public-page-saved")).textContent).toBe("Saved. Visitors see this text now.");
  expect((screen.getByLabelText("Text of the privacy policy") as HTMLTextAreaElement).value).toBe("# Ours\n");
  expect(screen.getByTestId("public-page-source").textContent).toContain("Last saved by dave@example.com");
  expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
});

test("while Save is out, Undo and Use Muxxy's own text wait, and a refused save keeps the draft", async () => {
  const sends: ((status: number, body: unknown) => void)[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url.endsWith("/preview")) return json({ html: "<h1>drawn</h1>" });
    if ((init?.method ?? "GET") === "GET") return json({ pages: [{ ...PRIVACY, shipped: false }, TERMS], max_chars: 20000 });
    return new Promise<Response>((resolve) => sends.push((status, body) => resolve(json(body, status))));
  });
  show();
  const text = await screen.findByLabelText("Text of the privacy policy");
  fireEvent.change(text, { target: { value: "# Mine\n" } });
  const undo = screen.getByRole("button", { name: "Undo my changes" }) as HTMLButtonElement;
  const restore = screen.getByRole("button", { name: "Use Muxxy's own text" }) as HTMLButtonElement;
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(undo.disabled).toBe(true);
  expect(restore.disabled).toBe(true);
  expect((text as HTMLTextAreaElement).readOnly).toBe(true);
  fireEvent.click(undo);
  fireEvent.click(restore);
  expect(sends.length).toBe(1);

  sends[0](409, { detail: "The planner turned it down." });
  expect((await screen.findByTestId("action-failed")).textContent).toContain("The planner turned it down. Nothing changed.");
  expect((screen.getByLabelText("Text of the privacy policy") as HTMLTextAreaElement).value).toBe("# Mine\n");
  expect(undo.disabled).toBe(false);
  expect(restore.disabled).toBe(false);
});

// The preview is sent as the sysadmin types: each answer waits here until the test gives it.
function heldPreviews(): { asked: string[]; give: (n: number, status?: number, body?: unknown) => void } {
  const asked: string[] = [];
  const answers: ((response: Response) => void)[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url.endsWith("/preview")) {
      asked.push(JSON.parse(String(init?.body)).body);
      return new Promise<Response>((resolve) => answers.push(resolve));
    }
    return json({ pages: [PRIVACY, TERMS], max_chars: 20000 });
  });
  return { asked, give: (n, status = 200, body) => answers[n](json(body ?? { html: `<p>${asked[n]}</p>` }, status)) };
}

test("the preview's older answer does not replace a newer one", async () => {
  const previews = heldPreviews();
  show();
  const text = await screen.findByLabelText("Text of the privacy policy");
  await waitFor(() => expect(previews.asked).toEqual([PRIVACY.body]));
  expect(screen.getByTestId("public-page-drawing").textContent).toBe("Drawing…");
  fireEvent.change(text, { target: { value: "# Older\n" } });
  await waitFor(() => expect(previews.asked).toHaveLength(2));
  fireEvent.change(text, { target: { value: "# Newer\n" } });
  await waitFor(() => expect(previews.asked).toEqual([PRIVACY.body, "# Older\n", "# Newer\n"]));

  const frame = screen.getByTitle("The privacy policy page") as HTMLIFrameElement;
  previews.give(2);
  await waitFor(() => expect(frame.getAttribute("srcdoc")).toBe("<p># Newer\n</p>"));
  previews.give(1);
  previews.give(0);
  await waitFor(() => expect(screen.queryByTestId("public-page-drawing")).toBeNull());
  expect(frame.getAttribute("srcdoc")).toBe("<p># Newer\n</p>");
});

test("a preview that fails says why beside it and to keep typing, and the next one drawn clears it", async () => {
  const previews = heldPreviews();
  show();
  const text = await screen.findByLabelText("Text of the privacy policy");
  await waitFor(() => expect(previews.asked).toHaveLength(1));
  previews.give(0, 422, { detail: "The text is too long." });
  const failed = await screen.findByTestId("public-page-preview-failed");
  expect(failed.textContent).toBe("Muxxy could not draw the preview: The text is too long. Keep typing to try again.");

  fireEvent.change(text, { target: { value: "# Again\n" } });
  await waitFor(() => expect(previews.asked).toHaveLength(2));
  previews.give(1);
  await waitFor(() => expect(screen.queryByTestId("public-page-preview-failed")).toBeNull());
  expect((screen.getByTitle("The privacy policy page") as HTMLIFrameElement).getAttribute("srcdoc")).toBe("<p># Again\n</p>");
});

test("one who only reads the pages is told only an admin can change them; one who changes them is told nothing", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(json({ pages: [PRIVACY, TERMS], max_chars: 20000 })));
  show("/sysadmin/pages", "read");
  expect((await screen.findByTestId("read-only")).textContent).toBe("Read only. Only an admin can change this");
  cleanup();
  show();
  await screen.findByRole("tab", { name: "Privacy policy" });
  expect(screen.queryByTestId("read-only")).toBeNull();
});
