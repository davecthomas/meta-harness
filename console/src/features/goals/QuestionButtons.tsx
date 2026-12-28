import { Fragment, useState } from "react";
import { TicketText } from "../../components/TicketText";
import { Button, Group, Stack, Text, Textarea } from "@mantine/core";
import { useAction, type Action, type Run } from "../../action";
import type { PlanQuestion } from "../../api";
import { ActionButton } from "../../components/ActionButton";
import { ButtonLines } from "../../components/ButtonLines";
import { CommandButton } from "../../components/CommandButton";
import { IssueLink } from "../../components/ui";
import { issueUrl } from "../trackers/refs";
import { GOAL } from "./goalCommands";
import { PLAN } from "./planCommands";
import { sayEach } from "./sayEach";

// What a question says, with each issue it names as a link to its tracker. The service says which words name which
// issue, so no page looks for keys in the text.
export function QuestionSays({ says, links = [] }: { says: string; links?: { ref: string; name: string }[] }) {
  const named = links.filter((link) => link.name && issueUrl(link.ref) && says.includes(link.name));
  if (!named.length) return <TicketText>{says}</TicketText>;
  // The longest name first, so VL-12 is never found inside VL-120.
  const names = [...named].sort((a, b) => b.name.length - a.name.length);
  const parts: { text: string; ref?: string }[] = [];
  let rest = says;
  while (rest) {
    const next = names.map((link) => ({ ...link, at: rest.indexOf(link.name) })).filter((link) => link.at >= 0).sort((a, b) => a.at - b.at || b.name.length - a.name.length)[0];
    if (!next) break;
    if (next.at) parts.push({ text: rest.slice(0, next.at) });
    parts.push({ text: next.name, ref: next.ref });
    rest = rest.slice(next.at + next.name.length);
  }
  if (rest) parts.push({ text: rest });
  return <>{parts.map((part, i) => <Fragment key={i}>{part.ref ? <IssueLink issueRef={part.ref} /> : <TicketText>{part.text}</TicketText>}</Fragment>)}</>;
}

// What the plan's page runs for a gap: sends an answer to the planner, or settles the gap as planned.
export interface GapRuns {
  onSend: (gap: string, answer: string, run: Run) => Promise<unknown>;
  onSettle: (gap: string, run: Run) => Promise<unknown>;
}

// How a question's first button stands out, by its kind. The rest have the default look, and so do all the answers of a
// document's question when the review recommends none: one that stood out would read as recommended.
const FIRST = {
  gap: { variant: "filled" },
  wait: { variant: "light", color: "teal" },
  document: { variant: "filled" },
} as const;

// The buttons that answer one question a goal asks its owner, as the service serves them, the best first: a gap of its
// plan or an issue the plan waits on (planner/plan_questions.py), or a question of its document's review
// (planner/document_questions.py). Every page that shows a question draws these. What an answer changes is a line over
// the buttons, and the one the review recommends is marked there with why. The button that opens a field is for an owner
// who wants what no other button says.
// action: the page's own useAction, when it holds other controls back while an answer is sent. gaps: what the plan's
// page runs for a gap, which is asked on that page alone.
export function QuestionButtons({ goalId, question, action: given, gaps, onDone }: { goalId: string; question: PlanQuestion; action?: Action; gaps?: GapRuns; onDone?: () => void }) {
  // A question takes one answer, so its buttons share one action: while one is sent, the others wait.
  const own = useAction();
  const action = given ?? own;
  const [writing, setWriting] = useState(false);
  const [typed, setTyped] = useState("");
  const text = typed.trim();
  const gap = question.gap ?? question.says;
  const waited = { goal: goalId, issue: question.ref ?? "" };
  const settled = (answer: { said?: string[] }) => {
    sayEach(answer.said);
    onDone?.();
  };
  const about = { goal: goalId, finding: question.finding };
  const sent = { doing: "Sending…", action, onDone: () => onDone?.() };
  const leads = question.kind !== "document" || question.buttons.length === 1 || Boolean(question.buttons[0]?.recommended);
  if (writing) {
    const ofDocument = question.kind === "document";
    return (
      // The field fills the width its page gives the question and grows with the answer, so a pasted one shows whole.
      // Its two buttons share the row under it, and the second goes under the first on a page too narrow for both.
      <Stack gap="xs" w="100%" data-testid="typed-answer">
        <Textarea autosize minRows={2} maxRows={12} aria-label={ofDocument ? "Your answer" : `What to change: ${gap}`} placeholder={ofDocument ? "Your answer" : "What you want instead"} autoFocus value={typed} onChange={(event) => setTyped(event.currentTarget.value)} />
        <Group gap="xs" wrap="wrap" data-testid="typed-answer-buttons">
          {ofDocument ? (
            <CommandButton command={GOAL.write_answer} given={{ ...about, words: text }} label={question.send} size="xs" variant="default" disabled={!text} {...sent} />
          ) : (
            <ActionButton size="xs" variant="default" action={action} disabled={!text} doing="Sending…" run={(run) => gaps?.onSend(gap, text, run)}>{question.send ?? "Send to the planner"}</ActionButton>
          )}
          <Button size="xs" variant="subtle" color="gray" disabled={action.busy} onClick={() => { setWriting(false); setTyped(""); }}>Cancel</Button>
        </Group>
      </Stack>
    );
  }
  return (
    <Stack gap={question.buttons.some((button) => button.changes || button.recommended) ? "xs" : 2}>
      <ButtonLines lines={question.buttons.map(({ label, changes, recommended, why }) => ({ label, says: changes, recommended, why }))} />
      <Group gap="xs" wrap="wrap" data-testid={question.kind === "wait" ? "wait-buttons" : "question-answers"}>
        {question.buttons.map((button, i) => {
          const { label } = button;
          const at = `${i}:${label}`;
          const look = { size: "xs", ...(i === 0 && leads ? FIRST[question.kind] : { variant: "default" }) } as const;
          switch (button.action) {
            case "settle_gap":
              return gaps && <ActionButton key={at} action={action} doing="Saving…" run={(run) => gaps.onSettle(gap, run)} {...look}>{label}</ActionButton>;
            case "answer_gap":
              return gaps && <ActionButton key={at} action={action} doing="Sending…" run={(run) => gaps.onSend(gap, button.answer ?? label, run)} {...look}>{label}</ActionButton>;
            case "add_waited":
              return <CommandButton key={at} command={PLAN.add_waited} given={waited} label={label} doing="Adding…" action={action} onDone={settled} {...look} />;
            case "start_without":
              return <CommandButton key={at} command={PLAN.start_without} given={waited} label={label} doing="Saving…" action={action} onDone={settled} {...look} />;
            case "choose_answer":
              return <CommandButton key={at} command={GOAL.choose_answer} given={{ ...about, option: button.option }} label={label} {...sent} {...look} />;
            // While another control of the page runs, the button that only opens the field waits too.
            case "write_answer":
              return <Button key={at} disabled={action.busy} onClick={() => setWriting(true)} {...look}>{label}</Button>;
            default:
              return null;
          }
        })}
      </Group>
      {question.note && <Text size="xs" c="dimmed"><TicketText>{question.note}</TicketText></Text>}
    </Stack>
  );
}
