// Created by Muxxy in run t-89bf4de48458:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { MantineProvider } from "@mantine/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { configureAxe } from "vitest-axe";
import type { Stage } from "../../../api";
import { theme } from "../../../theme";
import { TIPS, stopTip } from "../../help/tips";
import { LOCKED_SENTENCE } from "./locked";
import { StopSlider } from "./StopSlider";

afterEach(cleanup);

const DOCUMENT: Stage[] = ["review", "improve", "plan", "build"];
const axe = configureAxe({ rules: { "color-contrast": { enabled: false }, region: { enabled: false } } });

function draw(over: Partial<Parameters<typeof StopSlider>[0]> = {}) {
  const onChange = vi.fn();
  const props = { stages: DOCUMENT, pickable: DOCUMENT, value: "build" as Stage, labels: null, type: "spec", onChange, ...over };
  render(<MantineProvider theme={theme}><StopSlider {...props} /></MantineProvider>);
  return { onChange, thumb: screen.getByRole("slider") };
}
const key = (el: HTMLElement, name: string) => fireEvent.keyDown(el, { key: name });

test("every stage is a mark on the track, in order, labeled by its name", () => {
  draw();
  const marks = Array.from(document.querySelectorAll("[data-stage]"));
  expect(marks.map((m) => m.getAttribute("data-stage"))).toEqual(DOCUMENT);
  expect(marks.map((m) => m.textContent)).toEqual(["Review", "Improve", "Plan", "Build"]);
});

test("a stage the person may not pick is dimmed and marked out of reach", () => {
  draw({ stages: ["plan", "build"], pickable: ["build"] });
  expect(screen.getByText("Plan").getAttribute("data-pickable")).toBe("false");
  expect(screen.getByText("Build").getAttribute("data-pickable")).toBe("true");
});

test("a watch keeps the thumb on Build under Home and ArrowLeft", () => {
  const { thumb, onChange } = draw({ stages: ["plan", "build"], pickable: ["build"], type: "watch" });
  key(thumb, "Home");
  key(thumb, "ArrowLeft");
  expect(thumb.getAttribute("aria-valuetext")).toBe("Build");
  expect(onChange).not.toHaveBeenCalled();
});

test("ArrowLeft and ArrowRight move one stage, and Home and End go to the ends of what may be picked", () => {
  const { thumb, onChange } = draw({ stages: DOCUMENT, pickable: ["improve", "plan", "build"], value: "plan" });
  key(thumb, "ArrowRight");
  expect(onChange).toHaveBeenLastCalledWith("build");
  key(thumb, "ArrowLeft");
  expect(onChange).toHaveBeenLastCalledWith("improve");
  key(thumb, "End");
  expect(onChange).toHaveBeenLastCalledWith("build");
  key(thumb, "Home");
  expect(onChange).toHaveBeenLastCalledWith("improve");
});

test("the thumb is a slider named Stop after whose value text is the stage's label", () => {
  const { thumb } = draw({ stages: ["build"], pickable: ["build"], value: "build", labels: { build: "Review and fix" }, type: "pull_request" });
  expect(thumb.getAttribute("aria-label")).toBe("Stop after");
  expect(thumb.getAttribute("aria-valuetext")).toBe("Review and fix");
  expect(screen.getByTestId("stop-after-fixed").textContent).toBe("This kind of goal always stops after Review and fix.");
});

test("a slider with two stops to pick says what the stop does, in the tip's words", () => {
  const { thumb } = draw({ stages: ["plan", "build"], pickable: ["plan", "build"] });
  expect(thumb.getAttribute("tabindex")).toBe("0");
  expect(screen.getByTestId("stop-after-says").textContent).toBe(stopTip("build", "spec"));
  expect(TIPS.stopAfter.startsWith("Muxxy takes the goal up to the stage you pick.")).toBe(true);
});

test("a type with one stop is a disabled slider and says it always stops there", () => {
  const { thumb } = draw({ stages: ["plan", "build"], pickable: ["build"] });
  expect(thumb.getAttribute("tabindex")).toBe("-1");
  expect(thumb.getAttribute("aria-disabled")).toBe("true");
  expect(screen.getByTestId("stop-after-fixed").textContent).toBe("This kind of goal always stops after Build.");
  expect(screen.queryByTestId("stop-after-says")).toBeNull();
});

test("a locked slider is disabled and says it was set when the goal was created", () => {
  const { thumb } = draw({ locked: true, value: "plan" });
  expect(thumb.getAttribute("aria-disabled")).toBe("true");
  expect(screen.getByTestId("locked-value").textContent).toContain(`Stop after. ${LOCKED_SENTENCE}`);
  expect(screen.queryByTestId("stop-after-says")).toBeNull();
});

test("a list of goal types that could not be read says why", () => {
  draw({ failed: { error: "No such list." } });
  expect(screen.getByTestId("read-failed").textContent).toContain("Could not read where the goal may stop");
});

test("axe finds no violations", async () => {
  draw();
  expect((await axe(document.body)).violations).toEqual([]);
});
