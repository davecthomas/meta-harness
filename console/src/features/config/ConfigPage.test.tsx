import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { CHECK_FIRST } from "../../action";
import { AccessProvider, accessOf } from "../../access";
import { ConfigPage, KindPanel } from "./ConfigPage";
import { theme } from "../../theme";
import { forget } from "../../data";
import { CATALOG, SAVED, stateOf, VERSION } from "./testModels";
import { KEPT_TAB } from "./keptTab";

// The AI models tab is the example of what every kind's panel does: stage, review, save, roll back. Its page is
// drawn from the state the service gives (AiModelsView.test.tsx), which testModels.ts stands in for here.
const MODELS = SAVED;

// The answers of the two routes the AI models page reads its state from, for the version `saved`. A draft is
// answered as it came, with its own state, and nothing is saved.
function modelsState(url: string, init: RequestInit | undefined, saved: Record<string, any>): Promise<Response> | undefined {
  if (url === "/v1/config/ai-models") return respond({ version: 1, state: stateOf(saved) });
  if (url !== "/v1/config/ai-models/draft") return undefined;
  const { document } = JSON.parse(String(init?.body));
  return respond({ document, state: stateOf(document) });
}

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

function stub(onPut: (body: any, url: string) => Promise<Response>) {
  // The settings few people change are folded away until someone opens them: these tests edit them.
  localStorage.setItem("mh:fold:/config:more-settings", "open");
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/config") {
      return respond({
        source: "db",
        kinds: [
          { kind: "ai_models", title: "AI models", description: "Every model.", version: 1, edited_by: "seed", created_at: VERSION.created_at },
          { kind: "profiles", title: "Harness profiles", description: "Profiles.", version: 1, edited_by: "seed", created_at: VERSION.created_at },
        ],
      });
    }
    if (init?.method === "PUT") return onPut(JSON.parse(String(init.body)), url);
    if (url === "/v1/config/ai_models") return respond(VERSION);
    if (url === "/v1/config/ai_models/versions") return respond({ versions: [VERSION] });
    if (url === "/v1/config/profiles/versions") return respond({ versions: [] });
    if (url === "/v1/config/profiles") return respond({ ...VERSION, kind: "profiles", document: { profiles: { "pi-lean": {}, "pi-careful": {} } } });
    if (url === "/v1/config/catalog") return respond(CATALOG);
    return modelsState(url, init, MODELS) ?? respond({ detail: "not stubbed" }, 404);
  });
}

function renderPage() {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/config"]}>
        <ConfigPage />
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("the AI models tab lays out each tier with its thinking level and its models in order, with no Edit button", async () => {
  stub(() => respond({}));
  renderPage();

  expect(await screen.findByText("thinking medium")).toBeTruthy();
  expect(screen.getByText("Tier 1")).toBeTruthy();
  expect(screen.getByText("Try the next tier up")).toBeTruthy();
  const tier = within(screen.getByTestId("place-tier:standard"));
  expect(tier.getAllByTestId("place-model").map((row) => row.textContent)).toEqual(["1claude-sonnet-4$3.00 in, $15.00 out", "2gpt-6-sol$1.00 in, $5.00 out"]);
  expect(screen.queryByText(/Allowed models/)).toBeNull();
  expect(screen.getByRole("tab", { name: /Harness profiles/ })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
});

test("an edit in place is staged and marked, and Review and save saves every change as the next version with its note", async () => {
  const saved: any[] = [];
  stub((body) => {
    saved.push(body);
    return respond({ ...VERSION, version: 2 });
  });
  renderPage();

  fireEvent.click(await screen.findByRole("button", { name: "Edit Description of standard" }));
  const description = screen.getByLabelText("Description of standard");
  fireEvent.change(description, { target: { value: "One module, clear checks." } });
  fireEvent.keyDown(description, { key: "Enter", ctrlKey: true });

  expect(await screen.findByText("1 change not saved yet")).toBeTruthy();
  expect(screen.getByText("not saved")).toBeTruthy();
  expect(saved).toHaveLength(0);

  fireEvent.click(screen.getByRole("button", { name: "Add a model to Standard tasks" }));
  fireEvent.click(within(await screen.findByRole("listbox", { name: "Add a model to Standard tasks" })).getByRole("option", { name: /^claude-sonnet-5/ }));
  expect(await screen.findByText("2 changes not saved yet")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Review and save" }));
  // The review says each change in words, by where it is; the JSON is behind a button.
  const changes = within(await screen.findByTestId("review-changes")).getAllByRole("listitem").map((item) => item.textContent);
  expect(changes).toEqual(["Standard tasks: added claude-sonnet-5", "router › tiers › standard › description: One module. to One module, clear checks."]);
  fireEvent.click(screen.getByRole("button", { name: "Show draft JSON" }));
  expect(screen.getByText(/Current draft: everything/)).toBeTruthy();
  const draft = screen.getByText(/"on_exhausted":/, { selector: "pre" });
  expect(JSON.parse(draft.textContent!).router.tiers[1].models).toEqual(["claude:claude-sonnet-4", "openai-responses:gpt-6-sol", "claude:claude-sonnet-5"]);
  fireEvent.click(screen.getByRole("button", { name: "Compare JSON" }));
  expect(screen.getByText(/Changes from version 1: .*added to your draft/)).toBeTruthy();
  expect(screen.queryByText(/Current draft: everything/)).toBeNull();
  expect(await screen.findByText(/\+ .*"claude:claude-sonnet-5"/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Note"), { target: { value: "Sonnet 5 too" } });
  fireEvent.click(screen.getByRole("button", { name: "Save as version 2" }));

  await waitFor(() => expect(saved).toHaveLength(1));
  expect(saved[0]).toMatchObject({
    note: "Sonnet 5 too",
    document: { router: { tiers: [{ name: "easy" }, { description: "One module, clear checks.", models: ["claude:claude-sonnet-4", "openai-responses:gpt-6-sol", "claude:claude-sonnet-5"] }] } },
  });
});

test("a saved version shows as soon as the save answers, though a read of it after the save fails", async () => {
  stub((body) => respond({ ...VERSION, version: 2, origin: "edit", edited_by: "dave@example.com", note: body.note, document: body.document }));
  const served = globalThis.fetch;
  let reads = 0;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
    url === "/v1/config/ai_models" && !init?.method && reads++ ? respond({ detail: "The planner did not answer." }, 400) : served(url, init),
  );
  renderPage();

  fireEvent.click(await screen.findByRole("button", { name: "Edit Description of standard" }));
  const description = screen.getByLabelText("Description of standard");
  fireEvent.change(description, { target: { value: "One module, clear checks." } });
  fireEvent.keyDown(description, { key: "Enter", ctrlKey: true });
  fireEvent.click(await screen.findByRole("button", { name: "Review and save" }));
  fireEvent.click(await screen.findByRole("button", { name: "Save as version 2" }));

  await waitFor(() => expect(screen.getByTestId("config-version-line").textContent).toContain("Version 2 · saved by dave@example.com"));
  expect(screen.getByText("One module, clear checks.")).toBeTruthy();
  expect(screen.queryByText(/not saved yet/)).toBeNull();
  expect(screen.queryByText(/did not answer/)).toBeNull();
});

// The service checks an AI models draft before any save and gives each problem with its place (AiModelsView.test.tsx).
// A save it refuses all the same says why in the review and above the page: the page places nothing by a reason's words.
test("a refused save of AI models shows its reasons in the review and above the page, and the changes stay staged", async () => {
  stub(() => respond({ detail: { reasons: ["tier standard has no candidates", "the router does not parse: x"] } }, 422));
  renderPage();

  fireEvent.click(await screen.findByRole("button", { name: "Remove gpt-6-sol from Standard tasks" }));
  expect(await screen.findByText("1 change not saved yet")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Review and save" }));
  fireEvent.click(await screen.findByRole("button", { name: "Save as version 2" }));

  const refused = await screen.findByTestId("review-refused");
  expect(refused.textContent).toContain("the router does not parse: x");
  expect(refused.textContent).toContain("Your changes are still here");
  // Each reason shows once in the review: no line beside Save, and no alert behind it, says them all again.
  const review = screen.getByRole("dialog", { name: "Save version 2" });
  expect(within(review).getAllByText("the router does not parse: x")).toHaveLength(1);
  expect(within(review).queryByTestId("action-failed")).toBeNull();
  expect(screen.queryByText(/has no candidates; /)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Back to editing" }));
  const top = within((await screen.findByText("Not saved. Fix these problems, then save again.")).closest("[role=alert]") as HTMLElement);
  expect(top.getByText("the router does not parse: x")).toBeTruthy();
  expect(top.getByText("tier standard has no candidates")).toBeTruthy();
  expect(within(screen.getByTestId("place-tier:standard")).queryByText("tier standard has no candidates")).toBeNull();
  expect(screen.getByText("1 change not saved yet")).toBeTruthy();
  // The draft's JSON is where a problem of no field is fixed.
  fireEvent.click(top.getByRole("button", { name: "Edit JSON" }));
  expect(await screen.findByRole("dialog", { name: "AI models: draft for version 2" })).toBeTruthy();
});

test("correcting a refused draft keeps the note and clears the old refusal before retrying", async () => {
  const save = vi.fn()
    .mockResolvedValueOnce(await respond({ detail: { reasons: ["Plan a goal: model 2 is blank. Pick a model or remove that entry."] } }, 422))
    .mockResolvedValueOnce(await respond({ ...VERSION, version: 2 }));
  stub(save);
  renderPage();
  await stageOneChange();
  fireEvent.click(screen.getByRole("button", { name: "Review and save" }));
  fireEvent.change(await screen.findByLabelText("Note"), { target: { value: "Add a fallback" } });
  fireEvent.click(screen.getByRole("button", { name: "Save as version 2" }));
  expect(await screen.findByTestId("review-refused")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Back to editing" }));
  fireEvent.click(screen.getByRole("button", { name: "Add a model to Easy tasks" }));
  fireEvent.click(within(await screen.findByRole("listbox", { name: "Add a model to Easy tasks" })).getByRole("option", { name: /^gpt-6-sol/ }));
  await waitFor(() => expect(screen.queryByText(/model 2 is blank/)).toBeNull());
  fireEvent.click(screen.getByRole("button", { name: "Edit draft JSON" }));
  const editor = await screen.findByRole("dialog", { name: "AI models: draft for version 2" });
  const corrected = JSON.parse((within(editor).getByRole("textbox") as HTMLTextAreaElement).value);
  expect(corrected.router.tiers[0].models).toEqual(["google-gemini:gemini-4-hydrogen", "openai-responses:gpt-6-sol"]);
  fireEvent.click(within(editor).getByRole("button", { name: "Cancel" }));
  fireEvent.click(screen.getByRole("button", { name: "Review and save" }));
  expect((await screen.findByLabelText("Note") as HTMLInputElement).value).toBe("Add a fallback");
  expect(screen.queryByTestId("review-refused")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Save as version 2" }));
  await waitFor(() => expect(screen.queryByTestId("staged-bar")).toBeNull());
  expect(save).toHaveBeenCalledTimes(2);
  expect(corrected.router.on_exhausted).toBe("fail");
  expect(save.mock.calls[1][0]).toEqual({ note: "Add a fallback", document: corrected });
});

test("the JSON editor follows the draft, and Discard returns it to the active version", async () => {
  stub(() => respond({}));
  renderPage();

  fireEvent.click(await screen.findByRole("button", { name: "Edit When every model in a tier has failed" }));
  fireEvent.click(await screen.findByRole("option", { name: "Fail the task", hidden: true }));
  expect(await screen.findByText("1 change not saved yet")).toBeTruthy();

  expect(screen.getByTestId("config-version-line").textContent).toContain("Active: Version 1");
  expect(screen.queryByRole("button", { name: "Edit JSON" })).toBeNull();
  const bar = within(screen.getByTestId("staged-bar"));
  expect(bar.getByText("Version 1 stays active until you save this draft as version 2.")).toBeTruthy();
  fireEvent.click(bar.getByRole("button", { name: "Edit draft JSON" }));
  const json = (await screen.findByLabelText(/JSON/, { selector: "textarea" })) as HTMLTextAreaElement;
  expect(json.value).toContain('"on_exhausted": "fail"');
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

  fireEvent.click(screen.getByRole("button", { name: "Discard" }));
  await waitFor(() => expect(screen.queryByText("1 change not saved yet")).toBeNull());
  expect(screen.getByText("Try the next tier up")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Edit JSON" }));
  expect(await screen.findByRole("dialog", { name: "AI models: copy of active version 1" })).toBeTruthy();
  expect((await screen.findByRole("textbox", { name: "JSON" }) as HTMLTextAreaElement).value).toContain('"on_exhausted": "escalate"');
});

// Version 2 is active and version 1 is older: a save and a rollback each make the next version active. `rollback`
// and `save`, when given, answer the rollback and the save instead.
function stubTwoVersions(rollback?: () => Promise<Response>, save?: () => Promise<Response>) {
  const saved: any[] = [];
  const rolledBack: any[] = [];
  let active: any = { ...VERSION, version: 2, origin: "edit", edited_by: "dave" };
  localStorage.setItem("mh:fold:/config:more-settings", "open");
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/config") {
      return respond({
        source: "db",
        kinds: [{ kind: "ai_models", title: "AI models", description: "Every model.", version: active.version, edited_by: "dave", created_at: VERSION.created_at }],
      });
    }
    if (url === "/v1/config/ai_models" && init?.method === "PUT") {
      if (save) return save();
      const body = JSON.parse(String(init.body));
      saved.push(body);
      active = { ...VERSION, version: active.version + 1, origin: "edit", document: body.document, note: body.note };
      return respond(active);
    }
    if (url === "/v1/config/ai_models/rollback") {
      if (rollback) return rollback();
      rolledBack.push(JSON.parse(String(init?.body)));
      active = { ...VERSION, version: active.version + 1, origin: "rollback", rolled_back_from: 1 };
      return respond(active);
    }
    if (url === "/v1/config/ai_models") return respond(active);
    if (url === "/v1/config/ai_models/versions") return respond({ versions: [active, VERSION] });
    if (url === "/v1/config/profiles") return respond({ ...VERSION, kind: "profiles", document: { profiles: { "pi-lean": {} } } });
    if (url === "/v1/config/catalog") return respond(CATALOG);
    return modelsState(url, init, active.document) ?? respond({ detail: "not stubbed" }, 404);
  });
  return { saved, rolledBack };
}

// Presses Make active on version 1, then Make active in the dialog that asks, and returns that dialog.
async function makeVersion1Active(): Promise<HTMLElement> {
  fireEvent.click(await screen.findByRole("button", { name: "Make active" }));
  const ask = await screen.findByRole("dialog", { name: "Make version 1 active again?" });
  fireEvent.click(within(ask).getByRole("button", { name: "Make active" }));
  return ask;
}

async function stageOneChange() {
  fireEvent.click(await screen.findByRole("button", { name: "Edit When every model in a tier has failed" }));
  fireEvent.click(await screen.findByRole("option", { name: "Fail the task", hidden: true }));
  expect(await screen.findByText("1 change not saved yet")).toBeTruthy();
}

test("making another version active with changes staged asks first, and Discard drops them before the rollback", async () => {
  const { rolledBack } = stubTwoVersions();
  renderPage();
  await stageOneChange();

  await makeVersion1Active();
  const prompt = await screen.findByRole("dialog", { name: "Save your changes?" });
  expect(rolledBack).toHaveLength(0);
  fireEvent.click(within(prompt).getByRole("button", { name: "Discard" }));

  await waitFor(() => expect(rolledBack).toEqual([{ version: 1 }]));
  await waitFor(() => expect(screen.queryByText(/changes? to version/)).toBeNull());
  expect(screen.getByText("Try the next tier up")).toBeTruthy();
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Make version 1 active again?" })).toBeNull());
});

test("Keep editing in the prompt before a rollback makes nothing active, keeps the changes and closes the dialog", async () => {
  const { rolledBack } = stubTwoVersions();
  renderPage();
  await stageOneChange();

  await makeVersion1Active();
  fireEvent.click(within(await screen.findByRole("dialog", { name: "Save your changes?" })).getByRole("button", { name: "Keep editing" }));

  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Make version 1 active again?" })).toBeNull());
  expect(rolledBack).toHaveLength(0);
  expect(screen.getByText("1 change not saved yet")).toBeTruthy();
});

test("Save in the prompt before a rollback opens the review, and the rollback goes ahead only after the reviewed save", async () => {
  const { saved, rolledBack } = stubTwoVersions();
  renderPage();
  await stageOneChange();

  await makeVersion1Active();
  fireEvent.click(within(await screen.findByRole("dialog", { name: "Save your changes?" })).getByRole("button", { name: "Save" }));

  // Closing the review saves nothing and rolls nothing back: the prompt comes back, says nothing was sent, and the
  // changes stay staged.
  fireEvent.click(within(await screen.findByRole("dialog", { name: "Save version 3" })).getByRole("button", { name: "Back to editing" }));
  const prompt = await screen.findByRole("dialog", { name: "Save your changes?" });
  expect((await within(prompt).findByTestId("action-failed")).textContent).toBe("Muxxy sent nothing, so it saved nothing. Keep editing, or press Save again.");
  expect(saved).toHaveLength(0);
  expect(rolledBack).toHaveLength(0);
  expect(screen.getByText("1 change not saved yet")).toBeTruthy();

  fireEvent.click(within(prompt).getByRole("button", { name: "Save" }));
  const review = await screen.findByRole("dialog", { name: "Save version 3" });
  fireEvent.change(within(review).getByLabelText("Note"), { target: { value: "fail, not escalate" } });
  fireEvent.click(within(review).getByRole("button", { name: "Save as version 3" }));

  await waitFor(() => expect(saved).toHaveLength(1));
  expect(saved[0]).toMatchObject({ note: "fail, not escalate", document: { router: { on_exhausted: "fail" } } });
  await waitFor(() => expect(rolledBack).toEqual([{ version: 1 }]));
});

test("closing the review after a save that got no answer tells the prompt Muxxy may have saved, never that it sent nothing", async () => {
  const { rolledBack } = stubTwoVersions(undefined, () => Promise.reject(new TypeError("Failed to fetch")));
  renderPage();
  await stageOneChange();

  await makeVersion1Active();
  fireEvent.click(within(await screen.findByRole("dialog", { name: "Save your changes?" })).getByRole("button", { name: "Save" }));
  const review = await screen.findByRole("dialog", { name: "Save version 3" });
  fireEvent.click(within(review).getByRole("button", { name: "Save as version 3" }));
  expect((await within(review).findByTestId("action-failed")).textContent).toContain(CHECK_FIRST);

  fireEvent.click(within(review).getByRole("button", { name: "Back to editing" }));
  const prompt = await screen.findByRole("dialog", { name: "Save your changes?" });
  const failed = await within(prompt).findByTestId("action-failed");
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(failed.textContent).not.toContain("sent nothing");
  expect(rolledBack).toHaveLength(0);
});

test("saving shows busy in the same frame as the press", async () => {
  let release!: (response: Response) => void;
  const held = new Promise<Response>((resolve) => {
    release = resolve;
  });
  stub(() => held);
  renderPage();

  fireEvent.click(await screen.findByRole("button", { name: "Edit When every model in a tier has failed" }));
  fireEvent.click(await screen.findByRole("option", { name: "Fail the task", hidden: true }));
  fireEvent.click(await screen.findByRole("button", { name: "Review and save" }));
  const save = await screen.findByRole("button", { name: "Save as version 2" });
  fireEvent.click(save);
  expect((save as HTMLButtonElement).disabled).toBe(true);
  expect((screen.getByRole("button", { name: "Back to editing" }) as HTMLButtonElement).disabled).toBe(true);

  release(await respond({ ...VERSION, version: 2 }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Save as version 2" })).toBeNull());
});

test("a refused rollback keeps its dialog open, busy until the answer, then shows the reasons and the next step in it", async () => {
  const reasons = ["the selected version is no longer available", "save the active version first"];
  let release!: () => void;
  const answered = new Promise<void>((resolve) => {
    release = resolve;
  });
  stubTwoVersions(() => answered.then(() => respond({ detail: { reasons } }, 422)));
  renderPage();

  const ask = await makeVersion1Active();
  const confirm = within(ask).getByRole("button", { name: "Make active" }) as HTMLButtonElement;
  expect(confirm.disabled).toBe(true);
  expect((within(ask).getByRole("button", { name: "Keep current" }) as HTMLButtonElement).disabled).toBe(true);

  release();
  const failed = await within(ask).findByTestId("confirm-failed");
  expect(failed.textContent).toContain(reasons[0]);
  expect(failed.textContent).toContain(reasons[1]);
  expect(failed.textContent).toContain("Nothing changed. Try again, or close this and fix what the message names.");
  expect(screen.getByRole("dialog", { name: "Make version 1 active again?" })).toBe(ask);
  // The reasons show in the dialog alone, not again at the top of the panel.
  expect(screen.getAllByText(new RegExp(reasons[0]))).toHaveLength(1);
});

test("a save refused with no reasons says why and what to do next beside Save, and the review stays open", async () => {
  stub(() => respond({ detail: "Only an admin can change the configuration." }, 403));
  renderPage();

  await stageOneChange();
  fireEvent.click(screen.getByRole("button", { name: "Review and save" }));
  fireEvent.click(await screen.findByRole("button", { name: "Save as version 2" }));

  const review = await screen.findByRole("dialog", { name: "Save version 2" });
  const failed = await within(review).findByTestId("action-failed");
  expect(failed.textContent).toContain("Only an admin can change the configuration. Nothing changed.");
  expect(screen.getAllByText(/Only an admin can change the configuration/)).toHaveLength(1);
  expect(screen.getByText("1 change not saved yet")).toBeTruthy();
});

test("a read-only view of the repositories reads neither the App's repositories nor a repo's checks, and shows no error", async () => {
  const asked: string[] = [];
  const repos = { ...VERSION, kind: "repos", document: { repos: { "o/r": { default_checks: ["make test"], deploy_check: "deploy" } } } };
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url === "/v1/config/repos") return respond(repos);
    if (url === "/v1/config/repos/versions") return respond({ versions: [repos] });
    return respond({ detail: "Only an admin can list them." }, 403);
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <AccessProvider value={accessOf({ roles: [] })}>
          <KindPanel summary={{ kind: "repos", title: "Repositories", description: "Repos.", version: 1, edited_by: "seed", created_at: VERSION.created_at }} maxSandboxes={null} />
        </AccessProvider>
      </MemoryRouter>
    </MantineProvider>,
  );

  expect(await screen.findByTestId("read-only")).toBeTruthy();
  expect(screen.getAllByText("deploy").length).toBeGreaterThan(0);
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(asked.filter((url) => url === "/v1/repos/available" || url.endsWith("/checks"))).toEqual([]);
  expect(screen.queryByText(/could not list the GitHub App's repositories/)).toBeNull();
  expect(screen.queryByText(/Only an admin can list them/)).toBeNull();
});

// A user and a Muxxy dev read most kinds (the access table gives each kind its own area): the kind shows as a
// sysadmin sees it, with the badge that says only a sysadmin changes it, and no control that changes it.
test("one who reads a kind sees its values and versions, the badge, and no Save, Make active or Edit JSON", async () => {
  const { saved, rolledBack } = stubTwoVersions();
  render(
    <MantineProvider theme={theme}>
      <AccessProvider value={accessOf({ roles: ["operator"], areas: { ai_models: "read" } })}>
        <MemoryRouter initialEntries={["/config"]}>
          <ConfigPage />
        </MemoryRouter>
      </AccessProvider>
    </MantineProvider>,
  );
  expect(await screen.findByText("thinking medium")).toBeTruthy();
  expect(screen.getByTestId("read-only")).toBeTruthy();
  expect(await screen.findByText("v1")).toBeTruthy();
  expect(screen.getAllByRole("button", { name: "View" }).length).toBeGreaterThan(0);
  for (const name of ["Make active", "Edit JSON", "Save"]) expect(screen.queryByRole("button", { name }), name).toBeNull();
  expect(screen.queryAllByRole("button", { name: /^Edit / })).toHaveLength(0);
  expect(saved).toEqual([]);
  expect(rolledBack).toEqual([]);
});

// Whoever changes the kind is drawn every control, as before.
test("one who changes a kind is drawn Make active and Edit JSON, and no badge", async () => {
  stubTwoVersions();
  render(
    <MantineProvider theme={theme}>
      <AccessProvider value={accessOf({ roles: ["operator", "admin"], areas: { ai_models: "change" } })}>
        <MemoryRouter initialEntries={["/config"]}>
          <ConfigPage />
        </MemoryRouter>
      </AccessProvider>
    </MantineProvider>,
  );
  expect(await screen.findByRole("button", { name: "Make active" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Edit JSON" })).toBeTruthy();
  expect(screen.queryByTestId("read-only")).toBeNull();
});

test("a refused save shows a profile field's reason beside that field, not under the profile name", async () => {
  stub(() => respond({ detail: { reasons: ["pi-lean: resources.memory_gb must be a positive number", "pi-lean: a reason about the whole profile"] } }, 422));
  renderPage();

  fireEvent.click(await screen.findByRole("tab", { name: /Harness profiles/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Edit vCPU of pi-lean" }));
  const cpu = screen.getByLabelText("vCPU of pi-lean");
  fireEvent.change(cpu, { target: { value: "2" } });
  fireEvent.keyDown(cpu, { key: "Enter" });
  expect(await screen.findByText("1 change not saved yet")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Review and save" }));
  fireEvent.click(await screen.findByRole("button", { name: "Save as version 2" }));

  // The review says why it was refused; behind it the reason sits beside the value it is about.
  await screen.findByTestId("review-refused");
  const row = within(screen.getByTestId("profile-pi-lean"));
  const reason = row.getByText("pi-lean: resources.memory_gb must be a positive number");
  const cells = within(screen.getByTestId("profile-pi-lean")).getAllByRole("cell");
  // Profile, Tools, Skills, Limits, Resources: the reason sits in the Resources cell.
  expect(cells[4].contains(reason)).toBe(true);
  expect(cells[0].contains(reason)).toBe(false);
  expect(within(cells[0]).getByText("pi-lean: a reason about the whole profile")).toBeTruthy();
  expect(screen.getByText("1 change not saved yet")).toBeTruthy();
});

test("a profile is added and removed from the table, each staged", async () => {
  stub(() => respond({}));
  renderPage();

  fireEvent.click(await screen.findByRole("tab", { name: /Harness profiles/ }));
  fireEvent.change(await screen.findByLabelText("New profile name"), { target: { value: "pi-fast" } });
  fireEvent.click(screen.getByRole("button", { name: "Add profile" }));
  expect(await screen.findByTestId("profile-pi-fast")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Remove profile pi-careful" }));

  expect(await screen.findByText("2 changes not saved yet")).toBeTruthy();
  expect(screen.queryByTestId("profile-pi-careful")).toBeNull();
});

test("a tier's name edits in place, and a rename carries the default tier with it as one change", async () => {
  stub(() => respond({}));
  renderPage();

  fireEvent.click(await screen.findByRole("button", { name: "Edit Name of tier 2" }));
  const name = screen.getByLabelText("Name of tier 2");
  fireEvent.change(name, { target: { value: "usual" } });
  fireEvent.keyDown(name, { key: "Enter" });

  expect(await screen.findByText("2 changes not saved yet")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Edit draft JSON" }));
  const json = (await screen.findByLabelText(/JSON/, { selector: "textarea" })) as HTMLTextAreaElement;
  expect(JSON.parse(json.value)).toMatchObject({ router: { default_tier: "usual", tiers: [{ name: "easy" }, { name: "usual" }] } });
});

test("Edit JSON refuses a document whose shape the view can't show, and stages nothing", async () => {
  stub(() => respond({}));
  renderPage();

  fireEvent.click(await screen.findByRole("button", { name: "Edit JSON" }));
  const json = await screen.findByLabelText(/JSON/, { selector: "textarea" });
  fireEvent.change(json, { target: { value: '{"jobs": {}, "router": {"tiers": "standard", "default_tier": "standard"}}' } });
  fireEvent.click(screen.getByRole("button", { name: "Apply" }));

  expect(await screen.findByText(/Not applied: router.tiers must be a list/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByText(/changes? to version 1/)).toBeNull();
  expect(screen.getByText("Tier 1")).toBeTruthy();
});

test("a tab that is not there opens the first one, never an empty page", async () => {
  stub(() => respond({}));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/config?kind=no_such_tab"]}>
        <ConfigPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findByRole("tab", { name: "AI models" })).getAttribute("aria-selected")).toBe("true");
});

// The Advanced tab, with what GET /v1/config serves for it.
function stubAdvanced(document: Record<string, unknown> = { max_usd_by_size: { small: "10.00" } }) {
  const advanced = { ...VERSION, kind: "advanced", document };
  const policy = { ...VERSION, kind: "task_policy", document: { max_parallel: 4 } };
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/config") {
      return respond({
        source: "db",
        kinds: [
          { kind: "task_policy", title: "Task policy", description: "Limits.", version: 1, edited_by: "seed", created_at: VERSION.created_at },
          { kind: "advanced", title: "Advanced", description: "Settings.", version: 1, edited_by: "seed", created_at: VERSION.created_at },
        ],
        advanced: {
          default_task_usd: { type: "amount", section: "spending", default: "10.00", least: "0.00", above: true, most: "1000.00" },
          default_overage_percent: { type: "percent", section: "spending", default: 10, least: "0", above: false, most: "1000" },
        },
      });
    }
    if (url === "/v1/config/advanced") return respond(advanced);
    if (url === "/v1/config/advanced/versions") return respond({ versions: [advanced] });
    if (url === "/v1/config/task_policy") return respond(policy);
    if (url === "/v1/config/task_policy/versions") return respond({ versions: [policy] });
    return respond({ detail: "not stubbed" }, 404);
  });
}

test("the Advanced tab sits after Task policy, and a link to a setting opens its field", async () => {
  stubAdvanced();
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/config?kind=advanced&field=default_task_usd"]}>
        <ConfigPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findByRole("tab", { name: "Advanced" })).getAttribute("aria-selected")).toBe("true");
  expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["Task policy", "Advanced"]);
  expect(await screen.findByLabelText("Task spend limit with no size")).toBeTruthy();
  expect(screen.getByText("Small: $10.00 per task")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Edit JSON" })).toBeTruthy();
});

test("a reader of the Advanced tab sees the values, the badge, and nothing that changes them", async () => {
  stubAdvanced();
  render(
    <MantineProvider theme={theme}>
      <AccessProvider value={accessOf({ roles: [] })}>
        <MemoryRouter initialEntries={["/config?kind=advanced&field=default_task_usd"]}>
          <ConfigPage />
        </MemoryRouter>
      </AccessProvider>
    </MantineProvider>,
  );
  expect(await screen.findByText("$10.00 per task, the default")).toBeTruthy();
  expect(screen.getByTestId("read-only")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Edit JSON" })).toBeNull();
  expect(screen.queryByRole("button", { name: /^Edit / })).toBeNull();
  expect(screen.queryByLabelText("Task spend limit with no size")).toBeNull();
});

test("the task policy's budget line names Default overage for a new goal from the Advanced settings", async () => {
  stubAdvanced({ default_overage_percent: 20 });
  const { unmount } = render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/config?kind=task_policy"]}>
        <ConfigPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(await screen.findByText(/its allowed overage, which is 20% unless the goal sets another/)).toBeTruthy();
  unmount();
  forget();

  // Left out of the document, it is the default the service serves.
  stubAdvanced({});
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/config?kind=task_policy"]}>
        <ConfigPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(await screen.findByText(/its allowed overage, which is 10% unless the goal sets another/)).toBeTruthy();
});

test("every kind's first version says first version, since Muxxy writes it from a file or from other settings", async () => {
  // The Advanced settings start from the task policy: their first version came from no file of their own, whatever
  // note it was stored with.
  stubAdvanced();
  const seeded = { ...VERSION, kind: "advanced", note: "from the deployment's file", document: { max_usd_by_size: { small: "10.00" } } };
  const fetchAdvanced = globalThis.fetch;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
    url === "/v1/config/advanced" ? respond(seeded) : url === "/v1/config/advanced/versions" ? respond({ versions: [seeded] }) : fetchAdvanced(url, init),
  );
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/config?kind=advanced"]}>
        <ConfigPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  await waitFor(() => expect(screen.getByTestId("config-version-line").textContent).toContain("Version 1 · first version"));
  expect(await screen.findAllByText("first version")).toHaveLength(1);
  expect(screen.queryByText(/deployment's file/)).toBeNull();
});

// Every kind GET /v1/config lists, in its order: the order a goal runs. Repositories and Router tiers have no tab.
const ALL_KINDS: [string, string][] = [
  ["trackers", "Issue trackers"],
  ["repos", "Repositories"],
  ["planning", "Planning"],
  ["task_policy", "Task policy"],
  ["tiers", "Router tiers"],
  ["ai_models", "AI models"],
  ["profiles", "Harness profiles"],
  ["skills", "Skills"],
  ["system_health", "System health"],
  ["trust", "Trust"],
  ["machine_prices", "Machine prices"],
  ["other_harnesses", "Other harnesses"],
  ["advanced", "Advanced"],
];
const TAB_TITLES = ["Issue trackers", "Planning", "Task policy", "AI models", "Harness profiles", "Skills", "System health", "Trust", "Machine prices", "Other harnesses", "Advanced"];

// The list of kinds alone: each tab's own reads are not served, so its panel shows why, which these tests ignore.
function stubAllKinds() {
  vi.stubGlobal("fetch", (url: string) =>
    url === "/v1/config"
      ? respond({ source: "db", kinds: ALL_KINDS.map(([kind, title]) => ({ kind, title, description: title, version: 1, edited_by: "seed", created_at: VERSION.created_at })) })
      : respond({ detail: "not stubbed" }, 404),
  );
}

// What the address reads, and a Back button, as the browser has them.
function Address() {
  const location = useLocation();
  const navigate = useNavigate();
  return (
    <>
      <span data-testid="address">{location.search}</span>
      <button onClick={() => navigate(-1)}>Browser back</button>
    </>
  );
}

function renderAt(address: string) {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[address]}>
        <ConfigPage />
        <Address />
      </MemoryRouter>
    </MantineProvider>,
  );
}

async function selected(): Promise<string> {
  await screen.findAllByRole("tab");
  return screen.getAllByRole("tab").find((tab) => tab.getAttribute("aria-selected") === "true")?.textContent ?? "";
}

test("with nothing kept, /config opens on Issue trackers, and the tabs follow the order a goal runs", async () => {
  stubAllKinds();
  renderAt("/config");
  expect(await selected()).toBe("Issue trackers");
  expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual(TAB_TITLES);
  expect(screen.getByTestId("address").textContent).toBe("?kind=trackers");
});

test("after you open Planning, a new visit to /config opens Planning at its own address", async () => {
  stubAllKinds();
  const { unmount } = renderAt("/config");
  fireEvent.click(await screen.findByRole("tab", { name: "Planning" }));
  await waitFor(async () => expect(await selected()).toBe("Planning"));
  unmount();
  forget();

  stubAllKinds();
  renderAt("/config");
  await waitFor(() => expect(screen.getByTestId("address").textContent).toBe("?kind=planning"));
  expect(await selected()).toBe("Planning");
});

test("a link to a setting opens its own tab over the kept one, and the browser keeps that tab after", async () => {
  localStorage.setItem(KEPT_TAB, "planning");
  stubAllKinds();
  renderAt("/config?kind=advanced&field=default_task_usd");
  expect(await selected()).toBe("Advanced");
  await waitFor(() => expect(localStorage.getItem(KEPT_TAB)).toBe("advanced"));
});

test("a kept tab the page does not offer opens Issue trackers", async () => {
  // Repositories has no tab here: its address goes to the Repos page, which a kept tab never does.
  for (const kept of ["no_such_tab", "repos"]) {
    localStorage.setItem(KEPT_TAB, kept);
    stubAllKinds();
    const { unmount } = renderAt("/config");
    expect(await selected()).toBe("Issue trackers");
    expect(screen.getByTestId("address").textContent).toBe("?kind=trackers");
    unmount();
    forget();
  }
});

test("the old address of the router tiers keeps AI models", async () => {
  stubAllKinds();
  renderAt("/config?kind=tiers");
  expect(await selected()).toBe("AI models");
  await waitFor(() => expect(localStorage.getItem(KEPT_TAB)).toBe("ai_models"));
});

test("Back after clicking a second tab shows the first", async () => {
  stubAllKinds();
  renderAt("/config");
  expect(await selected()).toBe("Issue trackers");
  fireEvent.click(screen.getByRole("tab", { name: "Planning" }));
  await waitFor(async () => expect(await selected()).toBe("Planning"));
  fireEvent.click(screen.getByRole("button", { name: "Browser back" }));
  await waitFor(() => expect(screen.getByTestId("address").textContent).toBe("?kind=trackers"));
  expect(await selected()).toBe("Issue trackers");
});

test("a browser that blocks storage opens Issue trackers, with no error", async () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new Error("storage is blocked");
  });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("storage is blocked");
  });
  stubAllKinds();
  renderAt("/config");
  expect(await selected()).toBe("Issue trackers");
  fireEvent.click(screen.getByRole("tab", { name: "Planning" }));
  await waitFor(async () => expect(await selected()).toBe("Planning"));
});
