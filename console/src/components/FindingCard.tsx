import type { ReactNode } from "react";
import { Anchor, Badge, Group, Paper, Stack, Text } from "@mantine/core";
import type { PlainLines } from "../plainLines";
import { Details } from "./Said";
import { TicketText } from "./TicketText";

// Where a finding is: its file and line, and the page that shows them (codeHost.ts fileUrl) when there is one.
export interface At {
  path?: string | null;
  line?: number | null;
  href?: string | null;
}

function Where({ path, line, href }: At) {
  const place = path ? `${path}${line ? `:${line}` : ""}` : line ? `Line ${line}` : "";
  if (!place) return null;
  return href ? (
    <Anchor href={href} target="_blank" rel="noreferrer" ff="monospace" size="xs">{place}</Anchor>
  ) : (
    <Text span ff="monospace" size="xs">{place}</Text>
  );
}

// One finding of a review, drawn the same wherever a person reads it: what the work is for, the problem and the fix
// in plain words, a link to the part it is about, and the reviewer's evidence whole under More detail (children). More
// detail starts open when the plain lines are missing or failed their check, so the evidence is never a click away
// from a reader who has nothing plainer.
// asks: the finding is a question, so its last line is the reader's choice. about: what the link opens. kind: what the
// reviewer called it. The page's own parts: marks over the lines (a plan's tasks, how the finding ended), lead before
// them (a checkbox) and action beside them (a button). over: the finding was dismissed. answered: the answer a question
// was given and by whom, as the service says it.
export function FindingCard({ finding, about, at = {}, asks = false, answered, kind, marks, lead, action, over = false, testId = "review-finding", children }: {
  finding: PlainLines;
  about: "document" | "code";
  at?: At;
  asks?: boolean;
  answered?: string;
  kind?: string;
  marks?: ReactNode;
  lead?: ReactNode;
  action?: ReactNode;
  over?: boolean;
  testId?: string;
  children: ReactNode;
}) {
  const struck = over ? "line-through" : undefined;
  const line = (label: string, text: string | undefined, link?: ReactNode) =>
    text ? (
      <Text size="sm" style={{ overflowWrap: "anywhere" }} data-testid="plain-line">
        <Text span inherit fw={600}>{label}:</Text> <Text span inherit td={struck}><TicketText>{text}</TicketText></Text>{link}
      </Text>
    ) : null;
  return (
    <Paper withBorder p="sm" radius="md" data-testid={testId} opacity={over ? 0.6 : 1}>
      <Group align="flex-start" wrap="nowrap" gap="sm">
        {lead}
        <Group justify="space-between" align="flex-start" wrap="wrap" gap="sm" style={{ flex: 1, minWidth: 0 }}>
          <Stack gap={4} style={{ flex: "1 1 320px", minWidth: 0 }}>
            {marks && <Group gap={6}>{marks}</Group>}
            {line("What it is for", finding.purpose)}
            {line("The problem", finding.problem, at.href && <> <Anchor inherit href={at.href} target="_blank" rel="noreferrer">Read this part of the {about}</Anchor></>)}
            {line(asks ? "Your choice" : "Suggested fix", finding.fix)}
            {answered && <Text size="sm" fw={600} data-testid="finding-answered"><TicketText>{answered}</TicketText></Text>}
            <Details label="More detail" open={!finding.plain_ok} drawn>
              {(kind || at.path || at.line) && (
                <Group gap={6}>
                  {kind && <Badge variant="light" color="red" tt="none" radius="sm">{kind}</Badge>}
                  <Where {...at} />
                </Group>
              )}
              <Text size="sm" component="div" td={struck} style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{children}</Text>
            </Details>
          </Stack>
          {action}
        </Group>
      </Group>
    </Paper>
  );
}
