// Created by the meta-harness in run t-e5c6346d9d97:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { TicketText } from "../../components/TicketText";
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import { Anchor, Modal, Stack, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { refLabel, type IssueProgress } from "../../api";
import { Said } from "../../components/Said";
import { IssueLink } from "../../components/ui";

// What a box opens is the planner's rule, served as `opens` on each issue (planner/board.py): its task, its
// parts, or why it has no task yet. The Board, the Graph and the Table read that field and nothing else.
export type Opener = {
  // Opens the panel for an issue, by its ref.
  show: (ref: string) => void;
  // The issue's served row, for a link that opens the panel of an issue other than its own.
  of: (ref: string) => IssueProgress | undefined;
};

const NONE: Opener = { show: () => undefined, of: () => undefined };
const Opens = createContext<Opener>(NONE);

// The panel for an issue whose box opens no task: the parts of a split issue, or why it waits.
function Panel({ issue, by, onClose }: { issue: IssueProgress; by: (ref: string) => IssueProgress | undefined; onClose: () => void }) {
  const opens = issue.opens;
  const name = (ref: string) => by(ref)?.title || refLabel(ref);
  const inPlace = `Muxxy works on these parts in place of ${refLabel(issue.ref)}.`;
  return (
    <Modal
      opened
      onClose={onClose}
      transitionProps={{ duration: 0 }}
      title={opens?.kind === "parts" ? `The parts of ${refLabel(issue.ref)}` : `${refLabel(issue.ref)} has no task yet`}
    >
      {opens?.kind === "parts" ? (
        <Stack gap="xs" data-testid="opens-parts">
          <Text size="sm"><TicketText>{inPlace}</TicketText></Text>
          {opens.parts.map((part) => (
            <Text key={part.ref} size="sm" component="div">
              {part.task_id ? (
                <Anchor component={Link} to={`/tasks/${part.task_id}`} size="sm">{name(part.ref)}</Anchor>
              ) : (
                <>{name(part.ref)} <Text span size="sm" c="dimmed">(no task yet)</Text></>
              )}
              {" "}<IssueLink issueRef={part.ref} mono />
            </Text>
          ))}
        </Stack>
      ) : opens?.kind === "waiting" ? (
        <Stack gap="xs" data-testid="opens-waiting">
          <Text size="sm" component="div"><Said raw={opens.why || "Muxxy has not made a task for this issue yet."} /></Text>
          {opens.waits_for.length > 0 && (
            <>
              <Text size="sm" fw={600}>It waits for:</Text>
              {opens.waits_for.map((ref) => (
                <Text key={ref} size="sm" component="div">{by(ref)?.title ? `${by(ref)!.title} ` : ""}<IssueLink issueRef={ref} mono /></Text>
              ))}
            </>
          )}
        </Stack>
      ) : null}
    </Modal>
  );
}

// Holds the panel for the issues given and lets any box or link inside it open one. A function as children gets\
// the opener, for a page that draws its boxes itself.
export function IssueOpensProvider({ issues, children }: { issues: IssueProgress[]; children: ReactNode | ((opener: Opener) => ReactNode) }) {
  const [shown, setShown] = useState<string | null>(null);
  const byRef = useMemo(() => new Map(issues.map((i) => [i.ref, i])), [issues]);
  const of = useCallback((ref: string) => byRef.get(ref), [byRef]);
  const value = useMemo<Opener>(() => ({ show: setShown, of }), [of]);
  const issue = shown ? byRef.get(shown) : undefined;
  return (
    <Opens.Provider value={value}>
      {typeof children === "function" ? children(value) : children}
      {issue && <Panel issue={issue} by={of} onClose={() => setShown(null)} />}
    </Opens.Provider>
  );
}

export function useIssueOpens(): Opener {
  return useContext(Opens);
}

// Whether an issue's box opens the panel and not a task's page.
export function opensPanel(issue: Pick<IssueProgress, "opens">): boolean {
  return issue.opens?.kind === "parts" || issue.opens?.kind === "waiting";
}

// The task page an issue's box opens, or null when it opens the panel.
export function opensTask(issue: Pick<IssueProgress, "opens">): string | null {
  return issue.opens?.kind === "task" ? `/tasks/${issue.opens.task_id}` : null;
}
