import { expect, test } from "vitest";
import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { StatGrid, StatTile } from "./StatTile";
import { theme } from "../theme";

const sources = import.meta.glob("/src/**/*.tsx", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

test("a tile's value may wrap, and the grid wraps tiles before it squeezes one", () => {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <StatGrid data-testid="grid">
          <StatTile label="Spent" value="$1,491.59" />
          <StatTile label="Open goals" value={3} to="/goals" link="All goals" />
        </StatGrid>
      </MemoryRouter>
    </MantineProvider>,
  );
  const value = screen.getByText("$1,491.59");
  expect(value.style.overflowWrap).toBe("anywhere");
  expect(screen.getByTestId("grid").style.gridTemplateColumns).toBe("repeat(auto-fit, minmax(11rem, 1fr))");
  expect(screen.getByRole("link", { name: "Open goals: 3. All goals" }).getAttribute("href")).toBe("/goals");
});

// The pages that still draw a tile of their own. The list only shrinks: draw a StatTile in a StatGrid.
const NOT_MOVED = new Set(["features/performance/KeyNumbers.tsx", "features/performance/Leaderboard.tsx", "features/overview/Overview.tsx"]);

test("a page's leading numbers are StatTiles", () => {
  const own = Object.entries(sources)
    .filter(([path, text]) => !/\.test\./.test(path) && !path.endsWith("/components/StatTile.tsx") && /tt="uppercase" fw=\{600\}/.test(text))
    .map(([path]) => path.replace("/src/", ""));
  expect(own.filter((path) => !NOT_MOVED.has(path)), "draw a StatTile (components/StatTile.tsx)").toEqual([]);
  expect([...NOT_MOVED].filter((path) => !own.includes(path)), "take what has moved out of NOT_MOVED").toEqual([]);
});
