import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test, vi } from "vitest";
import { ConfirmButton } from "./ConfirmButton";
import { theme } from "../theme";
import { ApiError } from "../client";
import { PartlyDone, SHOWS_IF_MADE } from "../action";

// An action that cannot be taken back asks first, and says what happened when it fails.

test("the action runs only from the dialog, which says what it does, and a failure keeps it open", async () => {
  const act = vi.fn().mockRejectedValueOnce(new ApiError(409, "the task is already closed")).mockResolvedValueOnce(undefined);
  render(
    <MantineProvider theme={theme}>
      <ConfirmButton label="Cancel task" title="Cancel this task?" says="The run is stopped." cancel="Keep the task" color="red" onConfirm={act} />
    </MantineProvider>,
  );

  fireEvent.click(screen.getByRole("button", { name: "Cancel task" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByText("The run is stopped.")).toBeTruthy();
  expect(act).not.toHaveBeenCalled();

  fireEvent.click(dialog.getByRole("button", { name: "Cancel task" }));
  const failed = await screen.findByTestId("confirm-failed");
  expect(failed.textContent).toContain("the task is already closed");
  expect(failed.textContent).toContain("Nothing changed");

  fireEvent.click(dialog.getByRole("button", { name: "Cancel task" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(act).toHaveBeenCalledTimes(2);
});

test("the way out leaves everything as it was", async () => {
  const act = vi.fn();
  render(
    <MantineProvider theme={theme}>
      <ConfirmButton label="Merge" title="Merge this pull request?" says="It merges." onConfirm={act} />
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Merge" }));
  fireEvent.click(await screen.findByRole("button", { name: "Not now" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(act).not.toHaveBeenCalled();
});

test("a change whose answer never came back is not said to have changed nothing", async () => {
  // A lost connection or a gateway's 502 can come after the service did the work: a second Merge is the risk.
  for (const failure of [new TypeError("Failed to fetch"), new ApiError(502, "check whether it took effect")]) {
    const act = vi.fn().mockRejectedValueOnce(failure);
    const shown = render(
      <MantineProvider theme={theme}>
        <ConfirmButton label="Merge" title="Merge it?" says="It merges." onConfirm={act} />
      </MantineProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Merge" }));
    const dialog = within(await screen.findByRole("dialog"));
    fireEvent.click(dialog.getByRole("button", { name: "Merge" }));
    const failed = await screen.findByTestId("confirm-failed");
    expect(failed.textContent).not.toContain("Nothing changed");
    expect(failed.textContent).toContain("Muxxy may have made the change anyway");
    expect(failed.textContent).toContain(SHOWS_IF_MADE);
    shown.unmount();
  }
});

// Some of the press's sends went through: the dialog says so, and never that nothing changed (PartlyDone).
test("a press that did part of its work says how much, and neither that nothing changed nor that no answer came", async () => {
  const act = vi.fn().mockRejectedValueOnce(new PartlyDone(new ApiError(409, "The task is running."), "Muxxy retried 1 of 2 tasks, then stopped."));
  render(
    <MantineProvider theme={theme}>
      <ConfirmButton label="Retry all" title="Retry all?" says="Each task runs again." onConfirm={act} />
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Retry all" }));
  const dialog = within(await screen.findByRole("dialog"));
  fireEvent.click(dialog.getByRole("button", { name: "Retry all" }));
  const failed = await screen.findByTestId("confirm-failed");
  expect(failed.textContent).toBe("Only part of it happenedThe task is running.Muxxy retried 1 of 2 tasks, then stopped.");
});
