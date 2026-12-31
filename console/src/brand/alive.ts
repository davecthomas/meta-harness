import symbol from "./octopus.svg?raw";
import { createEyes } from "./eyes";
import { ink, onBox, siphon } from "./ink";
import { reducedMotion } from "./motion";
import { createOctopus, energyAt } from "./octopus";
import type { Wear, Worn } from "./skin";

// The living octopus, one for every screen that shows it: the splash's (Splash.tsx) and a celebration's
// (features/celebrate). Its arms flail, then settle into a slow sway; its eyes follow the pointer.

// How far around the octopus a click still makes it grab, as a share of its width on every side.
export const GRAB_NEAR = 0.5;
// How far past its own box an arm that grabs may reach, in the artwork's units: the skin is drawn that far.
const REACH = 420;
// Where a charge enters the octopus, in the artwork's units: the top of its head.
export const CROWN: [number, number] = [731, 92];

// Whether a click at (x, y) on the screen is near enough the octopus's box for it to grab.
export function nearBox(box: { left: number; top: number; width: number; height: number }, x: number, y: number): boolean {
  const pad = box.width * GRAB_NEAR;
  return x >= box.left - pad && x <= box.left + box.width + pad && y >= box.top - pad && y <= box.top + box.height + pad;
}

// A point on the screen in the artwork's units, or null where the browser cannot say.
function inArt(svg: SVGSVGElement, x: number, y: number): DOMPoint | null {
  const onScreen = typeof svg.getScreenCTM === "function" ? svg.getScreenCTM() : null;
  return onScreen && new DOMPoint(x, y).matrixTransform(onScreen.inverse());
}

// Whether a point on the screen is on the octopus itself, as it is bent now: its first path is its whole outline.
// Where the browser cannot say, its box stands in for it.
export function onSkin(svg: SVGSVGElement, x: number, y: number): boolean {
  const outline = svg.querySelector("path");
  const at = inArt(svg, x, y);
  if (!at || typeof outline?.isPointInFill !== "function") return onBox(svg.getBoundingClientRect(), x, y);
  return outline.isPointInFill(at);
}

export interface LifeOptions {
  // Whether it holds still: the symbol at rest, and nothing moves. The system's reduced-motion setting when not
  // given.
  still?: boolean;
  // Whether a click beside it makes the nearest arm reach out for it once, and a click right on it makes it ink (ink.ts).
  pokes?: boolean;
  // Whether it wears the living skin (skin.ts): a charge runs through it, and it changes its camouflage. One shown small
  // or for a short time gives its own grain and pace.
  skin?: boolean | Partial<Pick<Wear, "grain" | "pace">>;
  // Called on each frame it draws, with the seconds it has been moving.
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
  // The skin goes in the same box, over the drawing, so the two breathe as one (splash.css).
  node.innerHTML = `<div class="living">${symbol.replace('role="img"', 'aria-hidden="true"')}</div>`;
  const body = node.querySelector<HTMLElement>(".living");
  const svg = body?.querySelector("svg");
  if (!body || !svg) return resting;
  const octopus = createOctopus(svg as SVGSVGElement);
  if ((options.still ?? reducedMotion()) || typeof window.requestAnimationFrame !== "function") {
    octopus.draw(0, -1);
    return resting;
  }
  let frame: number | null = null;
  let visible = true, stopped = false;
  let last: number | null = performance.now(), seconds = 0;
  const eyes = createEyes(svg as SVGSVGElement);
  const look = (event: PointerEvent) => eyes.look(event.clientX, event.clientY);
  const poke = (event: PointerEvent) => {
    const box = svg.getBoundingClientRect();
    if (!box.width || !nearBox(box, event.clientX, event.clientY)) return;
    // Right on its skin, it inks. Beside it, or between its arms, the nearest arm reaches out for the click, and draws back.
    if (onSkin(svg, event.clientX, event.clientY)) {
      // Wherever it was clicked, the ink comes from under its body.
      const from = siphon(box);
      ink(from.x, from.y);
      return;
    }
    const at = inArt(svg, event.clientX, event.clientY);
    eyes.look(event.clientX, event.clientY);
    if (at) octopus.grab(at.x, at.y, seconds);
  };
  window.addEventListener("pointermove", look);
  if (options.pokes) window.addEventListener("pointerdown", poke);
  // The skin comes once its code and its photographs have: until then, and without it, the octopus is the flat artwork.
  let worn: Worn | null = null;
  if (options.skin) {
    void import("./skin")
      .then(({ wear }) => wear({ host: body, art: symbol, width: body.offsetWidth, enters: CROWN, grain: 1, reach: REACH, sheet: octopus.sheet, ...(options.skin === true ? {} : options.skin) }))
      .then((on) => {
        if (stopped) on?.stop();
        else worn = on;
      })
      .catch((error: unknown) => console.warn("The octopus has no living skin here:", error));
  }
  const running = () => visible && !document.hidden && !stopped;
  const draw = (now: number) => {
    frame = null;
    if (!running()) return;
    const step = last === null ? 0 : Math.max(0, now - last) / 1000;
    seconds += step;
    options.tick?.(seconds);
    octopus.draw(seconds, energyAt(seconds));
    worn?.draw(seconds);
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
    stop: () => {
      stopped = true;
      schedule();
      worn?.stop();
      worn = null;
      document.removeEventListener("visibilitychange", schedule);
      watcher?.disconnect();
      window.removeEventListener("pointermove", look);
      window.removeEventListener("pointerdown", poke);
    },
  };
}
