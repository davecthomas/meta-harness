// Created by Muxxy in run t-8b5ab10ef1e8:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { cleanup, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { expect, test } from "vitest";
import { AccessProvider, accessOf, Holds, type Shown } from "../access";
import type { Goal, Task } from "../api";
import { theme } from "../theme";
import { PageHeader } from "./ui";

const goal = (extra: Partial<Goal> = {}) => ({ id: "g-1", owner: "ana@example.com", owner_name: "Ana", created_by: "ana@example.com", ...extra }) as Goal;
const task = (access: string, extra: object = {}) => ({ id: "t-1", goal_id: "g-1", access, ...extra }) as unknown as Task;

function show(shown: Shown, areas: Record<string, "read" | "change"> = {}) {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <AccessProvider value={accessOf({ areas })}>
          <Holds {...shown}><PageHeader title="A page" /></Holds>
        </AccessProvider>
      </MemoryRouter>
    </MantineProvider>,
  );
}

const label = () => screen.queryByTestId("read-only")?.textContent;

test("a reader of an area is told only an admin changes it", () => {
  show({ area: "invites" }, { invites: "read" });
  expect(label()).toBe("Read only. Only an admin can change this");
});

test("whoever changes the area sees no label", () => {
  show({ area: "invites" }, { invites: "change" });
  expect(label()).toBeUndefined();
});

test("a system goal says an admin, another person's goal says its owner", () => {
  show({ goal: goal({ audience: "sysadmin", access: "read" }) });
  expect(label()).toBe("Read only. Only an admin can change this");
});

test("another person's goal names its owner", () => {
  show({ goal: goal({ access: "read" }) });
  expect(label()).toBe("Read only. Only its owner, Ana, can change this");
});

test("a task says what its goal says, and says nothing until the goal is read", () => {
  show({ task: task("read"), goal: goal({ access: "read" }) });
  expect(label()).toBe("Read only. Only its owner, Ana, can change this");
});

test("a task of a system goal says an admin", () => {
  show({ task: task("read"), goal: goal({ audience: "sysadmin" }) });
  expect(label()).toBe("Read only. Only an admin can change this");
});

test.each([
  ["a change that waits for them", { approval: { presses: ["merge"] } }],
  ["a workflow change to push", { standing: { moves: ["approve_workflow_change"] } }],
])("a task is not read only to whoever may approve %s, and is once there is nothing to approve", (_what, extra) => {
  show({ task: task("approve", extra), goal: goal({ access: "approve" }) });
  expect(label()).toBeUndefined();
  cleanup();
  show({ task: task("approve", { approval: { presses: [] }, standing: { moves: [] } }), goal: goal({ access: "approve" }) });
  expect(label()).toBe("Read only. Only its owner, Ana, can change this");
});

test("a task whose goal is not read yet shows no label", () => {
  show({ task: task("read") });
  expect(label()).toBeUndefined();
});

test("a part held by level only, such as a row of a list, shows no label", () => {
  show({ level: "read" });
  expect(label()).toBeUndefined();
});

test("a task or goal the viewer changes shows no label", () => {
  show({ task: task("change"), goal: goal() });
  expect(label()).toBeUndefined();
});
