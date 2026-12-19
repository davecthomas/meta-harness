import { cleanup, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test } from "vitest";
import { theme } from "../../theme";
import { StageLine } from "./StageLine";

afterEach(cleanup);

const show = (goal: Parameters<typeof StageLine>[0]["goal"]) => render(<MantineProvider theme={theme}><StageLine goal={goal} /></MantineProvider>);

test("the stage line names each stage in order, the one the goal is in, and the one it stops after", () => {
  show({ stages: ["review", "plan", "build"], stage: "review", stop: "plan", ended: false });
  const line = screen.getByTestId("stage-line");
  expect(line.textContent).toBe("Review·Plan·Build");
  expect(line.querySelector("[data-current=true]")?.getAttribute("data-stage")).toBe("review");
  expect(line.querySelector("[data-stop=true]")?.getAttribute("data-stage")).toBe("plan");
  expect(screen.getByRole("img", { name: "Stops after Plan" })).toBeTruthy();
});

test("a goal that goes through every stage has no flag, and one with a single stage has no line", () => {
  show({ stages: ["review", "plan", "build"], stage: "build", stop: "build", ended: false });
  expect(screen.queryByRole("img", { name: /Stops after/ })).toBeNull();
  cleanup();
  show({ stages: ["build"], stage: "build", stop: "build", ended: false });
  expect(screen.queryByTestId("stage-line")).toBeNull();
});

test("a spec goal's line has Improve between Review and Plan", () => {
  show({ stages: ["review", "improve", "plan", "build"], stage: "improve", stop: "improve", ended: false });
  const line = screen.getByTestId("stage-line");
  expect(line.textContent).toBe("Review·Improve·Plan·Build");
  expect(line.querySelector("[data-current=true]")?.getAttribute("data-stage")).toBe("improve");
  expect(screen.getByRole("img", { name: "Stops after Improve" })).toBeTruthy();
});
