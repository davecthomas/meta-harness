// Issue sizing on the goal page: an issue's size and gaps on its card, the actions the planner serves on it
// (Run anyway, Split), and the goal's strict switch. The planner sizes each issue before it becomes a task
// (src/meta_harness/planner/sizing.py): a large one is held to split, and one missing something runs with
// the gap shown, unless the goal is strict. A doubt, the model's word that the checks or paths an issue has
// fall short, is shown with its reason and holds nothing.

import { LabelTip } from "../../components/ui";
import { TIPS } from "../help/tips";
import { AiTyping, aiWriting } from "../../components/AiWriting";
import { createContext, useCallback, useContext, useLayoutEffect, useState, type ReactNode } from "react";
import { Alert, Badge, Button, Group, Modal, Stack, Text, TextInput, Textarea, Tooltip } from "@mantine/core";
import { IconPlayerPlay, IconPlus, IconScissors, IconTrash } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api, issueUrl, refLabel, type Goal, type HeldButton, type IssueDoubt, type IssueGap, type IssueProgress, type IssueSize, type SplitDraft } from "../../api";
import { RemoveIssue } from "./RemoveIssue";
import { changeLink } from "./changeLink";
import { InlineSwitch } from "./InlineEdit";
import { SIGNED_ISSUES } from "./provenance";
import { errorText } from "../../components/ReadFailed";
import { ConfirmButton } from "../../components/ConfirmButton";
import { Failed } from "../../components/Failed";
import { useAction, type Run } from "../../action";
import { buttonLabel, described } from "../../commands";
import { ISSUE } from "./issueCommands";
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
  const shown = reasons.length ? <Tooltip label={reasons.join("; ")} multiline maw={320}>{badge}</Tooltip> : badge;
  return <LabelTip label={shown} info={TIPS.size} named="What the size is" />;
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

// What the Split window says under a failed Create, after why and what to do next: nothing was lost yet.
export const NOT_SAVED = "Your drafts stay here until you close this window, so copy any you want to keep.";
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
  const [draftError, setDraftError] = useState<string | null>(null);
  const { busy: saving, failed, act } = useAction();
  const drafter = useLatestAction();
  const drafting = drafter.busy;
  // The draft is asked for before the window is first drawn, so Create never shows ready before the parts are.
  useLayoutEffect(() => {
    let live = true;
    drafter.start((run) => run(api.splitDrafts(props.goalId, props.issue.ref)).then(
      (found) => live && found.drafts.length > 0 && setDrafts(found.drafts),
      (err) => live && setDraftError(errorText(err)),
    ));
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

  // A failed split keeps the drafts: a refusal (the split was claimed first, or the goal closed) changed nothing.
  const create = () =>
    act(async (run) => {
      const made = await run(api.splitIssue(props.goalId, props.issue.ref, drafts.map((d) => ({ title: d.title.trim(), body: d.body }))));
      props.onSplit(made.created);
      props.onClose();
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
        {failed && (
          <Alert color="red" variant="light" data-testid="split-failed">
            <Failed failure={failed} />
            <Text size="xs" mt={4}>{NOT_SAVED}</Text>
          </Alert>
        )}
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

// The buttons the planner serves for an issue's card (held_buttons, from actions.held_view): the ones that lift its
// hold, or Split for a failed task too large for one run. Every page that draws or counts them reads them here, with
// or without a task or a hold. None for an issue already split: its parts run in its place, and a task of its own
// beside them would do the same work twice. None on a page that only shows the goal.
export function heldButtons(issue: IssueProgress, readOnly = false): HeldButton[] {
  return readOnly || issue.was_split ? [] : issue.held_buttons ?? [];
}

// What an issue's card offers: only the buttons the planner serves for it (heldButtons). For a hold, they lift it:
// split it or run it as one for its size, open it to edit or read, remove a copy, plan again, change the goal's repos. A hold no person's
// answer lifts, such as one for the GitHub permission, offers none. A failed task too large for one run offers Split.
// While Muxxy splits the issue itself, it offers neither Split nor Run anyway and says so; if that split is late, the
// buttons come back with why. The planner decides both (muxxy_split): the card only draws them. A Split window
// already open stays open, with its drafts, until the operator closes it, whatever a refresh of the page says.
export function HeldActions(props: { goalId: string; label: string | null; issue: IssueProgress; readOnly?: boolean; onChanged: () => void }) {
  const [splitting, setSplitting] = useState(false);
  const { busy: running, failed, act: actOn } = useAction();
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
  const allowed = new Set<HeldButton>(heldButtons(props.issue, props.readOnly));
  const offers = allowed.size > 0;
  const sizing = allowed.has("split") || allowed.has("run_anyway");
  if (!offers && !modal) return null;
  const buttons = offers && !(sizing && muxxy?.splitting);
  const url = issueUrl(props.issue.ref);

  // A step only a person can take, done: its issue closes as done, and the goal goes on.
  const stepDone = async (run: Run) => {
    await run(described(ISSUE.step_done, { goal: props.goalId, issue: props.issue.ref }));
    props.onChanged();
  };

  // The plan left the issue for a person, and the person asks for a plan again: the issue is freed and the goal plans.
  const planAgain = () =>
    actOn(async (run) => {
      await run(described(ISSUE.plan_again_issue, { goal: props.goalId, issue: props.issue.ref }));
      props.onChanged();
    });

  const runAnyway = () =>
    actOn(async (run) => {
      await run(described(ISSUE.run_anyway, { goal: props.goalId, issue: props.issue.ref }));
      props.onChanged();
    });

  // One shape whatever the issue's state, so an open window keeps its place in the tree and is never remounted.
  // The window is portaled, but its clicks still bubble through React to the card: the Stack stops them, and is no
  // control itself.
  return (
    <Stack gap={4} role="presentation" onClick={(e) => e.stopPropagation()}>
      {offers && sizing && muxxy?.splitting && <Text size="xs" c="dimmed" data-testid="muxxy-splitting">{muxxy.says}</Text>}
      {buttons && sizing && muxxy && <Text size="xs" c="dimmed" data-testid="muxxy-split-late">{muxxy.says}</Text>}
      {buttons && (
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
            <ConfirmButton size="compact-xs" variant="default" label={buttonLabel(ISSUE.step_done)} {...ISSUE.step_done.asks} onConfirm={stepDone} />
          )}
          {allowed.has("plan_again_issue") && (
            <Button size="compact-xs" variant="default" loading={running} onClick={() => void planAgain()}>
              {buttonLabel(ISSUE.plan_again_issue)}
            </Button>
          )}
          {allowed.has("goal_repos") && (
            // The Repos row of the goal's Overview opens the Change goal page at its repos step: a change there places the issue and plans the goal again.
            <Button size="compact-xs" variant="filled" color="teal" component={Link} to={changeLink(props.goalId, 2)}>
              Change the goal's repos
            </Button>
          )}
          {allowed.has("open_issue") && url && (
            <Button size="compact-xs" variant="default" component="a" href={url} target="_blank" rel="noreferrer">
              Open the issue
            </Button>
          )}
          {allowed.has("run_anyway") && (
            <Button size="compact-xs" variant="default" leftSection={<IconPlayerPlay size={12} />} loading={running} onClick={() => void runAnyway()}>
              {props.issue.run_label || buttonLabel(ISSUE.run_anyway)}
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
      {buttons && failed && <Failed failure={failed} />}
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
