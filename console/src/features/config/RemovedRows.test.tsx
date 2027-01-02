import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import { RemovedRows, removedEntries } from "./RemovedRows";
import type { Path } from "./staging";
import type { Staging } from "./ConfigViews";
import { theme } from "../../theme";

// A removed row leaves its view at once, so the view says what was removed and puts it back on Undo.

test("a removed entry is listed with Undo, which stages it back as the active version has it", () => {
  const original = { repos: { "o/a": { default_checks: ["make test"] }, "o/b": {} } };
  const staged: [Path, unknown][] = [];
  const s: Staging = { document: { repos: { "o/b": {}, "o/new": {} } }, original, stage: (path, value) => staged.push([path, value]), reasons: () => [] };
  const rows = removedEntries(s, "repos");
  expect(rows.map((r) => r.name)).toEqual(["o/a"]);

  render(
    <MantineProvider theme={theme}>
      <RemovedRows what="repository" rows={rows} />
    </MantineProvider>,
  );
  expect(screen.getByTestId("removed-repository").textContent).toContain("Removed, not saved yet: repository o/a");
  fireEvent.click(screen.getByRole("button", { name: "Undo removing repository o/a" }));
  expect(staged).toEqual([[["repos", "o/a"], { default_checks: ["make test"] }]]);
});

test("nothing removed shows nothing", () => {
  const { container } = render(
    <MantineProvider theme={theme}>
      <RemovedRows what="skill" rows={[]} />
    </MantineProvider>,
  );
  expect(container.querySelector("[data-testid]")).toBeNull();
});
