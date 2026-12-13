import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { useRowKeys } from "./rowKeys";

function List({ open, asking }: { open: (at: number) => void; asking: boolean }) {
  const at = useRowKeys(3, open);
  return (
    <>
      <p data-testid="at">{String(at)}</p>
      <input aria-label="Filter" />
      {asking && <div role="dialog" aria-modal="true"><button>Cancel the goal</button></div>}
    </>
  );
}

test("j, k and Enter move through a list and open a row, but not from a field or with a key held", () => {
  const open = vi.fn();
  render(<List open={open} asking={false} />);
  fireEvent.keyDown(window, { key: "j" });
  fireEvent.keyDown(window, { key: "j" });
  fireEvent.keyDown(screen.getByLabelText("Filter"), { key: "j" });
  fireEvent.keyDown(window, { key: "j", metaKey: true });
  expect(screen.getByTestId("at").textContent).toBe("1");
  fireEvent.keyDown(window, { key: "k" });
  fireEvent.keyDown(window, { key: "Enter" });
  expect(open).toHaveBeenCalledWith(0);
});

test("Enter on a dialog's button opens no row of the list behind it", () => {
  const open = vi.fn();
  const { rerender } = render(<List open={open} asking={false} />);
  fireEvent.keyDown(window, { key: "j" });
  rerender(<List open={open} asking />);
  fireEvent.keyDown(screen.getByRole("button"), { key: "Enter" });
  fireEvent.keyDown(screen.getByRole("button"), { key: "j" });
  expect(open).not.toHaveBeenCalled();
  expect(screen.getByTestId("at").textContent).toBe("0");
});
