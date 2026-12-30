import { Slider, Text, UnstyledButton } from "@mantine/core";
import "./StepSlider.css";

export interface Step {
  // What the step is, for tests and lists: a stage's name or a count.
  key: string;
  label: string;
  // Whether it can be picked. One that can't shows dimmed, with no dot, and the slider never stops there.
  off?: boolean;
}

// The columns a label takes in the row (StepSlider.css): two for each gap between dots, one on each side of its dot.
function columns(i: number, count: number): string {
  if (count < 2) return "1 / -1";
  if (i === 0) return "1 / 2";
  return i === count - 1 ? `${2 * i} / ${2 * i + 1}` : `${2 * i} / ${2 * i + 2}`;
}

// A slider over a short list of named steps. A press on the bar, a dot or a label goes to that step. Every slider in
// the console over named steps is this one, so they look and work the same.
export function StepSlider(props: {
  // What the slider picks, for its accessible name.
  name: string;
  steps: readonly Step[];
  // The index of the step it is on.
  value: number;
  disabled?: boolean;
  onChange: (index: number) => void;
}) {
  const { name, steps, value, disabled, onChange } = props;
  const pick = (i: number) => {
    if (i !== value && steps[i] && !steps[i].off) onChange(i);
  };
  return (
    <div className="mh-step-slider">
      <Slider
        min={0}
        max={Math.max(steps.length - 1, 1)}
        step={1}
        size={12}
        thumbSize={34}
        label={null}
        // Only a step that can be picked is a mark, and the slider stops only at marks.
        restrictToMarks
        marks={steps.flatMap((step, i) => (step.off ? [] : [{ value: i }]))}
        value={value}
        onChange={pick}
        disabled={disabled}
        thumbLabel={name}
        thumbValueText={(i) => steps[i]?.label ?? ""}
        classNames={{ root: "mh-step-slider-root", trackContainer: "mh-step-slider-band", bar: "mh-step-slider-bar", mark: "mh-step-slider-dot", thumb: "mh-step-slider-thumb" }}
      />
      <div className="mh-step-slider-labels" style={{ gridTemplateColumns: `repeat(${Math.max(2 * (steps.length - 1), 1)}, minmax(0, 1fr))` }}>
        {steps.map((step, i) => {
          const shared = {
            className: "mh-step-slider-label",
            style: { gridColumn: columns(i, steps.length) },
            "data-step": step.key,
            "data-pickable": !step.off,
            "data-chosen": i === value || undefined,
          };
          // The keyboard moves the slider itself, so the labels add no stops of their own to the Tab order.
          return disabled || step.off ? (
            <Text key={step.key} component="span" c={step.off ? "dimmed" : undefined} {...shared}>{step.label}</Text>
          ) : (
            <UnstyledButton key={step.key} tabIndex={-1} onClick={() => pick(i)} {...shared}>{step.label}</UnstyledButton>
          );
        })}
      </div>
    </div>
  );
}
