import { act } from "@testing-library/react";
import { vi } from "vitest";

// Fake time for a test. The clock moves only when the test moves it: with pass, or while findBy and waitFor wait,
// which move it 50 ms at a time (test-setup.ts tells Testing Library how). Real time never moves it, so a page's
// timers, and the reads they start, run when the test says, however slow the machine is. A test that serves one
// answer per read then knows which read takes which answer. Each test ends on real time (test-setup.ts).
//
// now: the time the clock starts at. Without it, the clock starts at the real time.
export function fakeTime(now?: string | number | Date): void {
  vi.useFakeTimers(now === undefined ? undefined : { now: new Date(now) });
}

// Moves fake time on by ms. Each timer that comes due runs, and so does what it starts: a read, its answer, and
// what the page draws from it.
export async function pass(ms: number): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}
