import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import { theme } from "../theme";
import { DataTable } from "./ui";

function show(head: Parameters<typeof DataTable>[0]["head"]) {
  render(
    <MantineProvider theme={theme}>
      <DataTable head={head}>{null}</DataTable>
    </MantineProvider>,
  );
}

test("a column given as a name and its info has the same i as a row of Facts", async () => {
  show([["Profile", "The name a task uses to pick these settings."], "Status"]);
  const info = screen.getByRole("button", { name: "What Profile is" });
  fireEvent.mouseEnter(info);
  expect(await screen.findByText("The name a task uses to pick these settings.")).toBeTruthy();
  // A column given as plain words has no i.
  expect(screen.getAllByRole("columnheader").map((th) => th.textContent)).toEqual(["Profile", "Status"]);
  expect(screen.getAllByRole("button")).toHaveLength(1);
});

test("a pair with no name draws an empty header, and one with no info draws the name alone", () => {
  show([["Skill", ""], ["", ""]]);
  expect(screen.getAllByRole("columnheader").map((th) => th.textContent)).toEqual(["Skill", ""]);
  expect(screen.queryByRole("button")).toBeNull();
});
