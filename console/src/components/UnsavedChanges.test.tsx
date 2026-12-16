import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { CHECK_FIRST, type Run } from "../action";
import { ApiError, send } from "../client";
import { theme } from "../theme";
import { useUnsavedChanges } from "./UnsavedChanges";

// The leave dialog's Save runs the editor's own save through useAction: busy until the save ends, and a failure
// keeps the dialog open with why beside Save.

afterEach(() => vi.unstubAllGlobals());

function Editor({ save, left }: { save: (run: Run) => Promise<boolean>; left: () => void }) {
  const unsaved = useUnsavedChanges({ dirty: true, describe: "the draft", save, discard: () => undefined });
  return (
    <>
      {unsaved.element}
      <button onClick={() => unsaved.confirm(left)}>Leave</button>
    </>
  );
}

function show(save: (run: Run) => Promise<boolean>) {
  const left = vi.fn();
  render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        <Editor save={save} left={left} />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Leave" }));
  return left;
}

test("the leave dialog's Save is busy until the save ends, then the leave goes ahead", async () => {
  let saved!: (ok: boolean) => void;
  const left = show(() => new Promise<boolean>((done) => (saved = done)));
  const save = await screen.findByRole("button", { name: "Save" });
  fireEvent.click(save);
  expect(save.getAttribute("aria-busy")).toBe("true");
  expect(save.textContent).toBe("Saving…");
  expect((screen.getByRole("button", { name: "Discard" }) as HTMLButtonElement).disabled).toBe(true);
  expect((screen.getByRole("button", { name: "Keep editing" }) as HTMLButtonElement).disabled).toBe(true);
  // A second press while the save is out sends nothing more.
  fireEvent.click(save);
  expect(left).not.toHaveBeenCalled();

  await act(async () => saved(true));
  await waitFor(() => expect(left).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(screen.queryByText("Save your changes?")).toBeNull());
});

test("a save that fails keeps the dialog open with the reason beside Save", async () => {
  const left = show(() => Promise.reject(new ApiError(409, "The plan changed since you opened it.")));
  fireEvent.click(await screen.findByRole("button", { name: "Save" }));
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("The plan changed since you opened it. Nothing changed.");
  expect(screen.getByRole("button", { name: "Save" }).parentElement?.contains(failed)).toBe(true);
  expect(screen.getByText("Save your changes?")).toBeTruthy();
  expect(left).not.toHaveBeenCalled();
});

test("a save that sends through the dialog and gets no answer says Muxxy may have saved, and to check the page", async () => {
  vi.stubGlobal("fetch", () => Promise.reject(new TypeError("Failed to fetch")));
  const left = show(async (run) => {
    await run(send("/v1/goals/g-1/plan", { method: "PUT", body: "{}" }));
    return true;
  });
  fireEvent.click(await screen.findByRole("button", { name: "Save" }));
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(failed.textContent).not.toContain("saved nothing");
  // What the browser said of the lost answer is one click away.
  expect(within(failed).getByTestId("said-details").textContent).toContain("Failed to fetch");
  expect(screen.getByText("Save your changes?")).toBeTruthy();
  expect(left).not.toHaveBeenCalled();
});

test("a save that sent nothing keeps the dialog open and says so, until the dialog is asked again", async () => {
  const left = show(() => Promise.resolve(false));
  fireEvent.click(await screen.findByRole("button", { name: "Save" }));
  expect((await screen.findByTestId("action-failed")).textContent).toBe("Muxxy sent nothing, so it saved nothing. Keep editing, or press Save again.");
  expect(left).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));
  await waitFor(() => expect(screen.queryByText("Save your changes?")).toBeNull());
  fireEvent.click(screen.getByRole("button", { name: "Leave" }));
  await screen.findByText("Save your changes?");
  expect(screen.queryByTestId("action-failed")).toBeNull();
});

test("an editor with no save asks only to discard or keep editing", async () => {
  const left = vi.fn();
  const discard = vi.fn();
  function Bare() {
    const unsaved = useUnsavedChanges({ dirty: true, describe: "the draft", discard });
    return (
      <>
        {unsaved.element}
        <button onClick={() => unsaved.confirm(left)}>Leave</button>
      </>
    );
  }
  render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        <Bare />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Leave" }));
  expect(await screen.findByText("Discard your changes?")).toBeTruthy();
  expect(screen.getByText("You have unsaved changes to the draft. Leaving discards them.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Save" })).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));
  await waitFor(() => expect(screen.queryByText("Discard your changes?")).toBeNull());
  expect(left).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "Leave" }));
  fireEvent.click(await screen.findByRole("button", { name: "Discard" }));
  expect(discard).toHaveBeenCalledTimes(1);
  expect(left).toHaveBeenCalledTimes(1);
});
