// Created by the meta-harness in run t-8428d41a637b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import { theme } from "../theme";
import { ChartTable, cell, timeCell } from "./ChartTable";

test("the button opens the numbers as a table with a caption and column headers", () => {
  render(<MantineProvider theme={theme}><ChartTable caption="Cost per day" columns={["Day", "Cost"]} rows={[[timeCell("Nov 21", "2026-11-21"), cell("$2.00", 2)], [timeCell("Nov 22", "2026-11-22"), cell("$5.00", 5)]]} /></MantineProvider>);
  expect(screen.queryByRole("table")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
  const table = screen.getByRole("table", { name: "Cost per day" });
  expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Day", "Cost"]);
  expect(within(table).getByRole("cell", { name: "$5.00" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Hide the table" }));
  expect(screen.queryByRole("table")).toBeNull();
});

test("it opens newest first, and every heading sorts it by what its cells hold, not by their text", () => {
  const rows = [
    [timeCell("Nov 30", "2026-11-30"), cell("bo"), cell("$9.00", 9)],
    [timeCell("Dec 1", "2026-12-01"), cell("ana"), cell("$10.00", 10)],
    [timeCell("Dec 2", "2026-12-02"), cell("cy"), cell("No record", null)],
  ];
  render(<MantineProvider theme={theme}><ChartTable caption="Cost per day" columns={["Day", "User", "Cost"]} named={1} rows={rows} /></MantineProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
  const table = within(screen.getByRole("table", { name: "Cost per day" }));
  const users = () => table.getAllByRole("row").slice(1).map((row) => within(row).getAllByRole("cell")[1].textContent);
  expect(users()).toEqual(["cy", "ana", "bo"]);
  expect(table.getByRole("columnheader", { name: "Day" }).getAttribute("aria-sort")).toBe("descending");
  // As text, $9.00 would come before $10.00. A cell with nothing is last both ways.
  fireEvent.click(table.getByRole("button", { name: "Cost" }));
  expect(users()).toEqual(["ana", "bo", "cy"]);
  fireEvent.click(table.getByRole("button", { name: "Cost" }));
  expect(users()).toEqual(["bo", "ana", "cy"]);
  fireEvent.click(table.getByRole("button", { name: "User" }));
  expect(users()).toEqual(["ana", "bo", "cy"]);
});
