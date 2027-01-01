import { expect, test, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { percent } from "../display";
import { Rate, StatGrid, StatTile, type Heading } from "./StatTile";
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

// What a rate draws: its words, and the color of its arrow.
function drawn(rate: Heading): { said: string; color: string } {
  const { container, unmount } = render(<MantineProvider theme={theme}><Rate {...rate} /></MantineProvider>);
  const found = container.querySelector("[data-rate]");
  const color = /color-(\w+)|: (dimmed)/.exec(found?.querySelector("[aria-hidden]")?.getAttribute("style") ?? "");
  const answer = { said: found?.textContent ?? "", color: color?.[1] ?? color?.[2] ?? "" };
  unmount();
  return answer;
}

test("a rate under half a cent either way reads flat, and no rate draws nothing", () => {
  expect(drawn({ value: 0.004, per: "week" }).said).toBe("Flat");
  expect(drawn({ value: -0.004, per: "week" }).said).toBe("Flat");
  expect(drawn({ value: 0.005, per: "week" }).said).toBe("Rising $0.01 per week");
  expect(drawn({ value: -2.5, per: "week" }).said).toBe("Falling $2.50 per week");
  expect(drawn({ value: null, per: "week" }).said).toBe("");
});

test("a rate is green the good way and red the other, and a figure says which way is good", () => {
  // A cost: less is better.
  expect(drawn({ value: 1.5, per: "day" })).toEqual({ said: "Rising $1.50 per day", color: "red" });
  expect(drawn({ value: -1.5, per: "day" })).toEqual({ said: "Falling $1.50 per day", color: "teal" });
  // A share that is better when higher, written as the figure is.
  const more = { per: "day", show: percent, good: "up" } as const;
  expect(drawn({ ...more, value: 6.2 })).toEqual({ said: "Rising 6% per day", color: "teal" });
  expect(drawn({ ...more, value: -2.1 })).toEqual({ said: "Falling 2% per day", color: "red" });
  // Flat is whatever the figure would write as zero, so a share moves once it is half a percent per day.
  expect(drawn({ ...more, value: -0.4 }).said).toBe("Flat");
  expect(drawn({ ...more, value: 0.04 }).color).not.toMatch(/red|teal/);
});

test("a tile's rate is a line of its own between the value and the note", () => {
  const { container } = render(
    <MantineProvider theme={theme}>
      <StatGrid>
        <StatTile label="Total" value="$250.37" rate={{ value: -33.74, per: "day" }} note="Dec 19 to Dec 25" />
        <StatTile label="Daily average" value="$35.77" rate={{ value: 2, per: "day" }} />
        <StatTile label="In use" value="1 of 12" note="Right now" />
        <StatTile label="Per month" value="–" rate={{ value: null, per: "day" }} note="Too few days" />
      </StatGrid>
    </MantineProvider>,
  );
  const [total, average, now, month] = [...container.querySelectorAll(".mantine-Card-root")];
  expect(total.textContent).toBe("Total$250.37Falling $33.74 per dayDec 19 to Dec 25");
  // The note is under the rate, on a line of its own.
  expect((total.querySelector("[data-rate]")?.nextElementSibling as HTMLElement).style.display).toBe("block");
  expect(average.textContent).toBe("Daily average$35.77Rising $2.00 per day");
  // A count of right now has no rate, and its note stands as it did.
  expect(now.querySelector("[data-rate]")).toBeNull();
  expect(now.textContent).toBe("In use1 of 12Right now");
  // A rate the server could not work out leaves the note alone.
  expect(month.textContent).toBe("Per month–Too few days");
});

test("a tile shows two captioned numbers side by side, then its rate and its note", () => {
  const { container } = render(
    <MantineProvider theme={theme}>
      <StatTile label="Cost per task" values={[{ value: "$4.50", caption: "median" }, { value: "$5.67", caption: "average" }]} rate={{ value: -0.12, per: "day" }} note="12 tasks" />
    </MantineProvider>,
  );
  const tile = container.querySelector(".mantine-Card-root")!;
  expect(tile.textContent).toBe("Cost per task$4.50median$5.67averageFalling $0.12 per day12 tasks");
  // Each number is the size of a tile's one value, and may wrap like it.
  expect(screen.getByText("$5.67").style.overflowWrap).toBe("anywhere");
  expect(screen.getByText("$5.67").parentElement!.previousElementSibling!.textContent).toBe("$4.50median");
});

// A tile that opens something when pressed, with an "i" that says how its number is worked out.
function pressable() {
  const press = vi.fn();
  render(
    <MantineProvider theme={theme}>
      <StatTile label="Cost per task" value="$4.50" info="The total divided by the tasks." onClick={press} action="show it over time" />
    </MantineProvider>,
  );
  return { press, tile: screen.getByRole("button", { name: "Cost per task: show it over time" }), info: screen.getByRole("button", { name: "About Cost per task" }) };
}

test("a pressed tile opens what it opens, from a button that covers the whole card", () => {
  const { press, tile } = pressable();
  fireEvent.click(tile);
  expect(press).toHaveBeenCalledTimes(1);
  // A real button, which Enter and Space press, whose area covers the card (mh-card-link in styles.css).
  expect(tile.tagName).toBe("BUTTON");
  expect(tile.className).toContain("mh-card-link-target");
  expect(tile.closest(".mantine-Card-root")!.className).toContain("mh-card-link");
  // The "i" sits beside it, not inside it: one control never holds another.
  expect(tile.contains(screen.getByRole("button", { name: "About Cost per task" }))).toBe(false);
});

test("a pressable tile's i shows what it means, from the pointer or the keyboard, and never presses the tile", async () => {
  const { press, info } = pressable();
  fireEvent.click(info);
  fireEvent.keyDown(info, { key: "Enter" });
  fireEvent.keyDown(info, { key: " " });
  expect(press).not.toHaveBeenCalled();
  act(() => info.focus());
  expect((await screen.findByRole("tooltip")).textContent).toBe("The total divided by the tasks.");
});

// The pages that still draw a tile of their own. The list only shrinks: draw a StatTile in a StatGrid.
const NOT_MOVED = new Set(["features/performance/Leaderboard.tsx"]);

test("only the tile draws a rate's arrow, so every figure that is heading somewhere says so alike", () => {
  const own = Object.entries(sources)
    .filter(([path, text]) => !/\.test\./.test(path) && !path.endsWith("/components/StatTile.tsx") && /IconTrending(Up|Down)/.test(text))
    .map(([path]) => path.replace("/src/", ""));
  expect(own, "give the StatTile a rate (components/StatTile.tsx)").toEqual([]);
});

test("a page's leading numbers are StatTiles", () => {
  const own = Object.entries(sources)
    .filter(([path, text]) => !/\.test\./.test(path) && !path.endsWith("/components/StatTile.tsx") && /tt="uppercase" fw=\{600\}/.test(text))
    .map(([path]) => path.replace("/src/", ""));
  expect(own.filter((path) => !NOT_MOVED.has(path)), "draw a StatTile (components/StatTile.tsx)").toEqual([]);
  expect([...NOT_MOVED].filter((path) => !own.includes(path)), "take what has moved out of NOT_MOVED").toEqual([]);
});
