// Created by the meta-harness in run t-4c0cc5dcd7dd:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { LabelTip } from "../../../components/ui";
import { stopAfterTip } from "../../help/tips";
import { Anchor, Button, Checkbox, Group, SegmentedControl, Stack, Text, Textarea } from "@mantine/core";
import { IconArrowRight, IconListCheck } from "@tabler/icons-react";
import type { ReactNode } from "react";
import { type IssueSource, type Stage, type Tracker, stageLabel } from "../../../api";
import { GoalTrackerFields } from "../../trackers/GoalTrackerFields";
import { speaking } from "../../speech/SpeakButton";
import { LabelField } from "../LabelField";
import { SpecField } from "../SpecField";
import { PullRequestPick } from "../PullRequestPick";
import { specName } from "../SpecDraft";
import { LabelIssues } from "./LabelIssues";
import { StepPanel } from "./StepPanel";
import { LockedValue } from "./locked";
import { ReadFailed } from "../../../components/ReadFailed";
import type { GoalForm } from "./useGoalForm";

// The most a described change may hold, as the planner takes it (planner/goal_changes.py MAX_TEXT).
const MAX_TEXT = 4000;

// The fields step 3 shows for a start: the ones a person can lock. The fields it shows depend on the source.
export function madeOfFields(form: GoalForm, asksEpic: boolean): string[] {
  const { source, watching } = form;
  const own = watching ? ["label"] : source === "issues" ? ["label", "issues"] : source === "spec" ? ["spec"] : source === "pull_request" ? ["pull", "description"] : ["description"];
  return [
    ...own,
    ...(asksEpic ? ["createEpic"] : []),
    ...(form.stopsAfter ? ["stopAfter"] : []),
  ];
}

// Step 3, "Which label?", "Which issues?", "Which document?" or "What should it do?": what the goal is made of. Its
// fields are "label", "issues", "title", "description", "spec", "createEpic" and "stopAfter". A locked field shows
// its saved value, and the step folds to a locked panel when every field it shows is locked.
export function MadeOfStep(props: {
  form: GoalForm;
  locked: ReadonlySet<string>;
  open: boolean;
  done: boolean;
  onEdit: () => void;
  onContinue: () => void;
  // Whether the step's values differ from the goal's: the step says so beside its question.
  changed?: boolean;
  ready: boolean;
  // Whether the tracker can be read, and the source to read issues from.
  readable: boolean;
  issueSource: IssueSource | undefined;
  onPickIssues: () => void;
  trackers: Tracker[];
  onTracker: (next: string) => void;
  onSettings: (next: Record<string, string>) => void;
  // The tracker's "parent" setting, and whether the goal may create an epic.
  parentAsked: boolean;
  parent: string;
  asksEpic: boolean;
  specStarts: "issue" | "repo";
  // The description with what belongs to it, drawn by the page.
  describing: ReactNode;
  // Whether the step asks "What should change": the Change goal page, for every source but a label watch.
  asksChange?: boolean;
  // The issues the goal holds now, on the Change goal page: listed beside the ones being added, each with a button
  // to take it out when the goal is saved. Left out while they are not read, and on New goal.
  existing?: { ref: string; title: string }[];
}) {
  const { form, locked } = props;
  const { source, watching, label, refs, spec, statement, title, chosen, tracker, trackerSettings, asked, untracked, labeled, createEpic, stopsAfter } = form;
  const { existing } = props;
  const taken = new Set(form.drop);
  // How many issues the goal has once it is saved: what it holds, less what is taken out, plus what is added.
  const after = existing ? existing.filter((i) => !taken.has(i.ref)).length + refs.filter((r) => !existing.some((i) => i.ref === r)).length : refs.length;
  // A pull request goal plans nothing, so a change for its planner to read has nowhere to go.
  const asksChange = Boolean(props.asksChange) && !watching && source !== "pull_request";
  const all = !asksChange && madeOfFields(form, props.asksEpic).every((f) => locked.has(f));
  // The tracker's switches, which a locked tracker shows as they were saved.
  const switches = asked.filter((s) => !s.required && s.name !== "parent");
  const question = watching ? "Which label?" : source === "issues" ? "Which issues?" : source === "spec" ? "Which document?" : source === "pull_request" ? "Which pull request?" : "What should it do?";
  return (
    <StepPanel n={3} question={question} answer={form.madeAnswer} open={props.open && !all} done={props.done} locked={all} changed={props.changed} hint={asksChange ? "Open it to add issues or describe a change." : undefined} onEdit={props.onEdit}>
      {locked.has("title") && <LockedValue lead="Title.">{title}</LockedValue>}
      {watching && (
        <Stack gap="md" data-testid="watch-label">
          {locked.has("label") ? (
            <LockedValue lead="Label.">{label}</LockedValue>
          ) : (
            <>
              <LabelField value={label} onChange={form.setLabel} repos={chosen} source={props.readable ? props.issueSource : null} description="Muxxy plans and fixes each open issue with this label, now and later." />
              <LabelIssues label={label} issues={labeled} />
            </>
          )}
        </Stack>
      )}
      {source === "issues" && (
        <Stack gap="md" data-testid="existing-issues">
          {locked.has("label") ? (
            <LockedValue lead="Label.">{label || "None"}</LockedValue>
          ) : (
            <>
              <LabelField value={label} onChange={form.setLabel} repos={chosen} source={props.readable ? props.issueSource : null} required={false} />
              <LabelIssues label={label} issues={labeled} />
            </>
          )}
          {locked.has("issues") ? (
            <LockedValue lead="Issues.">{refs.length ? `${refs.length} picked by hand` : "None picked by hand"}</LockedValue>
          ) : (
            <>
              <Group gap="sm">
                <Button variant="default" leftSection={<IconListCheck size={16} />} disabled={!props.readable} onClick={props.onPickIssues}>Pick issues</Button>
                <Text size="sm" c="dimmed">{existing ? `${after} ${after === 1 ? "issue" : "issues"} in the goal after you save.` : refs.length ? `${refs.length} picked by hand.` : "Optional."}</Text>
              </Group>
              {(existing?.length || refs.length > 0) && (
                <Stack gap={4} data-testid="goal-issues">
                  {(existing ?? []).map((issue) => (
                    <Group key={issue.ref} gap="sm" wrap="nowrap" justify="space-between">
                      <Text size="sm" td={taken.has(issue.ref) ? "line-through" : undefined} c={taken.has(issue.ref) ? "dimmed" : undefined}>
                        <Text span ff="monospace" size="xs">{issue.ref.replace(/^github:/, "")}</Text> {issue.title !== issue.ref && issue.title}
                      </Text>
                      <Anchor component="button" type="button" size="xs" aria-label={`${taken.has(issue.ref) ? "Keep" : "Remove"} ${issue.ref.replace(/^github:/, "")}`} onClick={() => form.setDrop(taken.has(issue.ref) ? form.drop.filter((r) => r !== issue.ref) : [...form.drop, issue.ref])}>
                        {taken.has(issue.ref) ? "Keep it" : "Remove from the goal"}
                      </Anchor>
                    </Group>
                  ))}
                  {refs.filter((r) => !existing?.some((i) => i.ref === r)).map((ref) => (
                    <Text key={ref} size="sm"><Text span ff="monospace" size="xs">{ref.replace(/^github:/, "")}</Text> <Text span c="dimmed">Added when you save.</Text></Text>
                  ))}
                </Stack>
              )}
              {/* What the tracker asks besides where the issues are: who gets them, and which come in by themselves. */}
              {locked.has("tracker") ? (
                switches.length > 0 && <LockedValue lead="Tracker settings.">{switches.map((s) => `${s.label}: ${trackerSettings[s.name] || "no"}`).join(", ")}</LockedValue>
              ) : (
                <GoalTrackerFields trackers={props.trackers} tracker={tracker} onTracker={props.onTracker} settings={trackerSettings} onSettings={props.onSettings} repos={chosen} settingsOnly shows={(s) => !s.required && s.name !== "parent"} />
              )}
              <Text size="sm" c="dimmed">A planner reads the issues first. It proposes an order, which issues to split, and anything missing. Planning costs money. You approve the plan before any task runs.</Text>
            </>
          )}
        </Stack>
      )}
      {source === "spec" &&
        (locked.has("spec") ? (
          <LockedValue lead="Document.">{spec ? specName(spec) : "None"}</LockedValue>
        ) : (
          <SpecField
            value={spec}
            onChange={form.setSpec}
            repos={chosen}
            tracker={tracker}
            project={(trackerSettings.project ?? "").trim()}
            asksProject={asked.some((s) => s.name === "project")}
            untracked={untracked}
            parentAsked={props.parentAsked}
            parent={props.parent}
            starts={props.specStarts}
            stop={form.stopsAfter}
            open
            onParent={(ref) => {
              const { parent: _gone, ...rest } = trackerSettings;
              form.setTrackerSettings(ref ? { ...rest, parent: ref } : rest);
            }}
          />
        ))}
      {source === "describe" && (locked.has("description") ? <LockedValue lead="Description.">{statement}</LockedValue> : props.describing)}
      {source === "pull_request" && (
        <Stack gap="md" data-testid="pull-request">
          {locked.has("pull") ? (
            <LockedValue lead="Pull request.">{form.pull ? `#${form.pull.number} ${form.pull.title}`.trim() : "None"}</LockedValue>
          ) : (
            <PullRequestPick repo={form.chosen[0]} value={form.pull} onChange={form.setPull} />
          )}
          {locked.has("description") ? <LockedValue lead="What to check or fix.">{statement}</LockedValue> : props.describing}
        </Stack>
      )}
      {asksChange && (
        <Textarea
          label="What should change"
          description="Muxxy plans again with this as its note."
          placeholder="Say what the goal should do differently"
          maxLength={MAX_TEXT}
          autosize
          minRows={4}
          value={form.text}
          onChange={(e) => form.setText(e.currentTarget.value)}
          {...speaking(form.text, form.setText)}
          data-testid="what-should-change"
        />
      )}
      {props.asksEpic &&
        (locked.has("createEpic") ? (
          <LockedValue lead="Epic.">{createEpic ? "Creates an epic for this goal" : "Creates no epic"}</LockedValue>
        ) : (
          <Checkbox label="Create an epic for this goal, and add child work items" checked={createEpic} onChange={(e) => form.setCreateEpic(e.currentTarget.checked)} data-testid="create-epic" />
        ))}
      {/* The stages the goal's type may stop after (useGoalForm), with its last stage picked. A type with one shows none.
          While the list of goal types cannot be read, it says why and offers every stage. */}
      {stopsAfter &&
        (locked.has("stopAfter") ? (
          <LockedValue lead="Stop after.">{stageLabel(stopsAfter, form.stageLabels)}</LockedValue>
        ) : (
          <Stack gap={4}>
            <LabelTip label="Stop after" info={stopAfterTip(form.stopChoices, source)} />
            {form.typesFailed && <ReadFailed what="where the goal may stop" error={form.typesFailed.error} more={form.typesFailed.more} />}
            <SegmentedControl
              data={form.stopChoices.map((stage) => ({ value: stage, label: stageLabel(stage, form.stageLabels) }))}
              value={stopsAfter}
              onChange={(value) => {
                const next = value as Stage;
                form.setStopAfter(next);
                // A goal that stops before its plan makes no work items, so it starts with no epic. Moving the stop
                // back to the plan or the build offers the epic again.
                const before = (stage: Stage) => form.stages.indexOf(stage) < form.stages.indexOf("plan");
                if (form.stages.includes("plan") && before(next) !== before(stopsAfter)) form.setCreateEpic(!before(next));
              }}
              data-testid="stop-after"
            />
          </Stack>
        ))}
      <Group justify="flex-end">
        <Button rightSection={<IconArrowRight size={16} />} disabled={!props.ready} onClick={props.onContinue}>Continue</Button>
      </Group>
    </StepPanel>
  );
}
