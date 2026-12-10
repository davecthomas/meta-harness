// Issue sizing on the goal page: an issue's size and gaps on its card, the actions on one the planner held
// (Run anyway, Split), and the goal's strict switch. The planner sizes each issue before it becomes a task
// (src/meta_harness/planner/sizing.py): a large one is held to split, and one missing something runs with
// the gap shown, unless the goal is strict. A doubt, the model's word that the checks or paths an issue has
// fall short, is shown with its reason and holds nothing.

import { AiTyping, aiWriting } from "../../components/AiWriting";
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { Alert, Badge, Button, Group, Modal, Stack, Text, TextInput, Textarea, Tooltip } from "@mantine/core";
import { IconPlayerPlay, IconPlus, IconScissors, IconTrash } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { ApiError, api, issueUrl, refLabel, type Goal, type HeldButton, type IssueDoubt, type IssueGap, type IssueProgress, type IssueSize, type SplitDraft } from "../../api";
import { RemoveIssue } from "./RemoveIssue";
import { InlineSwitch } from "./InlineEdit";
import { SIGNED_ISSUES } from "./provenance";
import { errorText } from "../../components/ReadFailed";
import { useAction } from "../../action";
import { useLatestAction } from "./useLatestAction";

const GAP_WORDS: Record<IssueGap, string> = {
  acceptance_checks: "acceptance checks",
  paths: "a Paths: line",
  testable_outcome: "a testable outcome",
};
const DOUBT_WORDS: Record<IssueDoubt["part"], string> = {
  acceptance_checks: "Its checks may not prove the fix",
  paths: "Its paths may not cover the change",
};
const SIZE_COLORS: Record<IssueSize, string> = { small: "teal", medium: "blue", large: "orange" };
// A body names its paths on a line such as "Paths: console/src, docs", as the planner reads it.
const PATHS_LINE = /^\s*paths:\s*\S/im;
// An item under a "## Acceptance checks" heading, as the planner reads checks from an issue.
const CHECK_ITEM = /^##\s+acceptance checks\s*$(?:\n(?!#).*)*?\n\s*[-*]\s+\S/im;

// What an issue lacks, in words: "Missing acceptance checks and a Paths: line".
export function gapText(missing: IssueGap[] | undefined): string | null {
  const words = (missing ?? []).map((m) => GAP_WORDS[m] ?? m);
  if (!words.length) return null;
  const list = words.length > 1 ? `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}` : words[0];
  return `Missing ${list}`;
}

// A doubt in words, with the model's reason: "Its checks may not prove the fix: they test the old path".
export function doubtText(doubt: IssueDoubt): string {
  const words = DOUBT_WORDS[doubt.part] ?? doubt.part;
  const reason = (doubt.reason ?? "").trim().replace(/\.$/, "");
  return reason ? `${words}: ${reason}` : words;
}

// The sizing's doubts on an issue's card, one line each.
export function SizingDoubts({ issue }: { issue: IssueProgress }) {
  const doubts = issue.doubts ?? [];
  if (!doubts.length) return null;
  return (
    <Stack gap={2} data-testid="issue-doubts">
      {doubts.map((d) => <Text key={d.part} size="xs" c="dimmed">{doubtText(d)}</Text>)}
    </Stack>
  );
}

export function SizeBadge({ issue }: { issue: IssueProgress }) {
  if (!issue.size) return null;
  const badge = <Badge size="xs" variant="light" color={SIZE_COLORS[issue.size]}>{issue.size}</Badge>;
  const reasons = issue.size_reasons ?? [];
  return reasons.length ? <Tooltip label={reasons.join("; ")} multiline maw={320}>{badge}</Tooltip> : badge;
}


// The drafts a Split starts from: one per suggested title, each saying where it came from, with the held issue's
// paths on a Paths: line and its checks, for the operator to edit.
export function splitDrafts(issue: IssueProgress): SplitDraft[] {
  const titles = issue.split?.length ? issue.split : [issue.title ?? refLabel(issue.ref)];
  const paths = issue.paths?.length ? issue.paths.join(", ") : "";
  const checks = issue.checks_named?.length ? `\n\n## Acceptance checks\n\n${issue.checks_named.map((c) => `- ${c}`).join("\n")}` : "";
  const checkList = checks || "\n\n## Acceptance checks\n\n- ";
  return titles.map((title) => ({ title, body: `What to change.\n\n## Outcome\n\nWhat a reviewer sees when it is done.\n\nPaths: ${paths}${checkList}` }));
}

// What the Split window says when the split was claimed before its drafts were saved (a 409): nothing was lost yet.
export const NOT_SAVED = "Your drafts were not saved. They stay here until you close this window, so copy any you want to keep.";
// What it says while Muxxy splits the issue under it: the drafts stay, and Muxxy's split may refuse them.
export const MUXXY_CLAIMING = "Muxxy started splitting this issue. If Muxxy saves its split first, Create cannot save these drafts. They stay here until you close this window.";

// The suggested issues as drafts to edit, add to or drop, then create. Each carries the goal's label and needs a
// Paths: line. muxxySplitting: Muxxy started its own split while the window was open; the drafts stay, with a warning.
export function SplitModal(props: {
  opened: boolean;
  onClose: () => void;
  goalId: string;
  label: string | null;
  issue: IssueProgress;
  onSplit: (created: string[]) => void;
  muxxySplitting?: boolean;
}) {
  const [drafts, setDrafts] = useState<SplitDraft[]>(() => splitDrafts(props.issue));
  // The planner writes each part as a complete issue (what to change, its outcome, paths and checks); until it
  // answers, and if it cannot, the outline from the issue's suggested split stands, to fill in by hand.
  const [drafting, setDrafting] = useState(true);
  const [draftError, setDraftError] = useState<string | null>(null);
  const { busy: saving, act } = useAction();
  const drafter = useLatestAction();
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    drafter.start((run) => run(api.splitDrafts(props.goalId, props.issue.ref)).then(
      (found) => live && found.drafts.length > 0 && setDrafts(found.drafts),
      (err) => live && setDraftError(errorText(err)),
    ).finally(() => live && setDrafting(false)));
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.goalId, props.issue.ref]);
  const set = (n: number, fields: Partial<SplitDraft>) => setDrafts(drafts.map((d, i) => (i === n ? { ...d, ...fields } : d)));
  // What a part lacks to be an issue the planner runs, as the split itself checks.
  const lacks = (d: SplitDraft): string | null => {
    const missing = [!PATHS_LINE.test(d.body) && "a Paths: line", !CHECK_ITEM.test(d.body) && "an acceptance check under ## Acceptance checks"].filter(Boolean);
    return missing.length ? `Needs ${missing.join(" and ")}` : null;
  };
  const ok = !drafting && drafts.length > 0 && drafts.every((d) => d.title.trim() && !lacks(d));

  const create = () =>
    act(async (run) => {
    try {
      const made = await run(api.splitIssue(props.goalId, props.issue.ref, drafts.map((d) => ({ title: d.title.trim(), body: d.body }))));
      setError(null);
      props.onSplit(made.created);
      props.onClose();
    } catch (err) {
      const said = errorText(err);
      // A 409: the split was claimed first (by Muxxy or another person), or the goal closed. Keep the drafts.
      setError(err instanceof ApiError && err.status === 409 ? `${said.replace(/\.$/, "")}. ${NOT_SAVED}` : said);
    }
    });

  return (
    <Modal opened={props.opened} onClose={props.onClose} title={`Split ${refLabel(props.issue.ref)}`} size="xl">
      <Stack gap="md">
        <Text size="sm" c="dimmed">
          Each issue is created in {props.issue.repo}
          {props.label ? <> with the label <Badge variant="outline" tt="none" radius="sm">{props.label}</Badge>, so the goal picks it up</> : ", and the goal picks it up"}.
          Muxxy works on these parts in place of the issue you split, and closes that issue once they are all done. {SIGNED_ISSUES}
        </Text>
        {props.muxxySplitting && <Alert color="orange" variant="light" data-testid="muxxy-claiming">{MUXXY_CLAIMING}</Alert>}
        {drafting && <AiTyping>AI is drafting each part</AiTyping>}
        {draftError && <Alert color="orange" variant="light">The planner could not draft the parts: {draftError}. Fill each one in below.</Alert>}
        {drafts.map((d, n) => (
          <Stack key={n} gap={6} data-testid={`split-draft-${n}`}>
            <Group align="flex-end" gap="xs">
              <TextInput style={{ flex: 1 }} label={`Issue ${n + 1}`} maxLength={200} value={d.title} onChange={(e) => set(n, { title: e.currentTarget.value })} />
              <Button variant="subtle" color="red" aria-label={`Drop issue ${n + 1}`} onClick={() => setDrafts(drafts.filter((_, i) => i !== n))}>
                <IconTrash size={16} />
              </Button>
            </Group>
            <Textarea
              aria-label={`Body of issue ${n + 1}`}
              autosize
              minRows={4}
              maxRows={14}
              value={d.body}
              {...aiWriting(drafting, d.body)}
              error={drafting ? undefined : lacks(d) ?? undefined}
              onChange={(e) => set(n, { body: e.currentTarget.value })}
              styles={{ input: { fontFamily: "var(--mantine-font-family-monospace)", fontSize: 13 } }}
            />
          </Stack>
        ))}
        <Group justify="space-between">
          <Button variant="default" leftSection={<IconPlus size={16} />} onClick={() => setDrafts([...drafts, { title: "", body: `What to change.\n\n## Outcome\n\nWhat a reviewer sees when it is done.\n\nPaths: \n\n## Acceptance checks\n\n- \n` }])}>
            Add an issue
          </Button>
          <Group gap="xs">
            <Button variant="default" onClick={props.onClose}>Cancel</Button>
            <Button disabled={!ok} loading={saving} onClick={() => void create()}>
              Create {drafts.length} issue{drafts.length === 1 ? "" : "s"}
            </Button>
          </Group>
        </Group>
        {error && <Alert color="red" variant="light">{error}</Alert>}
      </Stack>
    </Modal>
  );
}

// An open Split window, held above the Board's columns so a card that moves to another column keeps it.
type OpenSplit = { goalId: string; label: string | null; issue: IssueProgress; onChanged: () => void };
const SplitWindowsContext = createContext<((open: OpenSplit) => void) | null>(null);

// Where the Board keeps its open Split windows. A card's Split opens one here, so the window and its edited drafts
// stay when the card moves to another column or leaves the Board, until the operator closes it. issues: the goal's
// issues as last read, so each window says what Muxxy is doing with its issue now.
export function SplitWindows(props: { issues: IssueProgress[]; children: ReactNode }) {
  const [open, setOpen] = useState<OpenSplit[]>([]);
  const openSplit = useCallback(
    (o: OpenSplit) => setOpen((all) => (all.some((x) => x.goalId === o.goalId && x.issue.ref === o.issue.ref) ? all : [...all, o])),
    [],
  );
  const byRef = new Map(props.issues.map((i) => [i.ref, i]));
  return (
    <SplitWindowsContext.Provider value={openSplit}>
      {props.children}
      {open.map((o) => {
        const issue = byRef.get(o.issue.ref) ?? o.issue;
        return (
          <SplitModal
            key={`${o.goalId} ${o.issue.ref}`}
            opened
            goalId={o.goalId}
            label={o.label}
            issue={issue}
            muxxySplitting={Boolean(issue.muxxy_split?.splitting)}
            onClose={() => setOpen((all) => all.filter((x) => x !== o))}
            onSplit={() => o.onChanged()}
          />
        );
      })}
    </SplitWindowsContext.Provider>
  );
}

// What a held issue's card offers: only the buttons that lift its hold, as the planner lists them (held_buttons,
// from actions.LIFTS): split it or run it as one for its size, open it to edit or read, remove a copy, plan again.
// A hold no person's answer lifts, such as one for the GitHub permission, offers none. While Muxxy splits the issue
// itself, it offers neither Split nor Run anyway and says so; if that split is late, the buttons come back with
// why. The planner decides both (muxxy_split): the card only draws them. A Split window already open stays open,
// with its drafts, until the operator closes it, whatever a refresh of the page says about the issue.
export function HeldActions(props: { goalId: string; label: string | null; issue: IssueProgress; readOnly?: boolean; onChanged: () => void }) {
  const [splitting, setSplitting] = useState(false);
  const { busy: running, act: actOn } = useAction();
  const [error, setError] = useState<string | null>(null);
  // Inside a Board, the Board keeps the window; elsewhere the card does.
  const host = useContext(SplitWindowsContext);
  const muxxy = props.issue.muxxy_split;
  const modal = splitting ? (
    <SplitModal
      opened
      goalId={props.goalId}
      label={props.label}
      issue={props.issue}
      muxxySplitting={Boolean(muxxy?.splitting)}
      onClose={() => setSplitting(false)}
      onSplit={() => props.onChanged()}
    />
  ) : null;
  // Already split: its parts run in its place and it closes when they are done. It offers nothing, since a
  // task of its own beside its parts would do the same work twice.
  const offers = Boolean(props.issue.held_reason) && !props.issue.task_id && !props.readOnly && !props.issue.was_split;
  // A server from before held_buttons offered Split and Run anyway on every held issue.
  const allowed = new Set<HeldButton>(props.issue.held_buttons ?? ["split", "run_anyway"]);
  const sizing = allowed.has("split") || allowed.has("run_anyway");
  if ((!offers || !allowed.size) && !modal) return null;
  const buttons = offers && !(sizing && muxxy?.splitting);
  const url = issueUrl(props.issue.ref);

  // A step only a person can take, done: its issue closes as done, and the goal goes on.
  const stepDone = () =>
    actOn(async (run) => {
    try {
      await run(api.closeRemovedIssue(props.goalId, props.issue.ref));
      setError(null);
      props.onChanged();
    } catch (err) {
      setError(errorText(err));
    }
    });

  const runAnyway = () =>
    actOn(async (run) => {
    try {
      await run(api.runAnyway(props.goalId, props.issue.ref));
      setError(null);
      props.onChanged();
    } catch (err) {
      setError(errorText(err));
    }
    });

  // One shape whatever the issue's state, so an open window keeps its place in the tree and is never remounted.
  // The window is portaled, but its clicks still bubble through React to the card: the Stack stops them.
  return (
    <Stack gap={4} onClick={(e) => e.stopPropagation()}>
      {offers && sizing && muxxy?.splitting && <Text size="xs" c="dimmed" data-testid="muxxy-splitting">{muxxy.says}</Text>}
      {buttons && sizing && muxxy && <Text size="xs" c="dimmed" data-testid="muxxy-split-late">{muxxy.says}</Text>}
      {buttons && allowed.size > 0 && (
        <Group gap={6}>
          {allowed.has("open_fix") && props.issue.held_fix?.to && (
            <Button size="compact-xs" variant="filled" color="teal" component={Link} to={props.issue.held_fix.to}>
              {props.issue.held_fix.label}
            </Button>
          )}
          {allowed.has("open_fix") && props.issue.held_fix?.href && (
            <Button size="compact-xs" variant="filled" color="teal" component="a" href={props.issue.held_fix.href} target="_blank" rel="noreferrer">
              {props.issue.held_fix.label}
            </Button>
          )}
          {allowed.has("step_done") && (
            <Button size="compact-xs" variant="default" loading={running} onClick={() => void stepDone()}>
              Done
            </Button>
          )}
          {allowed.has("open_issue") && url && (
            <Button size="compact-xs" variant="default" component="a" href={url} target="_blank" rel="noreferrer">
              Open the issue
            </Button>
          )}
          {allowed.has("run_anyway") && (
            <Button size="compact-xs" variant="default" leftSection={<IconPlayerPlay size={12} />} loading={running} onClick={() => void runAnyway()}>
              {props.issue.run_label || "Run anyway"}
            </Button>
          )}
          {allowed.has("split") && (
            <Button size="compact-xs" variant="default" color="orange" leftSection={<IconScissors size={12} />} onClick={() => (host ? host({ goalId: props.goalId, label: props.label, issue: props.issue, onChanged: props.onChanged }) : setSplitting(true))}>
              Split
            </Button>
          )}
          {allowed.has("replan") && (
            <Button size="compact-xs" variant="default" component={Link} to={`/goals/${props.goalId}/plan?do=replan`}>
              Plan again
            </Button>
          )}
          {allowed.has("remove_issue") && <RemoveIssue goalId={props.goalId} issueRef={props.issue.ref} effect={props.issue.remove_effect} onRemoved={props.onChanged} />}
        </Group>
      )}
      {buttons && error && <Text size="xs" c="red">{error}</Text>}
      {modal}
    </Stack>
  );
}

// The goal's strict switch: on, an issue missing acceptance checks, paths or a testable outcome is held, not run.
export function StrictIssuesEdit(props: { goal: Goal & { strict_issues?: boolean }; readOnly: boolean; save: (fields: { strict_issues: boolean }) => Promise<unknown> }) {
  return (
    <InlineSwitch
      label="Don't start incomplete issues"
      checked={Boolean(props.goal.strict_issues)}
      onText="On: Muxxy does not start an issue that lacks acceptance checks, file paths or a testable result until you fix it"
      offText="Off: Muxxy still works on an issue that lacks acceptance checks, file paths or a testable result, and its card says what is missing"
      readOnly={props.readOnly}
      save={(on) => props.save({ strict_issues: on })}
    />
  );
}
