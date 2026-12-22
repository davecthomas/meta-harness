import { MantineProvider } from "@mantine/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../theme";
import { StepSlider } from "./StepSlider";

afterEach(cleanup);

const STEPS = [{ key: "a", label: "Look", off: true }, { key: "b", label: "Fix" }, { key: "c", label: "Merge" }];

function draw(over: Partial<Parameters<typeof StepSlider>[0]> = {}) {
  const onChange = vi.fn();
  render(<MantineProvider theme={theme}><StepSlider name="How far" steps={STEPS} value={1} onChange={onChange} {...over} /></MantineProvider>);
  return { onChange, thumb: screen.getByRole("slider") };
}

test("a press on a label goes to its step, and one on the step it is on changes nothing", () => {
  const { onChange } = draw();
  fireEvent.click(screen.getByText("Merge"));
  expect(onChange).toHaveBeenLastCalledWith(2);
  fireEvent.click(screen.getByText("Fix"));
  expect(onChange).toHaveBeenCalledTimes(1);
});

test("a step that can't be picked has no dot and no button, and the keyboard passes over it", () => {
  const { onChange, thumb } = draw();
  expect(document.querySelectorAll(".mh-step-slider-dot")).toHaveLength(2);
  expect(screen.getByText("Look").tagName).toBe("SPAN");
  fireEvent.keyDown(thumb, { key: "Home" });
  expect(onChange).not.toHaveBeenCalled();
});

test("each dot sits at its own step's place on the bar, when an earlier step can't be picked too", () => {
  draw();
  const places = Array.from(document.querySelectorAll<HTMLElement>(".mh-step-slider-dot")).map((dot) => dot.parentElement!.style.getPropertyValue("--mark-offset"));
  expect(places).toEqual(["50%", "100%"]);
});

test("the labels add no stops to the Tab order, and a disabled slider has no buttons", () => {
  draw();
  expect(screen.getAllByRole("button").map((b) => b.tabIndex)).toEqual([-1, -1]);
  cleanup();
  draw({ disabled: true });
  expect(screen.queryAllByRole("button")).toEqual([]);
});

const sources = import.meta.glob(["/src/**/*.tsx", "!/src/components/StepSlider.*"], { query: "?raw", import: "default", eager: true }) as Record<string, string>;

test("no other file draws a Mantine slider of its own", () => {
  const own = Object.keys(sources).filter((name) => /import \{[^}]*\bSlider\b[^}]*\} from "@mantine\/core"/.test(sources[name]));
  expect(Object.keys(sources).length).toBeGreaterThan(100);
  expect(own).toEqual([]);
});
