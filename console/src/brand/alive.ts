import symbol from "./octopus.svg?raw";
import { createEyes } from "./eyes";
import { ink, onBox, siphon } from "./ink";
import { reducedMotion } from "./motion";
import { armSpeed, createOctopus, energyAt } from "./octopus";

// The splash, celebrations and Chatroom share one drawing and frame clock per octopus.

// How far around the octopus a click still makes it swipe, as a share of its width on every side.
export const SWIPE_NEAR = 0.5;

// Whether a click at (x, y) on the screen is near enough the octopus's box for it to swipe.
export function nearBox(box: { left: number; top: number; width: number; height: number }, x: number, y: number): boolean {
  const pad = box.width * SWIPE_NEAR;
  return x >= box.left - pad && x <= box.left + box.width + pad && y >= box.top - pad && y <= box.top + box.height + pad;
}

export interface LifeOptions {
  // Whether it holds still: the symbol at rest, and nothing moves. The system's reduced-motion setting when not
  // given.
  still?: boolean;
  // Whether a click near it swipes an arm at the click, and a click right on it makes it ink (ink.ts).
  pokes?: boolean;
  // A swimmer returns the strength of this stroke, from 0 (resting) to 1 (flailing).
  // Other screens leave it to the splash timeline.
  tick?: (seconds: number) => void | number;
}

export interface Life {
  // Whether it moves: false when it holds still, or the browser cannot draw frames.
  moving: boolean;
  pause: (paused: boolean) => void;
  // Stops it: no more frames, and no more listening to the pointer.
  stop: () => void;
}

// Puts the octopus's drawing into `node` and brings it to life. It draws only while `node` is on screen and its
// tab is showing, and goes on from where its clock is when it comes back.
export function bringToLife(node: HTMLElement, options: LifeOptions = {}): Life {
  const resting: Life = { moving: false, pause: () => undefined, stop: () => undefined };
  // The artwork's own markup, from this repository, put in by hand and once. Given to React to render, it was
  // written again on every render, and the animation went on moving a drawing no longer on the page.
  node.innerHTML = symbol.replace('role="img"', 'aria-hidden="true"');
  const svg = node.querySelector("svg");
  if (!svg) return resting;
  const octopus = createOctopus(svg as SVGSVGElement);
  if ((options.still ?? reducedMotion()) || typeof window.requestAnimationFrame !== "function") {
    octopus.draw(0, -1);
    return resting;
  }
  let frame: number | null = null;
  let visible = true, paused = false, stopped = false;
  let last: number | null = performance.now(), seconds = 0, phase = 0;
  const eyes = createEyes(svg as SVGSVGElement);
  const look = (event: PointerEvent) => eyes.look(event.clientX, event.clientY);
  const poke = (event: PointerEvent) => {
    const box = svg.getBoundingClientRect();
    if (!box.width || !nearBox(box, event.clientX, event.clientY)) return;
    // Right on it, it inks; near it, it swipes an arm at the click.
    if (onBox(box, event.clientX, event.clientY)) {
      // Wherever it was clicked, the ink comes from under its body.
      const from = siphon(box);
      ink(from.x, from.y);
      return;
    }
    const unit = 1418 / box.width;
    eyes.look(event.clientX, event.clientY);
    octopus.swipe((event.clientX - box.left) * unit, (event.clientY - box.top) * unit, seconds);
  };
  window.addEventListener("pointermove", look);
  if (options.pokes) window.addEventListener("pointerdown", poke);
  const running = () => visible && !document.hidden && !paused && !stopped;
  const draw = (now: number) => {
    frame = null;
    if (!running()) return;
    const step = last === null ? 0 : Math.max(0, now - last) / 1000;
    seconds += step;
    const stroke = options.tick?.(seconds);
    if (typeof stroke === "number") {
      // Change the speed of the next stroke without retiming all previous strokes at each turn.
      phase += step * armSpeed(stroke);
      octopus.draw(seconds, stroke, phase);
    } else {
      octopus.draw(seconds, energyAt(seconds));
    }
    eyes.step(step);
    last = now;
    schedule();
  };
  // Resume on the same frame. Neither a hidden tab nor time off screen advances the animation.
  const schedule = () => {
    if (running()) frame ??= window.requestAnimationFrame(draw);
    else {
      if (frame !== null) window.cancelAnimationFrame(frame);
      frame = last = null;
    }
  };
  schedule();
  document.addEventListener("visibilitychange", schedule);
  const watcher =
    typeof IntersectionObserver === "function"
      ? new IntersectionObserver(([entry]) => {
          visible = entry.isIntersecting;
          schedule();
        })
      : null;
  watcher?.observe(node);
  return {
    moving: true,
    pause: (value) => {
      paused = value;
      schedule();
    },
    stop: () => {
      stopped = true;
      schedule();
      document.removeEventListener("visibilitychange", schedule);
      watcher?.disconnect();
      window.removeEventListener("pointermove", look);
      window.removeEventListener("pointerdown", poke);
    },
  };
}
