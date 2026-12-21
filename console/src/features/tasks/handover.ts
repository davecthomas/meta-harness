// A run still going at its turn checkpoint handed its work to a stronger model (docs/specs/run-step-up.md). It did
// not fail, so every view that shows how a run ended asks this one question before it calls a run a failure.
export const STEP_UP = "step_up";

// Whether a run's attempt_finished or run_finished payload says it handed its work over.
export function handedOver(payload: { decision?: unknown; end_reason?: unknown } | null | undefined): boolean {
  return payload?.decision === STEP_UP || payload?.end_reason === STEP_UP;
}
