import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { useState } from "react";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { SpecField, type GoalSpec } from "./SpecField";

afterEach(() => vi.unstubAllGlobals());

const respond = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

// The panel as the New goal page holds it: the specification and the goal's parent kept by the page.
function Held(props: { repos?: string[]; tracker?: string; project?: string; parentAsked?: boolean; seen: { spec: GoalSpec | null; parent: string } }) {
  const [spec, setSpec] = useState<GoalSpec | null>(null);
  const [parent, setParent] = useState("");
  props.seen.spec = spec;
  props.seen.parent = parent;
  return (
    <SpecField
      value={spec}
      onChange={setSpec}
      repos={props.repos ?? ["o/a"]}
      tracker={props.tracker ?? "github"}
      project={props.project}
      asksProject={props.tracker === "jira"}
      parentAsked={props.parentAsked}
      parent={parent}
      onParent={setParent}
    />
  );
}

function show(props: Omit<Parameters<typeof Held>[0], "seen">, answers: (url: string) => Promise<Response> | undefined) {
  const asked: string[] = [];
  const seen = { spec: null as GoalSpec | null, parent: "" };
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    return answers(url) ?? respond({ detail: "not stubbed" }, 404);
  });
  render(<MantineProvider theme={theme}><Held {...props} seen={seen} /></MantineProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Review, improve, plan, and build from a document" }));
  return { asked, seen };
}

test("a file in the goal's repo is the first way offered: picked from the repo's documents and read", async () => {
  const { asked, seen } = show({}, (url) => {
    if (url === "/v1/repos/o/a/spec-files") return respond({ files: [{ path: "docs/exports-prd.md" }, { path: "README.md" }], complete: true });
    if (url === "/v1/repos/o/a/spec-files/text?path=docs%2Fexports-prd.md") return respond({ path: "docs/exports-prd.md", name: "exports-prd.md", text: "# Exports\n" });
    return undefined;
  });
  expect((screen.getByRole("radio", { name: "A file in the repo" }) as HTMLInputElement).checked).toBe(true);

  fireEvent.click(await screen.findByRole("option", { name: "docs/exports-prd.md", hidden: true }));

  expect((await screen.findByTestId("spec-loaded")).textContent).toContain("docs/exports-prd.md, 10 characters.");
  expect(seen.spec).toEqual({ name: "docs/exports-prd.md", text: "# Exports\n", source: "file", repo: "o/a" });
  expect(asked).toContain("/v1/repos/o/a/spec-files");
});

test("when the repo's files cannot be listed, the reason is said and the path is typed", async () => {
  const { seen } = show({}, (url) => {
    if (url === "/v1/repos/o/a/spec-files") return respond({ detail: "file list of o/a could not be read from GitHub. Try again in a minute" }, 502);
    if (url.startsWith("/v1/repos/o/a/spec-files/text?path=docs%2Fa.md")) return respond({ path: "docs/a.md", name: "a.md", text: "Build it." });
    return undefined;
  });

  expect(await screen.findByText(/could not be listed, so type the file's path exactly: .*Try again in a minute/)).toBeTruthy();
  const typed = screen.getByRole("textbox", { name: "File in the repo" });
  fireEvent.change(typed, { target: { value: "docs/a.md" } });
  fireEvent.blur(typed);

  await waitFor(() => expect(seen.spec).toEqual({ name: "docs/a.md", text: "Build it.", source: "file", repo: "o/a" }));
});

test("a picked file says it is being read, a file that cannot be read says why, and picking it again reads it again", async () => {
  let readable = false;
  let release: () => void = () => undefined;
  const held = new Promise<void>((done) => (release = done));
  const { asked, seen } = show({}, (url) => {
    if (url === "/v1/repos/o/a/spec-files") return respond({ files: [{ path: "docs/a.md" }], complete: true });
    if (!url.startsWith("/v1/repos/o/a/spec-files/text")) return undefined;
    return readable ? held.then(() => respond({ path: "docs/a.md", name: "a.md", text: "Build it." })) : respond({ detail: "docs/a.md is not in o/a" }, 404);
  });

  fireEvent.click(await screen.findByRole("option", { name: "docs/a.md", hidden: true }));
  expect((await screen.findByRole("alert")).textContent).toContain("Could not read docs/a.md: docs/a.md is not in o/a.");
  expect(seen.spec).toBeNull();

  readable = true;
  fireEvent.click(screen.getByRole("option", { name: "docs/a.md", hidden: true }));
  expect(await screen.findByText("Reading docs/a.md.")).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
  release();
  await waitFor(() => expect(seen.spec).toEqual({ name: "docs/a.md", text: "Build it.", source: "file", repo: "o/a" }));
  expect(screen.queryByText("Reading docs/a.md.")).toBeNull();
  expect(asked.filter((url) => url.includes("/spec-files/text"))).toHaveLength(2);
});

test("with no repository chosen, the panel says to choose one first", () => {
  show({ repos: [] }, () => undefined);
  expect(screen.getByTestId("spec-needs-repo").textContent).toContain("Choose the goal's repository first");
});

test("an epic is picked in the panel from the tracker's list: it is the specification and the tasks' parent", async () => {
  const { asked, seen } = show({ tracker: "jira", project: "VL", parentAsked: true }, (url) => {
    if (url.startsWith("/v1/trackers/jira/choices/parent")) return respond({ choices: [{ value: "jira:VL-7", label: "VL-7 Data export" }] });
    if (url === "/v1/repos/o/a/spec-files") return respond({ files: [], complete: true });
    return undefined;
  });

  fireEvent.click(screen.getByRole("radio", { name: "An epic or issue" }));
  expect(screen.getByText("Its description is the document, and the plan's tasks go under it.")).toBeTruthy();
  fireEvent.click(await screen.findByRole("option", { name: "VL-7 Data export", hidden: true }));

  await waitFor(() => expect(seen.spec).toEqual({ ref: "jira:VL-7", source: "issue" }));
  expect(seen.parent).toBe("jira:VL-7");
  expect(asked.some((url) => url.includes("project=VL"))).toBe(true);

  // It can hold the goal's tasks without being what the goal is planned from.
  fireEvent.click(screen.getByRole("checkbox", { name: "Plan the goal from its description" }));
  await waitFor(() => expect(seen.spec).toBeNull());
  expect(seen.parent).toBe("jira:VL-7");

  // Another source lets go of it.
  fireEvent.click(screen.getByRole("radio", { name: "Upload a file" }));
  await waitFor(() => expect(seen.parent).toBe(""));
});

test("documentTitle names Review and Improve for a Plan stop and a Build stop", async () => {
  const { documentTitle } = await import("./SpecField");
  expect(documentTitle("plan")).toBe("Review, improve, and plan from a document");
  expect(documentTitle(null)).toBe("Review, improve, plan, and build from a document");
});

test.each([
  ["spec", "review", undefined, "Review a document"],
  ["spec", "improve", undefined, "Review and improve a document"],
  ["spec", "plan", ["plan", "build"], "Plan from a document"],
  ["spec", "build", ["plan", "build"], "Plan and build from a document"],
  ["pull_request", "comment", undefined, "Review a pull request"],
  ["pull_request", "build", undefined, "Review and fix a pull request"],
  ["pull_request", "merge", undefined, "Review, fix, and merge a pull request"],
  ["watch", "build", undefined, "Watch a label"],
  ["self_healing", "build", undefined, "Self-healing system"],
  ["issues", "plan", undefined, "Plan existing issues"],
  ["issues", "build", undefined, "Plan and build existing issues"],
  ["describe", "plan", undefined, "Plan from a description"],
  ["describe", "build", undefined, "Plan and build from a description"],
])("goalTypeTitle for %s stopping after %s", async (type, stop, stages, title) => {
  const { goalTypeTitle } = await import("./SpecField");
  expect(goalTypeTitle(type, stop as never, stages as never)).toBe(title);
});
