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
  render(<MantineProvider theme={theme}><ChartTable caption="Cost per day" columns={["Day", "User", "Cost"]} rows={rows} /></MantineProvider>);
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

test("where a date has several rows they stay together: a figure sorts them within their date, and the date's total sorts the dates", () => {
  const row = (text: string, iso: string, user: string, cost: number, total: number) => [timeCell(text, iso), cell(user), cell(`$${cost}`, cost), cell(`$${total}`, total)];
  const rows = [row("Nov 30", "2026-11-30", "ana", 1, 10), row("Nov 30", "2026-11-30", "bo", 9, 10), row("Dec 1", "2026-12-01", "ana", 2, 5), row("Dec 1", "2026-12-01", "bo", 3, 5)];
  render(<MantineProvider theme={theme}><ChartTable caption="Cost per day" columns={["Day", "User", "Cost", "Total that day"]} named={1} total={3} rows={rows} /></MantineProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
  const table = within(screen.getByRole("table", { name: "Cost per day" }));
  const body = () => table.getAllByRole("row").slice(1);
  const read = () => body().map((r) => within(r).getAllByRole("cell").slice(0, 2).map((c) => c.textContent).join(" "));
  const sorted = (name: string) => table.getByRole("columnheader", { name }).getAttribute("aria-sort");
  const press = (name: string) => fireEvent.click(table.getByRole("button", { name }));
  expect(read()).toEqual(["Dec 1 ana", "Dec 1 bo", "Nov 30 ana", "Nov 30 bo"]);
  // The highest cost is on the older day, and the newer day still comes first.
  press("Cost");
  expect(read()).toEqual(["Dec 1 bo", "Dec 1 ana", "Nov 30 bo", "Nov 30 ana"]);
  expect([sorted("Day"), sorted("Cost"), sorted("User")]).toEqual(["descending", "descending", "none"]);
  // One press turns the dates around and keeps the rows of each as they were sorted.
  press("Day");
  expect(read()).toEqual(["Nov 30 bo", "Nov 30 ana", "Dec 1 bo", "Dec 1 ana"]);
  press("Total that day");
  expect(read()).toEqual(["Nov 30 bo", "Nov 30 ana", "Dec 1 bo", "Dec 1 ana"]);
  press("Total that day");
  expect(read()).toEqual(["Dec 1 bo", "Dec 1 ana", "Nov 30 bo", "Nov 30 ana"]);
  // A heavier line starts each date after the first.
  expect(body().map((r) => r.style.borderTop !== "")).toEqual([false, false, true, false]);
});
