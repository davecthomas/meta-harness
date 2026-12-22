// Created by the meta-harness in run t-4c0cc5dcd7dd:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { CeilingNote, overageRoom, useCeiling } from "../budget";
import { LabelTip } from "../../../components/ui";
import { TIPS } from "../../help/tips";
import { Collapse, Group, NumberInput, Stack, Switch, Text, UnstyledButton } from "@mantine/core";
import { IconChevronDown, IconChevronRight } from "@tabler/icons-react";
import type { ReactNode } from "react";
import type { IssueSource } from "../../../api";
import { dollarInput, moneyShort, percent, percentInput } from "../../../display";
import { AUTONOMY, AutonomyPicker, approvesItself } from "../autonomy";
import { LabelField } from "../LabelField";
import { PARALLEL_HELP } from "../parallel";
import { StartAfter } from "../StartAfter";
import { startsWhen } from "../goalsToWaitFor";
import { StopSlider } from "./StopSlider";
import { StepPanel } from "./StepPanel";
import { LockedValue } from "./locked";
import { offers } from "./sources";
import type { GoalForm } from "./useGoalForm";

// The fields step 4 shows for a start, which a person can lock.
export function runsFields(form: GoalForm): string[] {
  const { source, budget } = form;
  return [
    "autonomy",
    "budget",
    ...(offers(source, "more") ? ["reviews", ...(budget !== "" ? ["overage"] : []), "priority", "parallel"] : []),
    ...(offers(source, "start_after") ? ["startAfter"] : []),
  ];
}

// Whether a field of step 4 sits under More for this source, so a link to it opens More. Only the budget of a
// watching goal is drawn outside it.
export function inMore(field: string, source: GoalForm["source"], watching: boolean): boolean {
  if (!offers(source, "more")) return false;
  if (field === "budget") return !watching;
  return ["label", "priority", "parallel", "overage", "reviews"].includes(field);
}

// Step 4, "How should it run?": autonomy, budget, allowed overage, priority, parallel tasks, plan review and
// Start after. Its fields carry those names ("autonomy", "budget", "overage", "priority", "parallel", "reviews",
// "startAfter"), and "label" for the optional label under More. A locked field shows its saved value, and the step
// folds to a locked panel when every field it shows is locked.
export function RunsStep(props: {
  form: GoalForm;
  locked: ReadonlySet<string>;
  open: boolean;
  done: boolean;
  onEdit: () => void;
  // Whether the step's values differ from the goal's: the step says so beside its question.
  changed?: boolean;
  // The description Muxxy writes from the issues or the spec, drawn by the page.
  describing: ReactNode;
  asksEpic: boolean;
  // Whether the More settings are open, and the line that sums them up.
  more: boolean;
  onMore: () => void;
  moreLine: string;
  // Called when the person changes plan review, so a later default no longer overwrites it.
  onReviewTouched: () => void;
  systemParallel: number | null;
  readable: boolean;
  issueSource: IssueSource | undefined;
  // The number the step shows: 4, or 2 for a card that sets what steps 2 and 3 ask (the Self-healing system).
  n?: number;
  // What such a card set, in one line above the fields.
  sets?: ReactNode;
}) {
  const { form, locked } = props;
  const { source, watching, autonomy, budget, overage, priority, parallel, reviews, startAfter, startNames, chosen, label, untracked, plansOnly, createEpic, trackerSettings, trackerTitle } = form;
  const all = runsFields(form).every((f) => locked.has(f));
  const waits = offers(source, "start_after") && startAfter.length > 0;
  const { ceiling, raises } = useCeiling();
  const atCeiling = ceiling !== null && budget !== "" && Number(budget) >= ceiling;
  // The overage that keeps the budget plus its overage at or below the ceiling (planner/budget.capped).
  const room = ceiling !== null && budget !== "" ? overageRoom(budget, ceiling) : undefined;
  const budgetNote = <CeilingNote ceiling={ceiling} reached={atCeiling} raises={raises} />;
  const budgetText = budget === "" ? "No budget" : moneyShort(budget);
  return (
    <StepPanel n={props.n ?? 4} question="How should it run?" answer={form.runsAnswer} open={props.open && !all} done={props.done} locked={all} changed={props.changed} onEdit={props.onEdit}>
      {props.sets}
      {/* Written by Muxxy from the issues or the spec: shown here, where the goal is looked over before it is saved. */}
      {source !== "describe" && source !== "pull_request" && !watching && props.describing}
      {props.asksEpic && createEpic && (
        <Text size="sm" data-testid="creates-epic">Approving the plan creates an epic in {(trackerSettings.project ?? "").trim() || trackerTitle}, with the plan's tasks under it.</Text>
      )}
      {plansOnly && (
        <Text size="sm" data-testid="plans-only">{approvesItself(autonomy) ? "Muxxy approves the plan and creates the issues, then the goal stops." : "Approving the plan creates the issues, then the goal stops."} Nothing is built until you press Build this plan on the goal's page.</Text>
      )}
      {source === "self_healing" && form.stopShown && (
        <StopSlider stages={form.stages} pickable={form.stopChoices} value={form.stopShown} labels={form.stageLabels} type={source} locked={locked.has("stopAfter")} failed={form.typesFailed} onChange={form.setStopAfter} />
      )}
      {locked.has("autonomy") ? (
        <LockedValue lead="How much Muxxy does without asking.">{AUTONOMY[autonomy].label}</LockedValue>
      ) : (
        <div>
          <Text size="sm" fw={500} mb={4}><LabelTip label="How much Muxxy does without asking" info={TIPS.autonomy} /></Text>
          <AutonomyPicker label="How much Muxxy does without asking" value={autonomy} onChange={form.setAutonomy} />
          {form.mergesByStop && (
            <Text size="sm" c="dimmed" mt={4} data-testid="merges-by-stop">Stop after decides whether Muxxy merges this goal's pull requests, whatever this level says.</Text>
          )}
        </div>
      )}
      {watching &&
        (locked.has("budget") ? (
          <LockedValue lead="Budget per month.">{budgetText}</LockedValue>
        ) : (
          <NumberInput
            label="Budget per month"
            description={<>The most the goal spends in a month. It stops taking in issues when it reaches this. {budgetNote}</>}
            required
            {...dollarInput()}
            min={0}
            max={ceiling ?? undefined}
            decimalScale={2}
            maw={260}
            value={budget}
            onChange={form.setBudget}
            data-testid="watch-budget"
            data-field="budget"
          />
        ))}
      {offers(source, "start_after") && (startAfter.length > 0 || !locked.has("startAfter")) &&
        (locked.has("startAfter") ? (
          <LockedValue lead="Start after.">{startAfter.length ? startAfter.map((id) => startNames[id] ?? id).join(", ") : "Starts at once"}</LockedValue>
        ) : (
          <StartAfter repos={chosen} value={startAfter} onChange={form.setStartAfter} onNames={form.setStartNames} />
        ))}
      {waits && !locked.has("startAfter") && <Text size="sm" data-testid="starts-when">{startsWhen(startAfter.map((id) => startNames[id] ?? id))}</Text>}
      {offers(source, "more") && (
        <div>
          <UnstyledButton onClick={props.onMore} aria-expanded={props.more} data-testid="more-settings">
            <Group gap={6}>
              {props.more ? <IconChevronDown size={16} /> : <IconChevronRight size={16} />}
              <Text size="sm" fw={500}>More</Text>
              <Text size="sm" c="dimmed" data-testid="more-line">{props.moreLine}</Text>
            </Group>
          </UnstyledButton>
          <Collapse expanded={props.more}>
            {props.more && (
              <Stack gap="md" mt="sm">
                {locked.has("reviews") ? (
                  <LockedValue lead="Adversarial plan review.">{reviews ? "On" : "Off"}</LockedValue>
                ) : (
                  <Switch
                    label="Adversarial plan review"
                    description="A second model looks for problems in the plan before you approve it, and the planner fixes the serious ones. This can add up to three more paid planning runs."
                    checked={reviews}
                    onChange={(event) => {
                      props.onReviewTouched();
                      form.setReviews(event.currentTarget.checked);
                    }}
                    data-testid="new-goal-plan-review"
                  />
                )}
                {locked.has("budget") ? (
                  <LockedValue lead="Budget.">{budgetText}</LockedValue>
                ) : (
                  <NumberInput
                    label="Budget"
                    description={<>Leave empty for no budget: each task still stops at its own spend limit. {budgetNote}</>}
                    {...dollarInput()}
                    min={0}
                    max={ceiling ?? undefined}
                    decimalScale={2}
                    maw={260}
                    value={budget}
                    onChange={form.setBudget}
                    data-field="budget"
                  />
                )}
                {budget !== "" &&
                  (locked.has("overage") ? (
                    <LockedValue lead="Allowed overage.">{overage === "" ? "The default" : percent(overage)}</LockedValue>
                  ) : (
                    <NumberInput
                      label="Allowed overage"
                      description={
                        <>
                          How far over budget the goal may run before stopping. 0 stops exactly at the budget.
                          {room !== undefined && Number(overage) >= room && <> <CeilingNote ceiling={ceiling} reached raises={raises} /></>}
                        </>
                      }
                      {...percentInput()}
                      min={0}
                      max={room}
                      allowDecimal={false}
                      maw={260}
                      // Empty while the default overage is not read: the planner then gives the goal the default.
                      placeholder="The default"
                      value={overage}
                      onChange={form.setOverage}
                    />
                  ))}
                <Group grow align="flex-start">
                  {locked.has("priority") ? (
                    <LockedValue lead="Priority.">{String(priority)}</LockedValue>
                  ) : (
                    <NumberInput label="Priority" description="A goal with a higher number runs first." value={priority} onChange={form.setPriority} data-field="priority" />
                  )}
                  {locked.has("parallel") ? (
                    <LockedValue lead="Parallel tasks.">{parallel === "" ? "System setting" : String(parallel)}</LockedValue>
                  ) : (
                    <NumberInput
                      label="Parallel tasks"
                      description={PARALLEL_HELP}
                      placeholder={props.systemParallel ? `System setting: ${props.systemParallel}` : "System setting"}
                      min={1}
                      max={props.systemParallel ?? undefined}
                      allowDecimal={false}
                      value={parallel}
                      onChange={form.setParallel}
                      data-field="parallel"
                    />
                  )}
                </Group>
                {source !== "issues" && !untracked &&
                  (locked.has("label") ? (
                    <LockedValue lead="Label.">{label || "The goal's own label"}</LockedValue>
                  ) : (
                    <LabelField
                      value={label}
                      onChange={form.setLabel}
                      repos={chosen}
                      source={props.readable ? props.issueSource : null}
                      required={false}
                      fieldProps={{ placeholder: "The goal's own label", description: "Optional. If you leave it empty, the goal gets its own label for the issues it creates.", ...({ "data-field": "label" } as object) }}
                    />
                  ))}
              </Stack>
            )}
          </Collapse>
        </div>
      )}
    </StepPanel>
  );
}
