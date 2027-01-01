// Created by the meta-harness in run t-e5c6346d9d97:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { TicketText } from "../../components/TicketText";
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import { Anchor, Modal, Stack, Text } from "@mantine/core";
import { Link, useSearchParams } from "react-router-dom";
import { api, refLabel, type IssueProgress } from "../../api";
import { ReadFailed } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { IssueLink } from "../../components/ui";
import { useData } from "../../data";
import { useNeedsYou } from "../overview/needsYou";
import type { MovedIssue } from "./api";
import { ISSUE_PARAM } from "./issueAddress";
import { NeedButton } from "./needActions";

// What a box opens is the planner's rule, served as `opens` on each issue (planner/board.py): the page its card goes
// to, or the panel, which lists a split issue's parts or says what moves an issue that has not started. The Board and
// the Table read that field through opensTask and opensPanel, and nothing else.
export type Opener = {
  // Opens the panel for an issue, by its ref.
  show: (ref: string) => void;
  // The issue's served row, for a link that opens the panel of an issue other than its own.
  of: (ref: string) => IssueProgress | undefined;
};

const NONE: Opener = { show: () => undefined, of: () => undefined };
const Opens = createContext<Opener>(NONE);

// The button of the need that moves an issue that is not built yet, found by its key in the one list every page reads.
// It is drawn away from the goal's page: what it opens takes the panel's place.
function PanelNeed({ needKey }: { needKey: string }) {
  const need = useNeedsYou().items?.find((item) => item.need.key === needKey)?.need;
  if (!need) return null;
  return <NeedButton need={need} planning={false} goalId={need.goal_id} label={need.label} onDone={() => undefined} away onIssue />;
}

// A direct link opens the issue itself even when its card would open a task's page, which "Open task" then goes to.
function Panel({ issue, by, onClose, linked = false }: { issue: IssueProgress; by: Opener["of"]; onClose: () => void; linked?: boolean }) {
  const opens = issue.opens;
  const task = opensTask(issue);
  const name = (ref: string) => by(ref)?.title || refLabel(ref);
  const inPlace = `Muxxy works on these parts in place of ${refLabel(issue.ref)}.`;
  return (
    <Modal
      opened
      onClose={onClose}
      transitionProps={{ duration: 0 }}
      title={linked ? refLabel(issue.ref) : opens?.kind === "parts" ? `The parts of ${refLabel(issue.ref)}` : task ? refLabel(issue.ref) : `${refLabel(issue.ref)} has not started`}
    >
      {linked && (
        <Stack gap="xs" mb="sm" style={{ overflowWrap: "anywhere" }}>
          {issue.title && <Text fw={600}>{issue.title}</Text>}
          <Text size="sm">{issue.ref} · {issue.tracker_status || issue.state}</Text>
        </Stack>
      )}
      {/* An issue whose planning starts while its panel is open links its page here. */}
      {task && <Anchor component={Link} to={task} size="sm">Open task</Anchor>}
      {opens?.kind === "parts" ? (
        <Stack gap="xs" data-testid="opens-parts">
          <Text size="sm"><TicketText>{inPlace}</TicketText></Text>
          {opens.parts.map((part) => {
            const page = pageOf(part);
            return (
              <Text key={part.ref} size="sm" component="div">
                {page ? (
                  <Anchor component={Link} to={page} size="sm">{name(part.ref)}</Anchor>
                ) : (
                  <>{name(part.ref)} <Text span size="sm" c="dimmed">(not started)</Text></>
                )}
                {" "}<IssueLink issueRef={part.ref} mono />
              </Text>
            );
          })}
        </Stack>
      ) : opens?.kind === "waiting" ? (
        <Stack gap="xs" data-testid="opens-waiting">
          <Text size="sm" component="div"><Said served={opens.said} raw={opens.why || "Muxxy has not started this issue yet."} /></Text>
          {opens.need_key && <PanelNeed needKey={opens.need_key} />}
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

// Look up the exact ref in all the goal's issues, including ones off the current page or without a card.
// The address owns the selection, so Back, a reload and a late answer all show the same issue.
export function LinkedIssue({ goalId, byRef, moved, error }: {
  goalId: string;
  byRef: ReadonlyMap<string, IssueProgress> | null;
  moved: MovedIssue[];
  error: string | null;
}) {
  const [search, setSearch] = useSearchParams();
  const ref = search.get("tab") === "work" && search.get(ISSUE_PARAM);
  const issue = ref && byRef?.get(ref);
  const removed = useData(ref && byRef && !issue ? api.removedIssues(goalId) : null);
  if (!ref) return null;
  const close = () => {
    const next = new URLSearchParams(search);
    next.delete(ISSUE_PARAM);
    setSearch(next, { replace: true });
  };
  if (issue) return <Panel linked issue={issue} by={(key) => byRef?.get(key)} onClose={close} />;
  const past = moved.find((row) => row.ref === ref) ?? removed.data?.find((row) => row.ref === ref);
  const failed = removed.error || error;
  if (!past && !failed && !removed.data) return null;
  return (
    <Modal opened onClose={close} transitionProps={{ duration: 0 }} title={past ? refLabel(past.ref) : "Issue"}>
      {past?.title && <Text fw={600}>{past.title}</Text>}
      {failed && !past ? <ReadFailed what="this issue" error={failed} more={removed.more} /> : <Text size="sm">This issue is no longer in this goal.</Text>}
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

// The page a card goes to, as the planner serves it. A planner from before `to` names only the build: the fallback to
// it goes once no such planner answers.
function pageOf(card: { to?: string | null; task_id?: string | null }): string | null {
  if (card.to !== undefined) return card.to;
  return card.task_id ? `/tasks/${card.task_id}` : null;
}

// The task page an issue's box opens, or null when it opens the panel.
export function opensTask(issue: Pick<IssueProgress, "opens">): string | null {
  return issue.opens ? pageOf(issue.opens) : null;
}

// Whether an issue's box opens the panel and not a task's page.
export function opensPanel(issue: Pick<IssueProgress, "opens">): boolean {
  return opensTask(issue) === null;
}
