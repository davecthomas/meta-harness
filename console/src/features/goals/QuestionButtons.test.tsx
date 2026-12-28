import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test } from "vitest";
import type { PlanQuestion } from "../../api";
import { theme } from "../../theme";
import { QuestionButtons } from "./QuestionButtons";

afterEach(cleanup);

type Answer = PlanQuestion["buttons"][number];
const FIRST: Answer = { action: "choose_answer", label: "Only its owner", option: 1, changes: "The document names one role." };
const SECOND: Answer = { action: "choose_answer", label: "Anyone signed in", option: 2, changes: "The document names no role." };

// What the page says over a question's buttons: each line's text.
const lines = (first: Partial<Answer>) => {
  const question = { key: "document:d1-1", kind: "document", says: "Who may export it?", finding: "d1-1", buttons: [{ ...FIRST, ...first }, SECOND] } as PlanQuestion;
  render(<MemoryRouter><MantineProvider theme={theme}><QuestionButtons goalId="g-1" question={question} /></MantineProvider></MemoryRouter>);
  return [...screen.getByTestId("button-lines").children].map((line) => line.textContent);
};

test.each<[string, Partial<Answer>, string]>([
  ["with why", { recommended: true, why: "Nobody else can take a record away." }, "Only its owner: The document names one role.Recommended: Nobody else can take a record away."],
  ["with no reason", { recommended: true }, "Only its owner: The document names one role.Recommended"],
  ["with nothing it changes", { recommended: true, changes: undefined, why: "Nobody else can." }, "Only its ownerRecommended: Nobody else can."],
  // Muxxy wrote these answers for a reviewer who offered none, so it recommends none.
  ["of a question with no best answer", {}, "Only its owner: The document names one role."],
])("the page marks the recommended answer %s, and no other", (_, first, said) => {
  expect(lines(first)).toEqual([said, "Anyone signed in: The document names no role."]);
  // A button that stands out reads as a recommendation, so none does without one.
  const looks = screen.getAllByRole("button").map((button) => button.getAttribute("data-variant"));
  expect(looks).toEqual([first.recommended ? "filled" : "default", "default"]);
});
