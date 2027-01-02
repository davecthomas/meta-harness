import { useState } from "react";
import { Anchor, Box, List } from "@mantine/core";
import type { Action, Run } from "../../action";
import type { GoalPlan, PlanQuestion } from "../../api";
import { ActionButton } from "../../components/ActionButton";
import { moneyShort } from "../../display";
import { QuestionButtons, QuestionSays, type GapRuns } from "../goals/QuestionButtons";
import { SHOWN_BEFORE_COUNTING } from "./ReviewFindings";
import { Notice } from "../../components/Notice";

// What a plan asks its owner. The service decides the questions, their buttons and their words
// (planner/plan_questions.py), and QuestionButtons draws the buttons; this lists the questions.

// What the page runs for a question: what each of a gap's buttons runs, or settles every gap as planned.
export interface Answers extends GapRuns {
  goalId: string;
  onSettleAll: (gaps: string[], run: Run) => Promise<unknown>;
}

// The plan's questions, and the label of the button that settles every gap as planned ("" for none). A planner older
// than the questions serves the plan's gaps alone, whose buttons are then worked out as that planner's console did.
export function questionsOf(plan: GoalPlan | null): { questions: PlanQuestion[]; settleAll: string } {
  const served = plan?.decision?.questions;
  if (served) return { questions: served, settleAll: plan?.decision?.settle_all ?? "" };
  const gaps = plan?.decision?.planning ? plan.plan?.gaps ?? [] : [];
  const again = plan?.planning_usd ? ` (up to ${moneyShort(plan.planning_usd)})` : "";
  return { questions: gaps.map((gap) => ofGap(gap, plan?.plan?.gap_choices?.[gap] ?? [], again)), settleAll: gaps.length > 1 ? "All fine as planned" : "" };
}

function ofGap(gap: string, choices: string[], again: string): PlanQuestion {
  const offered = choices.length >= 2;
  return {
    key: `gap:${gap}`,
    kind: "gap",
    says: gap,
    gap,
    buttons: [
      { action: "settle_gap", label: offered ? `${choices[0]}, as planned` : "Fine as planned" },
      ...(offered ? choices.slice(1) : []).map((answer) => ({ action: "answer_gap" as const, label: answer, answer })),
      { action: "write_answer", label: offered ? "Something else" : "Change it" },
    ],
    send: `Send to the planner${again}`,
    note: offered ? `If you pick any answer but the first, the planner writes the plan again${again}.` : "",
  };
}

const TITLE = "Read these before you decide";

// The questions, a few at most in view, inside the decision's own box and over its buttons (DecisionBar), so they are
// read before the plan is approved. Not every one is a question, so the list is not called that.
// answers: what each button runs. None for a reader who may not change the goal, who sees no button.
export function Questions({ questions, settleAll = "", action, answers }: { questions: PlanQuestion[]; settleAll?: string; action?: Action; answers?: Answers }) {
  const [all, setAll] = useState(false);
  if (!questions.length) return null;
  const shown = all ? questions : questions.slice(0, SHOWN_BEFORE_COUNTING);
  const list = (
    <>
      <List size="sm" spacing={4}>
        {/* Keyed by the question, so an answer typed on one stays when another is settled. */}
        {shown.map((question) => (
          <List.Item key={question.key}>
            <QuestionSays says={question.says} links={question.links} />
            {answers && question.buttons.length > 0 && <Box mt={4}><QuestionButtons goalId={answers.goalId} question={question} action={action} gaps={answers} /></Box>}
          </List.Item>
        ))}
      </List>
      {questions.length > shown.length && <Anchor component="button" size="sm" mt={4} onClick={() => setAll(true)}>Show the other {questions.length - shown.length}</Anchor>}
    </>
  );
  // A reader who may not change the goal reads the questions, and its owner answers them.
  if (!answers) return <Notice tone="warning" p="sm" title={TITLE} data-testid="plan-questions" action={{ none: "elsewhere" }}>{list}</Notice>;
  const gaps = questions.flatMap((question) => (question.gap && question.buttons.some((button) => button.action === "settle_gap") ? [question.gap] : []));
  return (
    <Notice
      tone="warning"
      p="sm"
      title={TITLE}
      data-testid="plan-questions"
      action={
        <>
          <Box w="100%">{list}</Box>
          {settleAll && <ActionButton size="xs" variant="default" action={action} doing="Saving…" run={(run) => answers.onSettleAll(gaps, run)}>{settleAll}</ActionButton>}
        </>
      }
    />
  );
}
