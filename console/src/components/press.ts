import type { KeyboardEvent } from "react";

// Enter and Space press a control that is not a <button>, as they press a button. It is for the few places a
// button cannot go: a table row, a line of a diff, a card that holds other content. The element sets its own
// role="button" and tabIndex={0}, where the accessibility lint can see them (eslint.config.js). Space does not
// scroll the page, and the key's Shift, Ctrl and Cmd reach the press, as a click's do. A key pressed on a control
// inside the element belongs to that control.
export function pressKeys<T extends Element>(press: (e: KeyboardEvent<T>) => void): (e: KeyboardEvent<T>) => void {
  return (e) => {
    if ((e.key !== "Enter" && e.key !== " ") || e.target !== e.currentTarget) return;
    e.preventDefault();
    press(e);
  };
}
