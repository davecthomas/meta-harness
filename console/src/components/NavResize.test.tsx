// Created by the meta-harness in run t-2c475e1bf0d8:run-3 on harness:pi-lean/claude:claude-sonnet-5-5.

import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { NavResizeHandle, useNavWidth } from "./NavResize";
import { theme } from "../theme";

// jsdom may lack PointerEvent, which would drop clientX and button from the events.
if (typeof window.PointerEvent === "undefined") {
  class PointerEventPolyfill extends MouseEvent {
    pointerId: number;
    constructor(type: string, init: MouseEventInit & { pointerId?: number } = {}) {
      super(type, init);
      this.pointerId = init.pointerId ?? 0;
    }
  }
  Object.defineProperty(window, "PointerEvent", { value: PointerEventPolyfill, configurable: true });
}

function Harness() {
  const [width, setWidth] = useNavWidth();
  return (
    <div>
      <span data-testid="width">{width}</span>
      <NavResizeHandle width={width} onChange={setWidth} />
    </div>
  );
}

function renderHandle() {
  return render(
    <MantineProvider theme={theme}>
      <Harness />
    </MantineProvider>,
  );
}

const handle = () => screen.getByRole("separator");
const width = () => screen.getByTestId("width").textContent;

beforeEach(() => window.localStorage.clear());
afterEach(() => {
  vi.restoreAllMocks();
  document.body.removeAttribute("style");
});

test("dragging the handle changes the width and stops at 200 and 480", () => {
  renderHandle();
  expect(width()).toBe("300");
  fireEvent.pointerDown(handle(), { button: 0, clientX: 300, pointerId: 1 });
  fireEvent.pointerMove(handle(), { clientX: 350, pointerId: 1 });
  expect(width()).toBe("350");
  fireEvent.pointerMove(handle(), { clientX: 2000, pointerId: 1 });
  expect(width()).toBe("480");
  fireEvent.pointerMove(handle(), { clientX: -2000, pointerId: 1 });
  expect(width()).toBe("200");
  fireEvent.pointerUp(handle(), { pointerId: 1 });
  fireEvent.pointerMove(handle(), { clientX: 400, pointerId: 1 });
  expect(width()).toBe("200");
});

test("the cursor is col-resize over the handle and on the body during a drag", () => {
  renderHandle();
  expect(handle().style.cursor).toBe("col-resize");
  fireEvent.pointerDown(handle(), { button: 0, clientX: 300, pointerId: 1 });
  expect(document.body.style.cursor).toBe("col-resize");
  expect(document.body.style.userSelect).toBe("none");
  fireEvent.pointerUp(handle(), { pointerId: 1 });
  expect(document.body.style.cursor).toBe("");
  expect(document.body.style.userSelect).toBe("");
});

test("a double click sets the width to 300", () => {
  renderHandle();
  fireEvent.keyDown(handle(), { key: "ArrowRight" });
  expect(width()).toBe("316");
  fireEvent.doubleClick(handle());
  expect(width()).toBe("300");
});

test("a reload restores the width", () => {
  const first = renderHandle();
  fireEvent.keyDown(handle(), { key: "ArrowLeft" });
  expect(window.localStorage.getItem("mh:nav-width")).toBe("284");
  first.unmount();
  renderHandle();
  expect(width()).toBe("284");
});

test("a browser that cannot store the width still resizes", () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new Error("denied");
  });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("denied");
  });
  renderHandle();
  expect(width()).toBe("300");
  fireEvent.keyDown(handle(), { key: "ArrowRight" });
  expect(width()).toBe("316");
});

test("the arrow keys move the width 16 px and the handle reports it", () => {
  renderHandle();
  expect(handle().getAttribute("aria-orientation")).toBe("vertical");
  expect(handle().getAttribute("aria-valuemin")).toBe("200");
  expect(handle().getAttribute("aria-valuemax")).toBe("480");
  expect(handle().tabIndex).toBe(0);
  fireEvent.keyDown(handle(), { key: "ArrowRight" });
  expect(width()).toBe("316");
  expect(handle().getAttribute("aria-valuenow")).toBe("316");
  fireEvent.keyDown(handle(), { key: "ArrowLeft" });
  fireEvent.keyDown(handle(), { key: "ArrowLeft" });
  expect(handle().getAttribute("aria-valuenow")).toBe("284");
});

test("the handle is hidden below sm", () => {
  renderHandle();
  expect(handle().className).toContain("mantine-visible-from-sm");
});
