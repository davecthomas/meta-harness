import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test, vi } from "vitest";
import { InlineField, type InlineFieldProps, type MenuProps } from "./InlineField";
import { theme } from "../theme";

// A field holding its own value, as a page would after a commit is taken.
function Holder(props: { initial: any; onCommit: (v: any) => any } & Omit<InlineFieldProps, "value" | "onCommit">) {
  const { initial, onCommit, ...rest } = props;
  const [value, setValue] = useState(initial);
  return (
    <InlineField
      {...(rest as any)}
      value={value}
      onCommit={async (v: any) => {
        const result = await onCommit(v);
        if (!result) setValue(v);
        return result;
      }}
    />
  );
}

function renderField(props: any) {
  return render(
    <MantineProvider theme={theme}>
      <Holder {...props} />
    </MantineProvider>,
  );
}

test("clicking the pencil turns the value into its input, and Enter commits it", async () => {
  const onCommit = vi.fn();
  renderField({ kind: "text", label: "Name", initial: "old", onCommit });

  fireEvent.click(screen.getByRole("button", { name: "Edit Name" }));
  const input = screen.getByLabelText("Name");
  fireEvent.change(input, { target: { value: "new" } });
  fireEvent.keyDown(input, { key: "Enter" });

  await waitFor(() => expect(onCommit).toHaveBeenCalledWith("new"));
  expect(await screen.findByText("new")).toBeTruthy();
  expect(screen.queryByLabelText("Name")).toBeNull();
});

test("clicking the value opens it too, Escape cancels, and leaving the field commits", async () => {
  const onCommit = vi.fn();
  renderField({ kind: "text", label: "Name", initial: "old", onCommit });

  fireEvent.click(screen.getByText("old"));
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "dropped" } });
  fireEvent.keyDown(screen.getByLabelText("Name"), { key: "Escape" });
  expect(screen.getByText("old")).toBeTruthy();
  expect(onCommit).not.toHaveBeenCalled();

  fireEvent.click(screen.getByText("old"));
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "kept" } });
  fireEvent.blur(screen.getByLabelText("Name"));
  await waitFor(() => expect(onCommit).toHaveBeenCalledWith("kept"));
});

test("a refused value keeps the input open with the reason under it", async () => {
  renderField({ kind: "text", label: "Name", initial: "old", onCommit: () => "Names are short" });

  fireEvent.click(screen.getByRole("button", { name: "Edit Name" }));
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "a very long name" } });
  fireEvent.keyDown(screen.getByLabelText("Name"), { key: "Enter" });

  expect(await screen.findByText("Names are short")).toBeTruthy();
  expect(screen.getByLabelText("Name")).toBeTruthy();
});

test("a multi-line field commits with Ctrl+Enter, not Enter", async () => {
  const onCommit = vi.fn();
  renderField({ kind: "textarea", label: "Description", initial: "one", onCommit });

  fireEvent.click(screen.getByRole("button", { name: "Edit Description" }));
  const area = screen.getByLabelText("Description");
  fireEvent.change(area, { target: { value: "one\ntwo" } });
  fireEvent.keyDown(area, { key: "Enter" });
  expect(onCommit).not.toHaveBeenCalled();
  fireEvent.keyDown(area, { key: "Enter", ctrlKey: true });
  await waitFor(() => expect(onCommit).toHaveBeenCalledWith("one\ntwo"));
});

test("a number out of its range is refused before it is committed", async () => {
  const onCommit = vi.fn();
  renderField({ kind: "number", label: "Parallel", initial: 4, min: 1, max: 8, onCommit });

  fireEvent.click(screen.getByRole("button", { name: "Edit Parallel" }));
  fireEvent.change(screen.getByLabelText("Parallel"), { target: { value: "12" } });
  fireEvent.keyDown(screen.getByLabelText("Parallel"), { key: "Enter" });
  expect(await screen.findByText("At most 8")).toBeTruthy();
  expect(onCommit).not.toHaveBeenCalled();

  fireEvent.change(screen.getByLabelText("Parallel"), { target: { value: "6" } });
  fireEvent.keyDown(screen.getByLabelText("Parallel"), { key: "Enter" });
  await waitFor(() => expect(onCommit).toHaveBeenCalledWith(6));
});

test("a tag list adds a tag with Enter and commits with Enter on an empty entry", async () => {
  const onCommit = vi.fn();
  renderField({ kind: "tags", label: "Checks", initial: ["make test"], monospace: true, onCommit });

  fireEvent.click(screen.getByRole("button", { name: "Edit Checks" }));
  const [input] = screen.getAllByLabelText("Checks", { selector: "input" });
  fireEvent.change(input, { target: { value: "make lint" } });
  fireEvent.keyDown(input, { key: "Enter" });
  fireEvent.keyDown(input, { key: "Enter" });

  await waitFor(() => expect(onCommit).toHaveBeenCalledWith(["make test", "make lint"]));
  expect(await screen.findByText("make lint")).toBeTruthy();
});

test("a switch commits on change and shows Saved", async () => {
  const onCommit = vi.fn();
  renderField({ kind: "switch", label: "Auto-merge", switchLabel: "Merge without me", initial: false, showSaved: true, onCommit });

  fireEvent.click(screen.getByRole("switch", { name: "Merge without me" }));
  await waitFor(() => expect(onCommit).toHaveBeenCalledWith(true));
  expect(await screen.findByText("Saved")).toBeTruthy();
});

test("a menu commits the option picked, shows it with the field's marks while it saves, and a refused pick goes back with the reason under it", async () => {
  const held: ((refusal?: string) => void)[] = [];
  const onCommit = vi.fn((_picked: string) => new Promise<string | undefined>((resolve) => held.push(resolve)));
  // A menu of its own drawing: it shows the value it is given, the field's marks, and picks the other option.
  const input = (menu: MenuProps) => (
    <button type="button" aria-label="Model" disabled={menu.disabled} onClick={() => menu.onChange(menu.value === "a" ? "b" : "a")}>
      {menu.value}
      {menu.marks}
    </button>
  );
  renderField({ kind: "menu", label: "Model", initial: "a", showSaved: true, onCommit, input });
  const menu = () => screen.getByRole("button", { name: "Model" }) as HTMLButtonElement;
  expect(menu().textContent).toBe("a");

  fireEvent.click(menu());
  await waitFor(() => expect(onCommit).toHaveBeenCalledTimes(1));
  expect(onCommit.mock.calls[0][0]).toBe("b");
  // The pick shows at once, and the menu takes no second pick until the first is stored.
  expect(menu().textContent).toBe("b");
  expect(menu().disabled).toBe(true);
  held[0]();
  await waitFor(() => expect(menu().textContent).toBe("bSaved"));
  expect(menu().disabled).toBe(false);

  fireEvent.click(menu());
  await waitFor(() => expect(onCommit).toHaveBeenCalledTimes(2));
  expect(menu().textContent).toContain("a");
  held[1]("That model was removed. Pick another.");
  expect(await screen.findByText("That model was removed. Pick another.")).toBeTruthy();
  await waitFor(() => expect(menu().disabled).toBe(false));
  expect(menu().textContent).toMatch(/^b/);
});

test("a menu someone may only read cannot be changed", () => {
  const input = (menu: MenuProps) => <button type="button" aria-label="Model" disabled={menu.disabled}>{menu.value}</button>;
  render(
    <MantineProvider theme={theme}>
      <InlineField kind="menu" label="Model" value="a" readOnly onCommit={() => undefined} input={input} />
    </MantineProvider>,
  );
  expect((screen.getByRole("button", { name: "Model" }) as HTMLButtonElement).disabled).toBe(true);
});

test("a value marked changed says so, and a read-only one has no pencil", () => {
  render(
    <MantineProvider theme={theme}>
      <InlineField kind="text" label="Note" value="x" changed onCommit={() => undefined} />
      <InlineField kind="text" label="Id" value="y" readOnly onCommit={() => undefined} />
    </MantineProvider>,
  );
  expect(screen.getByText("not saved")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Edit Id" })).toBeNull();
});

test("a custom kind edits with its own input: its check refuses before a commit, a refused commit stays open, and Escape cancels", async () => {
  const commits: string[] = [];
  render(
    <MantineProvider theme={theme}>
      <Holder
        // Omit over the kinds' union keeps only what every kind has, so the custom kind's own props go in as any.
        {...({
          kind: "custom",
          label: "nickname",
          display: <span>ann</span>,
          check: (v: string) => (v.length > 1 ? null : "At least two letters"),
          input: ({ value, onChange, invalid }: any) => <input aria-label="Nickname" aria-invalid={invalid} value={value} onChange={(e) => onChange(e.currentTarget.value)} />,
        } as any)}
        initial="ann"
        onCommit={(v: string) => {
          commits.push(v);
          return v === "taken" ? "That name is taken" : null;
        }}
      />
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Edit nickname" }));
  const input = () => screen.getByLabelText("Nickname") as HTMLInputElement;
  expect(screen.getByText("Enter saves, Escape cancels.")).toBeTruthy();

  fireEvent.change(input(), { target: { value: "b" } });
  fireEvent.keyDown(input(), { key: "Enter" });
  expect((await screen.findByRole("alert")).textContent).toBe("At least two letters");
  expect(commits).toEqual([]);

  fireEvent.change(input(), { target: { value: "taken" } });
  fireEvent.keyDown(input(), { key: "Enter" });
  await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("That name is taken"));
  expect(input().value).toBe("taken");

  fireEvent.keyDown(input(), { key: "Escape" });
  expect(screen.queryByLabelText("Nickname")).toBeNull();
  expect(commits).toEqual(["taken"]);
});

// Whether Mantine drew the text at the smallest size and dimmed at once, from the style it sets on the element.
function smallAndDimmed(el: HTMLElement): boolean {
  const style = el.getAttribute("style") ?? "";
  return style.includes("--mantine-font-size-xs") && style.includes("--mantine-color-dimmed");
}

test("an open field's help, how it saves and cancels, is not drawn at xs and dimmed together", () => {
  const { unmount } = render(
    <MantineProvider theme={theme}>
      <InlineField kind="custom" label="nickname" value="ann" display={<span>ann</span>} input={() => <input aria-label="Nickname" />} onCommit={() => null} />
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Edit nickname" }));
  const custom = screen.getByText("Enter saves, Escape cancels.");
  expect(custom.getAttribute("style")).toContain("--mantine-color-dimmed");
  expect(smallAndDimmed(custom)).toBe(false);
  unmount();

  renderField({ kind: "textarea", label: "Notes", initial: "old", onCommit: vi.fn() });
  fireEvent.click(screen.getByRole("button", { name: "Edit Notes" }));
  const hint = screen.getByText("Ctrl+Enter or ⌘+Enter saves, Escape cancels.");
  expect(hint.getAttribute("style")).toContain("font-size: var(--mantine-font-size-sm)");
  expect(smallAndDimmed(hint)).toBe(false);
});

test("a textarea's save and cancel keys stay its accessible description", () => {
  renderField({ kind: "textarea", label: "Notes", initial: "old", onCommit: vi.fn() });
  fireEvent.click(screen.getByRole("button", { name: "Edit Notes" }));
  const box = screen.getByRole("textbox", { name: "Notes" });
  const hint = screen.getByText("Ctrl+Enter or ⌘+Enter saves, Escape cancels.");
  expect(hint.id).not.toBe("");
  expect(box.getAttribute("aria-describedby")?.split(" ")).toContain(hint.id);
});

test("a custom value in a page heading opens on a click and takes no button of its own", () => {
  render(
    <MantineProvider theme={theme}>
      <h2>
        <InlineField kind="custom" heading label="title" value="Ship it" display={<span>Ship it</span>} input={() => <input aria-label="Title" />} onCommit={() => null} />
      </h2>
    </MantineProvider>,
  );
  expect(screen.getByRole("heading", { name: "Ship it" })).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
  fireEvent.click(screen.getByText("Ship it"));
  expect(screen.getByLabelText("Title")).toBeTruthy();
});
