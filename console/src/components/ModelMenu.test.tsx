import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test, vi } from "vitest";
import { ModelMenu, type MenuModel } from "./ModelMenu";
import { theme } from "../theme";

const text = { kinds: ["completions"] };
const MODELS: MenuModel[] = [
  { value: "openai-responses:luna", listed: { ...text, input_per_1m: "0.20", output_per_1m: "1.20" } },
  { value: "claude:sonnet", listed: { ...text, input_per_1m: "2", output_per_1m: "10" } },
  // The catalog does not list this one, so it shows no price.
  { value: "claude:opus" },
];
const CHOICE = { label: "Muxxy's choice", model: MODELS[1] };

function menu(props: Partial<Parameters<typeof ModelMenu>[0]> = {}) {
  const onChange = vi.fn();
  render(
    <MantineProvider theme={theme}>
      <ModelMenu label="Standard tasks" value="" models={MODELS} onChange={onChange} {...props} />
    </MantineProvider>,
  );
  return onChange;
}

// The menu's list of options, once it is open. A closed menu keeps its list in the page, with no name to find it by.
const list = async () => within(await screen.findByRole("listbox", { name: "Standard tasks" }));

test("closed, the menu shows the model picked by its name alone, with its price under it", () => {
  menu({ value: "openai-responses:luna", first: CHOICE });

  const closed = screen.getByRole("button", { name: "Standard tasks: luna" });
  expect(closed.textContent).toBe("luna$0.20 in, $1.20 out");
});

test("open, the option for no model of one's own leads with the model it stands for, then each model with its price in the order given", async () => {
  const onChange = menu({ value: "openai-responses:luna", first: CHOICE });

  fireEvent.click(screen.getByRole("button", { name: "Standard tasks: luna" }));

  const open = await list();
  // The option for no model leads, and the models follow as one group.
  expect(open.getAllByRole("option").map((option) => option.textContent)).toEqual(["Muxxy's choicesonnet", "luna$0.20 in, $1.20 out", "sonnet$2.00 in, $10.00 out", "opus"]);
  expect(within(open.getByRole("group")).getAllByRole("option")).toHaveLength(3);
  // The model picked now is the one marked, and the only one.
  expect(open.getAllByRole("option", { selected: true }).map((option) => option.textContent)).toEqual(["luna$0.20 in, $1.20 out"]);
  fireEvent.click(open.getByRole("option", { name: /^sonnet/ }));
  expect(onChange).toHaveBeenCalledWith("claude:sonnet");
});

test("the option for no model of one's own shows for a value the list lacks, and picking it gives no model", async () => {
  const onChange = menu({ value: "claude:retired", first: CHOICE });

  const closed = screen.getByRole("button", { name: "Standard tasks: Muxxy's choice" });
  expect(closed.textContent).toBe("Muxxy's choicesonnet, $2.00 in, $10.00 out");
  fireEvent.click(closed);
  const open = await list();
  expect(open.getAllByRole("option", { selected: true }).map((option) => option.textContent)).toEqual(["Muxxy's choicesonnet"]);
  fireEvent.click(open.getByRole("option", { name: /^Muxxy's choice/ }));
  expect(onChange).toHaveBeenCalledWith("");
});

test("an option that stands for no model says only its words", () => {
  menu({ first: { label: "Muxxy's choice", model: null } });

  expect(screen.getByRole("button", { name: "Standard tasks: Muxxy's choice" }).textContent).toBe("Muxxy's choice");
});

test("with no such option, a saved model the list lacks still shows by its name", () => {
  menu({ value: "harness:lean/claude:retired" });

  expect(screen.getByRole("button", { name: "Standard tasks: retired" }).textContent).toBe("retired");
});

test("a menu that cannot be changed does not open, and the caller's marks show inside it", () => {
  menu({ value: "claude:sonnet", disabled: true, marks: <span>Saved</span> });

  const closed = screen.getByRole("button", { name: "Standard tasks: sonnet" }) as HTMLButtonElement;
  expect(closed.disabled).toBe(true);
  expect(closed.textContent).toContain("Saved");
  fireEvent.click(closed);
  expect(screen.queryAllByRole("option", { hidden: true })).toEqual([]);
});
