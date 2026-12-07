// Created by the meta-harness in run t-8428d41a637b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import { theme } from "../theme";
import { ChartTable } from "./ChartTable";

test("the button opens the numbers as a table with a caption and column headers", () => {
  render(<MantineProvider theme={theme}><ChartTable caption="Cost per day" columns={["Day", "Cost"]} rows={[["Nov 21", "$2.00"], ["Nov 22", "$5.00"]]} /></MantineProvider>);
  expect(screen.queryByRole("table")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
  const table = screen.getByRole("table", { name: "Cost per day" });
  expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Day", "Cost"]);
  expect(within(table).getByRole("cell", { name: "$5.00" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Hide the table" }));
  expect(screen.queryByRole("table")).toBeNull();
});
