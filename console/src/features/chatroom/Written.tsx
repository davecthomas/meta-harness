import { List, Stack, Text } from "@mantine/core";
import type { ReactNode } from "react";
import { PartTitle } from "../../components/ui";
import { date } from "../../display";
import type { Made, Written } from "./api";

// The parts of a decision the ADR agent wrote, as the decision form and a decision to approve both draw them.

export function Part({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Stack gap={4}>
      <PartTitle>{title}</PartTitle>
      {children}
    </Stack>
  );
}

const made = (one: Made) => `A decision of ${date(one.decided_at)}: ${one.title}`;
const inFile = (written: Written, line: string) => `A line of ${written.file}: ${line}`;

// Where in the repo's rules file the rule goes.
export const under = ({ file, heading }: Written) => heading ? `${file}, under ${heading}` : file;

// Each decision and line of the rules file it goes against. always: the proposal takes that decision's place already.
export function goesAgainst(written: Written): { key: string; says: string; always: boolean }[] {
  return [
    ...written.decisions.map((one) => ({ key: one.id, says: made(one), always: one.replaced })),
    ...written.lines.map((line) => ({ key: line.text, says: inFile(written, line.text), always: false })),
  ];
}

// What to settle before it, or what says it already.
export function RestsOn({ written }: { written: Written }) {
  const { question, said_by: said } = written;
  return (
    <>
      {question && <Part title="Settle this first"><Text size="sm">{question}</Text></Part>}
      {said && <Part title="Already decided"><Text size="sm">{said.decision ? made(said.decision) : inFile(written, said.line ?? "")}</Text></Part>}
    </>
  );
}

export function Rule({ written, repo, title }: { written: Written; repo: string; title: string }) {
  return (
    <>
      <Part title={title}><Text size="sm" className="chat-text chat-quote">{written.rule}</Text></Part>
      {written.unread && <Text size="sm">No coding task has read {repo}'s rules file yet, so the ADR agent wrote this without it.</Text>}
    </>
  );
}

export function Weighed({ written, title }: { written: Written; title: string }) {
  if (!written.points.length) return null;
  return (
    <Part title={title}>
      <List size="sm" spacing={4}>{written.points.map((point) => <List.Item key={point}>{point}</List.Item>)}</List>
    </Part>
  );
}
