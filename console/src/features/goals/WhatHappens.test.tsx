// Created by the meta-harness in run t-a25650f6ffbe:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { WhatHappens } from "./WhatHappens";
import type { ChangePreview } from "./api";
import { theme } from "../../theme";

afterEach(cleanup);

const BASE: ChangePreview = { removed: ["o/a"], added: [], running: [], not_started: [], plan: "none", why: null, planning_usd: "1.00", refused: [] };
const task = (status: string, id = "t-1") => ({ task_id: id, title: "T", repo: "o/a", status, pr_url: null });
const issue = (n: number, created: boolean) => ({ ref: `o/a#${n}`, title: "I", repo: "o/a", created });

function show(preview: Partial<ChangePreview>, over: { autonomy?: "yolo" | "standard"; reposChanged?: boolean; onRunning?: () => void } = {}) {
  render(
    <MantineProvider theme={theme}>
      <WhatHappens
        preview={{ ...BASE, ...preview }}
        reposChanged={over.reposChanged ?? true}
        repos={["o/b"]}
        autonomy={over.autonomy ?? "standard"}
        tracker="GitHub Issues"
        running={null}
        onRunning={over.onRunning ?? vi.fn()}
        close
        onClose={vi.fn()}
      />
    </MantineProvider>,
  );
}

test("shows the running tasks, the issues not started and the plan, with neither choice picked", () => {
  show({ running: [task("running"), task("ready", "t-2")], not_started: [issue(1, true), issue(2, true), issue(3, false)], plan: "now" });
  expect(screen.getByText("2 tasks are running in o/a.")).toBeTruthy();
  expect((screen.getByRole("radio", { name: "Cancel them and close their pull requests" }) as HTMLInputElement).checked).toBe(false);
  expect((screen.getByRole("radio", { name: "Let them finish in o/a" }) as HTMLInputElement).checked).toBe(false);
  expect(screen.getByText("3 issues in o/a have not started. They leave the goal.")).toBeTruthy();
  expect((screen.getByRole("checkbox", { name: "Close them in GitHub Issues as not planned" }) as HTMLInputElement).checked).toBe(true);
  expect(screen.getByText("1 of them existed before the goal, so they stay open.")).toBeTruthy();
  expect(screen.getByTestId("happens-plan").textContent).toBe("Muxxy plans the goal again for o/b. You approve the new plan before any task runs.");
  expect(screen.queryByText(/looks at their pull requests/)).toBeNull();
  expect(screen.getByTestId("what-happens").getAttribute("data-save-waits")).toBe("true");
});

test("a choice goes to the page", () => {
  const onRunning = vi.fn();
  show({ running: [task("running")], plan: "now" }, { onRunning });
  expect(screen.getByText("1 task is running in o/a.")).toBeTruthy();
  fireEvent.click(screen.getByRole("radio", { name: "Let them finish in o/a" }));
  expect(onRunning).toHaveBeenCalledWith("finish");
});

test("at YOLO Muxxy approves the new plan itself", () => {
  show({ plan: "now" }, { autonomy: "yolo", reposChanged: false });
  expect(screen.getByTestId("happens-plan").textContent).toBe("Muxxy plans the goal again with your change. Muxxy approves the new plan itself.");
});

test("the plan sentence for waits, kept and none", () => {
  show({ plan: "waits" });
  expect(screen.getByTestId("happens-plan").textContent).toBe("Muxxy is drafting a plan now. It plans your change after that.");
  cleanup();
  show({ plan: "kept", why: "The goal is paused." });
  expect(screen.getByTestId("happens-plan").textContent).toBe("The goal is paused.");
  cleanup();
  show({ plan: "none" });
  expect(screen.getByTestId("happens-plan").textContent).toBe("Muxxy saves the change and doesn't plan the goal again.");
});

test("each refused reason shows", () => {
  show({ refused: ["Keep at least one repo.", "You can't push to o/c."] });
  expect(screen.getAllByTestId("happens-refused").map((n) => n.textContent)).toEqual(["Keep at least one repo.", "You can't push to o/c."]);
});
