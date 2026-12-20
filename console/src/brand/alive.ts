import symbol from "./octopus.svg?raw";
import { createEyes } from "./eyes";
import { ink, onBox, siphon } from "./ink";
import { reducedMotion } from "./motion";
import { createOctopus, energyAt } from "./octopus";

// The living octopus, one for every screen that shows it: the splash's (Splash.tsx) and a celebration's
// (features/celebrate). Its arms flail, then settle into a slow sway; its eyes follow the pointer.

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
  // Called on each frame it draws, with the seconds since it began.
  tick?: (seconds: number) => void;
}

export interface Life {
  // Whether it moves: false when it holds still, or the browser cannot draw frames.
  moving: boolean;
  // Stops it: no more frames, and no more listening to the pointer.
  stop: () => void;
}

// Puts the octopus's drawing into `node` and brings it to life. It draws only while `node` is on screen and its
// tab is showing, and goes on from where its clock is when it comes back.
export function bringToLife(node: HTMLElement, options: LifeOptions = {}): Life {
  const resting: Life = { moving: false, stop: () => undefined };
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
  let frame = 0, visible = true, last = 0;
  const began = performance.now();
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
    octopus.swipe((event.clientX - box.left) * unit, (event.clientY - box.top) * unit, (performance.now() - began) / 1000);
  };
  window.addEventListener("pointermove", look);
  if (options.pokes) window.addEventListener("pointerdown", poke);
  const draw = (now: number) => {
    const seconds = (now - began) / 1000;
    octopus.draw(seconds, energyAt(seconds));
    eyes.step(last ? (now - last) / 1000 : 0);
    last = now;
    options.tick?.(seconds);
    if (!visible) last = 0;
    frame = visible ? window.requestAnimationFrame(draw) : 0;
  };
  frame = window.requestAnimationFrame(draw);
  // Scrolled out of view, it stops drawing; back in view, it goes on from where the clock is.
  const watcher =
    typeof IntersectionObserver === "function"
      ? new IntersectionObserver(([entry]) => {
          visible = entry.isIntersecting;
          if (visible && !frame) frame = window.requestAnimationFrame(draw);
        })
      : null;
  watcher?.observe(node);
  return {
    moving: true,
    stop: () => {
      visible = false;
      window.cancelAnimationFrame(frame);
      watcher?.disconnect();
      window.removeEventListener("pointermove", look);
      window.removeEventListener("pointerdown", poke);
    },
  };
}
