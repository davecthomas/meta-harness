import { render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { expect, test } from "vitest";
import { theme } from "../theme";
import { briefly, type PlainLines } from "../plainLines";
import { FindingCard } from "./FindingCard";

const LINES: PlainLines = { purpose: "It counts every item once.", problem: "The last item is left out.", fix: "Count the last item too.", plain_ok: true };
const EVIDENCE = "`total` skips `items[-1]`.";
const HREF = "https://github.com/o/r/blob/abc/a.py#L3";

function card(props: Partial<Parameters<typeof FindingCard>[0]> = {}) {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <FindingCard finding={LINES} at={{ path: "a.py", line: 3, href: HREF }} about="code" {...props}>{EVIDENCE}</FindingCard>
      </MemoryRouter>
    </MantineProvider>,
  );
  const drawn = screen.getByTestId("review-finding");
  return { drawn, fold: within(drawn).getByText("More detail").closest("details") as HTMLDetailsElement };
}

test("a finding opens in its three plain lines, with its evidence closed under More detail", () => {
  const { drawn, fold } = card({ kind: "Risk" });
  const [purpose, problem, fix] = within(drawn).getAllByTestId("plain-line").map((line) => line.textContent);
  expect(purpose).toBe("What it is for: It counts every item once.");
  expect(problem).toBe("The problem: The last item is left out. Read this part of the code");
  expect(fix).toBe("Suggested fix: Count the last item too.");
  expect(fold.open).toBe(false);
  for (const held of ["Risk", "a.py:3", EVIDENCE]) expect(fold.textContent).toContain(held);
});

test("a question asks for a choice, and its link opens that part of the document", () => {
  const { drawn } = card({ asks: true, about: "document" });
  expect(within(drawn).getAllByTestId("plain-line")[2].textContent).toBe("Your choice: Count the last item too.");
  const link = within(drawn).getByRole("link", { name: "Read this part of the document" });
  expect([link.getAttribute("href"), link.getAttribute("target")]).toEqual([HREF, "_blank"]);
});

test.each([
  ["no plain lines", {}, 0],
  ["lines that failed the check", { ...LINES, plain_ok: false }, 3],
])("a finding with %s shows its evidence open", (_name, finding, lines) => {
  const { drawn, fold } = card({ finding });
  expect(within(drawn).queryAllByTestId("plain-line")).toHaveLength(lines);
  expect(fold.open).toBe(true);
  expect(fold.textContent).toContain(EVIDENCE);
  expect(within(fold).getByRole("link", { name: "a.py:3" }).getAttribute("href")).toBe(HREF);
});

test("a finding in a place with no page to open says where it is and links nothing", () => {
  const { drawn, fold } = card({ at: { path: null, line: 12 } });
  expect(within(drawn).queryByRole("link")).toBeNull();
  expect(fold.textContent).toContain("Line 12");
});

test("a line about a finding says its problem in plain words, and its evidence when those failed", () => {
  expect(briefly(LINES, EVIDENCE)).toBe("The last item is left out.");
  expect(briefly({ ...LINES, plain_ok: false }, EVIDENCE)).toBe(EVIDENCE);
  expect(briefly({}, EVIDENCE)).toBe(EVIDENCE);
});
