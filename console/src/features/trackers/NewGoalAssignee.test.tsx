import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { AccountChoice } from "../settings/TrackerDefaults";
import { NewGoalAssignee } from "./NewGoalAssignee";

afterEach(() => vi.unstubAllGlobals());

const ME = { value: "acc-me", label: "Pat Lee (pat@example.com)" };
const ANA = { value: "acc-ana", label: "Ana Ray" };

// answers: what each project's list answers.
function serve(answers: Record<string, unknown>) {
  vi.stubGlobal("fetch", (url: string) => {
    const project = new URL(url, "http://x").searchParams.get("project") ?? "";
    return Promise.resolve(new Response(JSON.stringify(answers[project]), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
}

const wrap = (ui: React.ReactNode) => render(<MantineProvider theme={theme}><MemoryRouter>{ui}</MemoryRouter></MantineProvider>);

// The field in a form that can change its project, which shows the value that would be saved.
function Form({ start = "" }: { start?: string }) {
  const [value, setValue] = useState(start);
  const [project, setProject] = useState("AAA");
  return (
    <>
      <NewGoalAssignee scheme="jira" title="Jira" label="Assignee" help="" value={value} onChange={setValue} scope={{ project }} />
      <button onClick={() => { setProject("BBB"); setValue(""); }}>Other project</button>
      <p data-testid="saved">{value}</p>
    </>
  );
}
const saved = () => screen.getByTestId("saved").textContent;
const field = () => screen.getAllByLabelText("Assignee").find((el) => el.tagName === "INPUT")!;

test("it starts as the signed-in user, and someone else can be picked", async () => {
  serve({ AAA: { choices: [ANA, ME], mine: "acc-me", suggested: "acc-me" } });
  wrap(<Form />);
  await waitFor(() => expect(saved()).toBe("acc-me"));
  fireEvent.click(field());
  fireEvent.click(await screen.findByText("Ana Ray"));
  expect(saved()).toBe("acc-ana");
});

test("someone already chosen for the goal is kept", async () => {
  serve({ AAA: { choices: [ANA, ME], mine: "acc-me" } });
  wrap(<Form start="acc-ana" />);
  expect(await screen.findByDisplayValue("Ana Ray")).toBeTruthy();
  expect(saved()).toBe("acc-ana");
});

test("a project that cannot assign the user leaves it empty and says why", async () => {
  serve({ AAA: { choices: [ANA, ME], mine: "acc-me" }, BBB: { choices: [ANA], mine: "acc-me" } });
  wrap(<Form />);
  await waitFor(() => expect(saved()).toBe("acc-me"));
  fireEvent.click(screen.getByText("Other project"));
  expect((await screen.findByTestId("assignee-not-listed")).textContent).toContain("This is empty because Jira can't assign you issues in BBB.");
  expect(saved()).toBe("");
});

test("with no account saved it guesses nobody, not even the person with their email, and links to Settings", async () => {
  serve({ AAA: { choices: [ANA, ME], mine: "", suggested: "acc-me" } });
  wrap(<Form />);
  await screen.findByTestId("assignee-not-set");
  expect(screen.getByRole("link", { name: "Choose your Jira account" }).getAttribute("href")).toBe("/settings");
  expect(saved()).toBe("");
});

test("Settings suggests the person with the user's email, and saves them only when they press the button", async () => {
  serve({ AAA: { choices: [ANA, ME], mine: "", suggested: "acc-me" } });
  const commit = vi.fn(() => Promise.resolve(null));
  wrap(<AccountChoice scheme="jira" title="Jira" project="AAA" value={null} onCommit={commit} />);
  expect((await screen.findByTestId("account-suggested-jira")).textContent).toContain("Pat Lee (pat@example.com)");
  expect(commit).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Use this account" }));
  expect(commit).toHaveBeenCalledWith("acc-me", expect.any(Function));
});

test("Settings suggests no one once an account is saved, or when no one has the user's email", async () => {
  serve({ AAA: { choices: [ANA, ME], mine: "acc-ana", suggested: "acc-me" } });
  const { unmount } = wrap(<AccountChoice scheme="jira" title="Jira" project="AAA" value="acc-ana" onCommit={() => Promise.resolve(null)} />);
  expect(await screen.findByText("Ana Ray")).toBeTruthy();
  expect(screen.queryByTestId("account-suggested-jira")).toBeNull();
  unmount();
  serve({ AAA: { choices: [ANA], mine: "", suggested: "" } });
  wrap(<AccountChoice scheme="jira" title="Jira" project="AAA" value={null} onCommit={() => Promise.resolve(null)} />);
  expect(await screen.findByText("Not chosen")).toBeTruthy();
  expect(screen.queryByTestId("account-suggested-jira")).toBeNull();
});
