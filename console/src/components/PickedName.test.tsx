import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { PickedName, Unreadable } from "./PickedName";
import { theme } from "../theme";

afterEach(cleanup);

function renderField(props: { known: string[] | null; unreadable?: string | null; value?: string; onCommit?: (name: string) => void }) {
  return render(
    <MantineProvider theme={theme}>
      <PickedName
        label="VL: Issue type"
        what="issue type"
        where="VL"
        value={props.value ?? ""}
        empty="The usual"
        known={props.known}
        unreadable={props.unreadable ?? null}
        testId="unknown"
        onCommit={props.onCommit ?? (() => undefined)}
      />
      <Unreadable what="issue types" error={props.unreadable ?? null} />
    </MantineProvider>,
  );
}

function open() {
  fireEvent.click(screen.getByRole("button", { name: "Edit VL: Issue type" }));
  return screen.getByRole("combobox", { name: "VL: Issue type" });
}

test("the list is offered as the operator types", async () => {
  renderField({ known: ["Task", "Bug"] });
  const input = open();
  expect(input.getAttribute("placeholder")).toBe("Pick an issue type");
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value: "Ta" } });
  expect(await screen.findByText("Task")).toBeTruthy();
});

test("a name the list lacks is refused, and one it has is taken in the list's spelling", async () => {
  const onCommit = vi.fn();
  renderField({ known: ["Task", "Bug"], onCommit });
  const input = open();
  fireEvent.change(input, { target: { value: "Taks" } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(await screen.findByText(/VL has no issue type named Taks/)).toBeTruthy();
  expect(onCommit).not.toHaveBeenCalled();
  fireEvent.change(input, { target: { value: "bug" } });
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(onCommit).toHaveBeenCalledWith("Bug", expect.any(Function)));
});

test("a saved name the list lacks is marked", () => {
  renderField({ known: ["Task", "Bug"], value: "Story" });
  expect(screen.getByTestId("unknown").textContent).toBe("VL has no issue type named Story");
});

test("a saved name the list has is not marked", () => {
  renderField({ known: ["Task", "Bug"], value: "task" });
  expect(screen.queryByTestId("unknown")).toBeNull();
});

test("a typed value is taken when the list cannot be read, and the reason is shown", async () => {
  const onCommit = vi.fn();
  renderField({ known: null, unreadable: "401 Unauthorized", onCommit });
  expect(screen.getByText(/could not be listed, so type each exactly: 401 Unauthorized/)).toBeTruthy();
  const input = open();
  expect(input.getAttribute("placeholder")).toBe("Type its name");
  fireEvent.change(input, { target: { value: " Story " } });
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(onCommit).toHaveBeenCalledWith("Story", expect.any(Function)));
});

test("a name that reads as other words shows them, offers them in the list, and is taken as its own name", async () => {
  const onCommit = vi.fn();
  render(
    <MantineProvider theme={theme}>
      <PickedName label="Size" what="size" where="The list" value="a-8" shown="8 seats" said={(name) => `${name.slice(2)} seats (${name})`} empty="None" known={["a-8", "a-16"]} unreadable={null} testId="unknown" onCommit={onCommit} />
    </MantineProvider>,
  );
  expect(screen.getByText("8 seats")).toBeTruthy();
  const take = async (typed: string, name: string) => {
    fireEvent.click(screen.getByRole("button", { name: "Edit Size" }));
    const input = screen.getByRole<HTMLInputElement>("combobox", { name: "Size" });
    expect(input.value).toBe("8 seats (a-8)");
    fireEvent.change(input, { target: { value: typed } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(onCommit).toHaveBeenLastCalledWith(name, expect.any(Function)));
    await waitFor(() => expect(screen.queryByRole("combobox")).toBeNull());
  };
  await take("16 seats (a-16)", "a-16");
  await take("A-16", "a-16");
  // Words the list no longer shows, whose name it still has.
  await take("17 seats (a-16)", "a-16");
  await take("", "");
  expect(onCommit).toHaveBeenCalledTimes(4);
});

test("a field left open while its words change closes as it was, with no error", async () => {
  const onCommit = vi.fn();
  const drawn = (price: number) => (
    <MantineProvider theme={theme}>
      <PickedName label="Size" what="size" where="The list" value="a-8" said={(name) => `$${price} (${name})`} empty="None" known={["a-8", "a-16"]} unreadable={null} testId="unknown" opened onCommit={onCommit} />
    </MantineProvider>
  );
  const { rerender } = render(drawn(5));
  const input = screen.getByRole<HTMLInputElement>("combobox", { name: "Size" });
  expect(input.value).toBe("$5 (a-8)");
  rerender(drawn(6));
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(screen.queryByRole("combobox")).toBeNull());
  expect(screen.queryByText(/has no size named/)).toBeNull();
  expect(onCommit).not.toHaveBeenCalled();
});

test("words that end in a name the list lacks are refused", async () => {
  const onCommit = vi.fn();
  render(
    <MantineProvider theme={theme}>
      <PickedName label="Size" what="size" where="The list" value="" said={(name) => `Seats (${name})`} empty="None" known={["a-8"]} unreadable={null} testId="unknown" opened onCommit={onCommit} />
    </MantineProvider>,
  );
  const input = screen.getByRole("combobox", { name: "Size" });
  expect(input.getAttribute("placeholder")).toBe("Pick a size");
  fireEvent.change(input, { target: { value: "Seats (a-64)" } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(await screen.findByText(/The list has no size named Seats \(a-64\): pick one from the list/)).toBeTruthy();
  expect(onCommit).not.toHaveBeenCalled();
});
