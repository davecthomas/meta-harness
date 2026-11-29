import { useEffect, useState } from "react";
import { SegmentedControl, Text, Tooltip } from "@mantine/core";
import { call } from "../../client";

// How much Muxxy does for a goal without asking: four levels, named as a car's driving profiles are, since
// that is what they are. One place for their names, their one-line description and their hover help, so
// New goal, the goal's page and Settings say the same thing. The stored values are ask, standard, full and
// yolo. The sysadmin says which of them a user may pick (the task policy's autonomy_modes): a level left out
// is not offered here.

export type Autonomy = "ask" | "standard" | "full" | "yolo";

// The levels at which a pull request that passed its checks and review is merged with nobody asked.
export const mergesItself = (level: Autonomy): boolean => level === "full" || level === "yolo";

export const AUTONOMY: Record<Autonomy, { label: string; says: string; help: string }> = {
  ask: {
    label: "Chill",
    says: "It asks before it retries or sends a task back, and every pull request waits for you.",
    help: "Chill: the Task Manager asks you before it retries a task, sends one back or merges. You merge every pull request yourself. Planning and review fixes still run by themselves, inside the goal's budget. Slowest.",
  },
  standard: {
    label: "Standard",
    says: "It takes the clear steps itself, and a reviewed pull request waits for you to merge.",
    help: "Standard: it resolves conflicts, retries and fixes review findings by itself. Once a pull request passes its checks and review, it waits for you to merge it.",
  },
  full: {
    label: "Assertive",
    says: "It also merges each pull request once its checks and review pass.",
    help: "Assertive: everything Standard does, and it merges each pull request itself once its checks and review pass. No person merges, and work stays inside the goal's budget.",
  },
  yolo: {
    label: "YOLO",
    says: "It also approves its own plan. It stops only at a budget, or on a problem it could not fix.",
    help: "YOLO: everything Assertive does, and it takes the plan's recommended step itself. It approves the plan, accepts its own fixes to it and plans again when it must. It stops at a budget, and when a review's serious problems are still open after two tries at fixing them.",
  },
};

const ORDER: Autonomy[] = ["ask", "standard", "full", "yolo"];
// What the picker offers until the sysadmin's list is read, and when it cannot be: every level but YOLO.
const USUAL: Autonomy[] = ["ask", "standard", "full"];
let offered: Promise<Autonomy[]> | null = null;

// The levels the sysadmin offers, read once for the page. Tests and a sysadmin's save start it again.
export function forgetOfferedModes() {
  offered = null;
}

function useOffered(): Autonomy[] {
  const [modes, setModes] = useState<Autonomy[]>(USUAL);
  useEffect(() => {
    offered ??= call<{ autonomy_modes?: Autonomy[] }>("/v1/me/defaults").then(
      (d) => (d.autonomy_modes?.length ? ORDER.filter((m) => d.autonomy_modes!.includes(m)) : USUAL),
      () => USUAL,
    );
    let live = true;
    void offered.then((found) => live && setModes(found));
    return () => {
      live = false;
    };
  }, []);
  return modes;
}

export const autonomyOf = (goal: { autonomy?: Autonomy | null; auto_merge?: boolean }): Autonomy =>
  goal.autonomy ?? (goal.auto_merge ? "full" : "standard");

// The levels to choose between, which are the ones the sysadmin offers: hovering a level says what it does,
// and the line under says what the chosen one does. A goal already at a level no longer offered still shows
// it, so the picker never shows nothing chosen.
export function AutonomyPicker(props: { value: Autonomy; onChange: (value: Autonomy) => void; disabled?: boolean; size?: "xs" | "sm"; label: string }) {
  const modes = useOffered();
  const shown = ORDER.filter((m) => modes.includes(m) || m === props.value);
  return (
    <div data-testid="autonomy">
      <SegmentedControl
        size={props.size ?? "sm"}
        aria-label={props.label}
        disabled={props.disabled}
        value={props.value}
        onChange={(value) => props.onChange(value as Autonomy)}
        data={shown.map((value) => ({
          value,
          label: (
            <Tooltip label={AUTONOMY[value].help} multiline maw={320} openDelay={200}>
              <span data-testid={`autonomy-${value}`}>{AUTONOMY[value].label}</span>
            </Tooltip>
          ),
        }))}
      />
      <Text size="xs" c="dimmed" mt={4} data-testid="autonomy-says">{AUTONOMY[props.value].says}</Text>
    </div>
  );
}
