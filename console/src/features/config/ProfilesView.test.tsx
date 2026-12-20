import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { PROFILE_HEAD, ProfilesView } from "./ProfilesView";
import { theme } from "../../theme";

// A profile's image is picked from the harness images the deployment builds (GET /v1/config/images): the one
// image `make images` builds.

const IMAGES = {
  images: [{ name: "harness-pi:dev", directory: "images/harness-pi", default: true }],
  default: "harness-pi:dev",
};

// The tools a profile may name, as the service lists them (GET /v1/config/tools).
const TOOLS = { tools: ["bash", "blocked", "needs_work", "read", "submit_review"] };

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const PROGRAMS = { image: "harness-pi:dev", programs: ["cat", "cd", "git", "ls", "python3", "rg"] };

test("a read-only view reads no image's programs and no tools, which only an edit picks from", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    return url === "/v1/config/images" ? respond(IMAGES) : respond({ detail: "not stubbed" }, 404);
  });
  const document = { profiles: { "pi-lean": { tools: ["read"], max_turns: 80, max_minutes: 45, image: null, bash_allow: ["git"] } } };
  render(
    <MantineProvider theme={theme}>
      <ProfilesView staging={{ document, original: document, stage: () => undefined, reasons: () => [], readOnly: true }} />
    </MantineProvider>,
  );

  expect(await screen.findByText("default (harness-pi:dev)")).toBeTruthy();
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(asked.filter((url) => url.startsWith("/v1/config/images/programs") || url === "/v1/config/tools")).toEqual([]);
  expect(screen.queryByText(/programs of/)).toBeNull();
});

function show(
  images: () => Promise<Response>,
  profile: Record<string, any> = { tools: ["read"], max_turns: 80, max_minutes: 45, image: null },
  programs: (url: string) => Promise<Response> = () => respond(PROGRAMS),
) {
  vi.stubGlobal("fetch", (url: string) =>
    url === "/v1/config/images"
      ? images()
      : url.startsWith("/v1/config/images/programs")
        ? programs(url)
        : url === "/v1/config/tools"
          ? respond(TOOLS)
          : respond({ detail: "not stubbed" }, 404),
  );
  const document = { profiles: { "pi-lean": profile } };
  const staged: [unknown[], any][] = [];
  render(
    <MantineProvider theme={theme}>
      <ProfilesView staging={{ document, original: document, stage: (path, value) => staged.push([path, value]), reasons: () => [] }} />
    </MantineProvider>,
  );
  return staged;
}

function open() {
  fireEvent.click(screen.getByRole("button", { name: "Edit Image of pi-lean" }));
  return screen.getByRole("combobox", { name: "Image of pi-lean" });
}

test("the images the deployment builds are offered, and an empty image is the default", async () => {
  const staged = show(() => respond(IMAGES));
  expect(await screen.findByText("default (harness-pi:dev)")).toBeTruthy();
  const input = open();
  expect(input.getAttribute("placeholder")).toBe("Pick an image");
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value: "harness" } });
  expect(await screen.findByRole("option", { name: "harness-pi:dev" })).toBeTruthy();
  fireEvent.change(input, { target: { value: "HARNESS-PI:dev" } });
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(staged).toEqual([[["profiles", "pi-lean", "image"], "harness-pi:dev"]]));
});

test("an image the deployment does not build is refused, and a saved one is marked", async () => {
  const staged = show(() => respond(IMAGES), { tools: ["read"], max_turns: 80, max_minutes: 45, image: "harness-gone:dev" });
  expect((await screen.findByTestId("image-unknown-pi-lean")).textContent).toBe("The deployment has no image named harness-gone:dev");
  const input = open();
  fireEvent.change(input, { target: { value: "harness-typo:dev" } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(await screen.findByText(/The deployment has no image named harness-typo:dev: pick one from the list/)).toBeTruthy();
  expect(staged).toEqual([]);
});

test("when the images cannot be listed the field says why and still takes a typed image", async () => {
  const staged = show(() => respond({ detail: "the harness image's build directory /opt/meta-harness/images/harness-pi has no Dockerfile" }, 422));
  expect(await screen.findByText(/The harness images could not be listed, so type each exactly: the harness image's build directory/)).toBeTruthy();
  const input = open();
  expect(input.getAttribute("placeholder")).toBe("Type its name");
  fireEvent.change(input, { target: { value: " harness-mine:dev " } });
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(staged).toEqual([[["profiles", "pi-lean", "image"], "harness-mine:dev"]]));
});

test("the tools offered are the ones the service lists, the ones that end a run included", async () => {
  const staged = show(() => respond(IMAGES));
  fireEvent.click(screen.getByRole("button", { name: "Edit Tools of pi-lean" }));
  const input = screen.getAllByLabelText("Tools of pi-lean", { selector: "input" })[0];
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value: "need" } });
  expect(await screen.findByRole("option", { name: "needs_work", hidden: true })).toBeTruthy();
  add(input, "blocked");
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(staged).toEqual([[["profiles", "pi-lean", "tools"], ["read", "blocked"]]]));
});

// The bash allowlist is picked from the programs the profile's image has (GET /v1/config/images/programs).

const LEAN = { tools: ["bash"], max_turns: 80, max_minutes: 45, image: null };

function openAllowlist() {
  fireEvent.click(screen.getByRole("button", { name: "Edit Bash allowlist of pi-lean" }));
  return screen.getAllByLabelText("Bash allowlist of pi-lean", { selector: "input" })[0];
}

function add(input: HTMLElement, name: string) {
  fireEvent.change(input, { target: { value: name } });
  fireEvent.keyDown(input, { key: "Enter" });
}

test("the programs of the profile's image are offered, and the picked ones are staged", async () => {
  const asked: string[] = [];
  const staged = show(() => respond(IMAGES), { ...LEAN, image: "harness-pi:dev" }, (url) => {
    asked.push(url);
    return respond(PROGRAMS);
  });
  const input = openAllowlist();
  await waitFor(() => expect(input.getAttribute("placeholder")).toBe("Pick or type a program, Enter to add; Enter again to save"));
  expect(asked).toEqual(["/v1/config/images/programs?image=harness-pi%3Adev"]);
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value: "py" } });
  expect(await screen.findByRole("option", { name: "python3", hidden: true })).toBeTruthy();
  expect(screen.queryByRole("option", { name: "git", hidden: true })).toBeNull();
  add(input, "GIT");
  add(input, "ls");
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(staged).toEqual([[["profiles", "pi-lean", "bash_allow"], ["git", "ls"]]]));
});

test("a program the image lacks is kept and takes no warning: a repo installs tools of its own", async () => {
  const staged = show(() => respond(IMAGES), { ...LEAN, bash_allow: ["git", "pytest"] });
  const input = openAllowlist();
  await waitFor(() => expect(input.getAttribute("placeholder")).toBe("Pick or type a program, Enter to add; Enter again to save"));
  expect(screen.queryByTestId("bash-unknown-pi-lean")).toBeNull();
  add(input, "ruff");
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(staged).toEqual([[["profiles", "pi-lean", "bash_allow"], ["git", "pytest", "ruff"]]]));
});

test("when the programs cannot be listed the field says why and still takes typed names", async () => {
  const staged = show(() => respond(IMAGES), LEAN, () =>
    respond({ detail: "the harness image harness-pi:dev is not built on this machine yet: No such image" }, 422),
  );
  expect(
    await screen.findByText(/The programs of the default image could not be listed, so type each exactly: the harness image harness-pi:dev is not built/),
  ).toBeTruthy();
  const input = openAllowlist();
  expect(input.getAttribute("placeholder")).toBe("Type each program's exact name");
  add(input, "kubectl");
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(staged).toEqual([[["profiles", "pi-lean", "bash_allow"], ["kubectl"]]]));
});

test("every column name has an info tip with text", async () => {
  show(() => respond(IMAGES));
  expect(screen.getAllByRole("columnheader").length).toBe(PROFILE_HEAD.length);
  for (const [label, info] of PROFILE_HEAD.filter(([name]) => name)) {
    expect(info.trim().length).toBeGreaterThan(0);
    const tip = screen.getByRole("button", { name: "What " + label + " is" });
    fireEvent.mouseEnter(tip);
    expect(await screen.findByText(info)).toBeTruthy();
    fireEvent.mouseLeave(tip);
  }
});

// Database beside a profile's runs: on stores ["postgres"], off stores [], and as the deployment leaves `services` out,
// so Database beside every run on Advanced decides (sandbox.services_for).
function showDatabase(profile: Record<string, any>, sandboxServices: boolean | null = true) {
  vi.stubGlobal("fetch", (url: string) => (url === "/v1/config/images" ? respond(IMAGES) : url === "/v1/config/tools" ? respond(TOOLS) : respond(PROGRAMS)));
  const document = { profiles: { "pi-lean": { tools: ["read"], max_turns: 80, max_minutes: 45, ...profile } } };
  const staged: [unknown[], any][] = [];
  render(
    <MantineProvider theme={theme}>
      <ProfilesView staging={{ document, original: document, stage: (path, value) => staged.push([path, value]), reasons: () => [] }} sandboxServices={sandboxServices} />
    </MantineProvider>,
  );
  return staged;
}

async function pick(name: string) {
  fireEvent.click(screen.getByRole("button", { name: "Edit Database of pi-lean" }));
  fireEvent.click(await screen.findByRole("option", { name, hidden: true }));
}

test("a profile's database is on, off, or as the deployment, which names what the deployment gives", async () => {
  const staged = showDatabase({});
  expect(screen.getByText("As the deployment (on)")).toBeTruthy();
  await pick("Off");
  await waitFor(() => expect(staged).toEqual([[["profiles", "pi-lean", "services"], []]]));
  cleanup();

  const on = showDatabase({ services: [] }, false);
  expect(screen.getByText("Off")).toBeTruthy();
  await pick("On");
  await waitFor(() => expect(on).toEqual([[["profiles", "pi-lean", "services"], ["postgres"]]]));
  cleanup();

  const back = showDatabase({ services: ["postgres"] }, false);
  expect(screen.getByText("On")).toBeTruthy();
  await pick("As the deployment (off)");
  await waitFor(() => expect(back).toEqual([[["profiles", "pi-lean", "services"], undefined]]));
});
