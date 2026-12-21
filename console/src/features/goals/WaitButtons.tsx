import { Fragment } from "react";
import { TicketText } from "../../components/TicketText";
import { Group } from "@mantine/core";
import type { Action } from "../../action";
import type { PlanQuestion } from "../../api";
import { CommandButton } from "../../components/CommandButton";
import { IssueLink } from "../../components/ui";
import { issueUrl } from "../trackers/refs";
import { PLAN } from "./planCommands";
import { sayEach } from "./sayEach";

// A plan's sentence about an issue outside the goal, with each issue it names as a link to its tracker. The service
// says which words name which issue, so no page looks for keys in the text.
export function WaitSays({ says, links = [] }: { says: string; links?: { ref: string; name: string }[] }) {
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

// The buttons of a plan's question about an issue in no goal that its tasks wait on: add it to the goal, or start
// without it. The Plan tab, Needs you and the goal's banner draw these same ones, as the service serves them
// (planner/plan_questions.py). Neither starts a planning run, so none names a price.
export function WaitButtons({ goalId, question, action, onDone }: { goalId: string; question: PlanQuestion; action?: Action; onDone?: () => void }) {
  const given = { goal: goalId, issue: question.ref ?? "" };
  const done = (answer: { said?: string[] }) => {
    sayEach(answer.said);
    onDone?.();
  };
  return (
    <Group gap="xs" wrap="wrap" data-testid="wait-buttons">
      {question.buttons.map((button, i) => {
        const look = { size: "xs", color: i === 0 ? "teal" : undefined, variant: i === 0 ? "light" : "default" } as const;
        if (button.action === "add_waited") return <CommandButton key={button.action} command={PLAN.add_waited} given={given} label={button.label} doing="Adding…" action={action} onDone={done} {...look} />;
        if (button.action === "start_without") return <CommandButton key={button.action} command={PLAN.start_without} given={given} label={button.label} doing="Saving…" action={action} onDone={done} {...look} />;
        return null;
      })}
    </Group>
  );
}
