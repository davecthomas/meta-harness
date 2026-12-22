import { useState } from "react";
import { TicketText } from "../../components/TicketText";
import { Alert, Anchor, Button, Group, List, Stack, Text, TextInput } from "@mantine/core";
import type { Action, Run } from "../../action";
import type { GoalPlan, PlanQuestion } from "../../api";
import { ActionButton } from "../../components/ActionButton";
import { moneyShort } from "../../display";
import { WaitButtons, WaitSays } from "../goals/WaitButtons";
import { SHOWN_BEFORE_COUNTING } from "./ReviewFindings";

// What a plan asks its owner. The service decides the questions, their buttons and their words
// (planner/plan_questions.py); this draws them and runs each button.

// What the page runs for a question: sends an answer to the planner, settles one gap as planned, or settles them all.
export interface Answers {
  goalId: string;
  onSend: (gap: string, answer: string, run: Run) => Promise<unknown>;
  onSettle: (gap: string, run: Run) => Promise<unknown>;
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

// A gap that says the work is already in the repository (planner/plans.py ALREADY_DONE) is a finding, not a question:
// nothing in the plan changes it, so it offers no button.
const FOUND_DONE = /^already done:/i;

// The questions, a few at most in view, inside the decision's own box and over its buttons (DecisionBar), so they are
// read before the plan is approved. Not every one is a question, so the list is not called that.
// answers: what each button runs. None for a reader who may not change the goal, who sees no button.
export function Questions({ questions, settleAll = "", action, answers }: { questions: PlanQuestion[]; settleAll?: string; action?: Action; answers?: Answers }) {
  const [all, setAll] = useState(false);
  if (!questions.length) return null;
  const shown = all ? questions : questions.slice(0, SHOWN_BEFORE_COUNTING);
  const gaps = questions.flatMap((question) => (question.gap && !FOUND_DONE.test(question.gap) ? [question.gap] : []));
  return (
    <Alert color="yellow" variant="light" p="sm" title="Read these before you decide" data-testid="plan-questions">
      <List size="sm" spacing={4}>
        {/* Keyed by the question, so an answer typed on one stays when another is settled. */}
        {shown.map((question) => (
          <List.Item key={question.key}>
            <WaitSays says={question.says} links={question.links} />
            {answers && !(question.gap && FOUND_DONE.test(question.gap)) && (question.kind === "wait" ? (
              <Stack mt={4}><WaitButtons goalId={answers.goalId} question={question} action={action} /></Stack>
            ) : (
              <GapButtons question={question} gap={question.gap ?? question.says} action={action} answers={answers} />
            ))}
          </List.Item>
        ))}
      </List>
      {questions.length > shown.length && <Anchor component="button" size="sm" mt={4} onClick={() => setAll(true)}>Show the other {questions.length - shown.length}</Anchor>}
      {answers && settleAll && (
        <Group justify="flex-end" mt={6}>
          <ActionButton size="xs" variant="default" action={action} doing="Saving…" run={(run) => answers.onSettleAll(gaps, run)}>{settleAll}</ActionButton>
        </Group>
      )}
    </Alert>
  );
}

// What an operator does about one gap. The planner has usually decided something and said so, so the answer most often
// is yes: one press settles it, while the plan can be approved as it stands. Any other answer plans again with it.
// The last button opens a field for an operator who wants what no button says.
function GapButtons({ question, gap, action, answers }: { question: PlanQuestion; gap: string; action?: Action; answers: Answers }) {
  // While another of the plan's controls runs, the buttons that only open or close the answer field wait too.
  const busy = !!action?.busy;
  const [changing, setChanging] = useState(false);
  const [answer, setAnswer] = useState("");
  const text = answer.trim();
  if (!changing) {
    return (
      <Stack gap={2} mt={4}>
        <Group gap="xs" wrap="wrap" data-testid="question-answers">
          {question.buttons.map((button, i) => {
            const look = { size: "xs", variant: i === 0 ? "filled" : "default" } as const;
            if (button.action === "settle_gap") return <ActionButton key={button.label} action={action} doing="Saving…" run={(run) => answers.onSettle(gap, run)} {...look}>{button.label}</ActionButton>;
            if (button.action === "answer_gap") return <ActionButton key={button.label} action={action} doing="Sending…" run={(run) => answers.onSend(gap, button.answer ?? button.label, run)} {...look}>{button.label}</ActionButton>;
            if (button.action === "write_answer") return <Button key={button.label} disabled={busy} onClick={() => setChanging(true)} {...look}>{button.label}</Button>;
            return null;
          })}
        </Group>
        {question.note && <Text size="xs" c="dimmed"><TicketText>{question.note}</TicketText></Text>}
      </Stack>
    );
  }
  return (
    <Group gap="xs" mt={4} wrap="wrap" align="flex-end">
      <TextInput size="xs" style={{ flex: "1 1 220px" }} aria-label={`What to change: ${gap}`} placeholder="What you want instead" autoFocus value={answer} onChange={(event) => setAnswer(event.currentTarget.value)} />
      <ActionButton size="xs" variant="default" action={action} disabled={!text} doing="Sending…" run={(run) => answers.onSend(gap, text, run)}>{question.send ?? "Send to the planner"}</ActionButton>
      <Button size="xs" variant="subtle" color="gray" disabled={busy} onClick={() => { setChanging(false); setAnswer(""); }}>Cancel</Button>
    </Group>
  );
}
