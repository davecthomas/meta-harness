import { Said } from "../../components/Said";
import { Group, Text } from "@mantine/core";
import { IconFlag, IconHandStop, IconHourglass, IconProgress } from "@tabler/icons-react";
import type { Goal, GoalStanding as Standing } from "../../api";
import { heldBy, WaitsOnOutside } from "../../components/Outside";
import { GOAL_BUDGET_NEEDS, NeedButton, type Need } from "./needActions";
import { ownerOf } from "./needOwners";
import { Notice } from "../../components/Notice";

// Where the goal stands, at the top of its page, in the one sentence the planner serves for its standing
// (planner/goal_standing.py). The planner reads that standing from the goal's needs, the one list, so it waits on you
// exactly when the list asks for something. A goal working a stage of its document, or being planned, says what
// Muxxy does now and what comes next at every stage, and one that stopped after a stage says how it ended, with a
// button for each later stop. When the standing names one need (the merge of the pull request that fixes the
// document, a plan that waits for its owner), this line draws its button (needOwners.ts: no other part of the page
// draws the needs this line draws). A goal a sysadmin stopped says why, in their words, until its owner resumes it.
// One that waits for a sysadmin says that to a reader who is none.
// Any other goal that is moving, held or done shows nothing here. One an outside system holds says so in one calm line:
// nothing in it moves, which the page's notice about that system does not say (NoticesFor's waitsOn).

// The needs another part of the page says in full: the budget's, in the budget alert.
const SAID_ELSEWHERE: string[] = [...GOAL_BUDGET_NEEDS];

// The planner's sentence alone, without any of the goal page's controls.
export function GoalStatusLine({ goal }: { goal: Goal }) {
  const system = heldBy(goal);
  if (system) return <WaitsOnOutside system={system} />;
  return goal.standing ? <StandingText standing={goal.standing} /> : <>Status unavailable.</>;
}

function StandingText({ standing }: { standing: Standing }) {
  if (standing.said) return <Said served={standing.said} />;
  return <><Said raw={standing.reason} inline /> <Said raw={standing.ask} inline /></>;
}

export function GoalStanding({ standing, needs = [], goalId = "", label = null }: { standing: Standing | null | undefined; needs?: Need[]; goalId?: string; label?: string | null }) {
  const system = heldBy({ standing });
  if (system) return <Notice tone="quiet" mb="md" data-testid="goal-waits-outside" action={{ none: "ends" }}><WaitsOnOutside system={system} /></Notice>;
  // The buttons this line draws: the needs no other part of the page draws (needOwners.ts).
  const mine = needs.filter((need) => ownerOf(need, standing) === "standing");
  // A goal that speaks for a stage of its document or its plan, or stopped after one, says where it stands at every
  // stage.
  const atStage = !!standing?.stage || standing?.state === "stopped";
  if (!standing && !mine.length) return null;
  // The standing's sentence, or, from a planner that serves no standing for the goal, what its needs say.
  const said = !standing ? (
    mine.map((need) => <Text key={need.key ?? need.action} size="sm">{need.what}</Text>)
  ) : (
    <StandingText standing={standing} />
  );
  const buttons = mine.length > 0 ? (
    <Group gap="xs" wrap="wrap" data-testid="goal-standing-buttons">
      {mine.map((need) => <NeedButton key={need.key ?? need.action} need={need} planning={false} goalId={goalId} label={label} onDone={() => undefined} />)}
    </Group>
  ) : null;
  if (standing?.state === "sysadmin_stopped") {
    // The header's Resume is the owner's way on: the line names no need of its own.
    return (
      <Notice tone="ask" icon={<IconHandStop size={18} />} mb="md" data-testid="goal-standing" data-state={standing.state} action={buttons ?? { none: "beside" }}>
        {said}
      </Notice>
    );
  }
  if (standing?.state === "needs_you") {
    // Every need is one another part of the page says in full: that part is the one to read.
    if (!atStage && !mine.length && needs.length > 0 && needs.every((need) => SAID_ELSEWHERE.includes(need.action ?? ""))) return null;
    // With no button here, the parts of the page that draw the needs have them.
    return (
      <Notice tone="ask" title="This goal needs you" icon={<IconHandStop size={18} />} mb="md" data-testid="goal-standing" data-state={standing.state} action={buttons ?? { none: "beside" }}>
        {said}
      </Notice>
    );
  }
  if (standing?.state === "waits_sysadmin") {
    // Nothing here is the reader's to do, so the line offers no button.
    return (
      <Notice tone="quiet" icon={<IconHourglass size={18} />} mb="md" data-testid="goal-standing" data-state={standing.state} action={{ none: "elsewhere" }}>
        {said}
      </Notice>
    );
  }
  if (!atStage && !mine.length && standing?.state !== "watching") return null;
  const stopped = standing?.state === "stopped" || !standing;
  // A stopped goal whose later stops no need offers has them in the header. Anything else is Muxxy at work, or a watch.
  return (
    <Notice
      tone={stopped ? "ended" : "info"}
      icon={stopped ? <IconFlag size={18} /> : <IconProgress size={18} />}
      mb="md"
      data-testid="goal-standing"
      data-state={standing?.state ?? "stopped"}
      action={buttons ?? (stopped ? { none: "beside" } : { none: "ends" })}
    >
      {said}
    </Notice>
  );
}
