import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { expect, test } from "vitest";
import { theme } from "../../theme";
import { NeedButton, type Need } from "./needActions";

function show(need: Need) {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <NeedButton need={need} planning={false} goalId="" label={null} onDone={() => undefined} />
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("a problem a service reported opens the logs at it, over the last day", () => {
  show({ what: "The planner reported an error 4 times in the last day: could not read goal g-1.", ref: "", action: "fix_problem", search: "could not read goal g-1" });
  expect(screen.getByRole("link", { name: "Open the logs" }).getAttribute("href")).toBe("/sysadmin/logs?minutes=1440&q=could%20not%20read%20goal%20g-1");
});

test("a setting a service runs on the default for opens the logs", () => {
  show({ what: "The scheduler runs on 3 for MH_ADMISSION_SECONDS.", ref: "", action: "fix_setting" });
  expect(screen.getByRole("link", { name: "Open the logs" }).getAttribute("href")).toBe("/sysadmin/logs");
});
