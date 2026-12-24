import { ActionIcon, Tooltip } from "@mantine/core";
import { IconPlayerPause, IconPlayerPlay } from "@tabler/icons-react";
import { useEffect, useRef, useState } from "react";
import { bringToLife, type Life } from "../../brand/alive";
import { reducedMotion } from "../../brand/motion";

const SIZE = 56;
// Leave space for the extended arms and the tilt on both sides.
const REACH = SIZE / 2 + 7;

// The course lives in fractions of the available space. A resize moves it without picking a new course.
export function course(random = Math.random) {
  let right = random() < 0.5;
  let x = right ? 0 : 1, y = 0.5;
  function choose() {
    const early = random() < 0.25;
    const across = early ? 0.53 + random() * 0.06 : 2 / 3 + random() / 3;
    return {
      to: right ? across : 1 - across,
      height: 0.15 + random() * 0.7,
      bend: random() * 0.3 - 0.15,
      speed: 24 + random() * 28,
      rest: 1 + random() * 4,
    };
  }
  let leg = choose(), progress = 0, rested = 0, last = 0;
  return (seconds: number, width: number, height: number) => {
    const span = width - 2 * REACH, depth = height - 2 * REACH;
    const delta = seconds - last;
    last = seconds;
    if (span <= 0 || depth < 0) return { x: width / 2, y: height / 2, tilt: 0, stroke: 0 };
    const duration = Math.max(1, Math.abs(leg.to - x) * span) / leg.speed;
    if (progress < 1) progress = Math.min(1, progress + delta / duration);
    else if ((rested += delta) >= leg.rest) {
      x = leg.to;
      y = leg.height;
      right = !right;
      leg = choose();
      progress = rested = 0;
    }
    const t = progress * progress * (3 - 2 * progress);
    const curve = 4 * t * (1 - t);
    // Paddle through the whole crossing. Ease into a slow sway only at the turns.
    const ramp = Math.min(1, Math.min(progress, 1 - progress) * duration / 0.45);
    return {
      x: REACH + span * (x + t * (leg.to - x)),
      y: REACH + depth * (y + t * (leg.height - y) + leg.bend * curve),
      tilt: (right ? 8 : -8) * curve,
      stroke: ramp * ramp * (3 - 2 * ramp),
    };
  };
}

export function Swimmer() {
  const lane = useRef<HTMLDivElement>(null);
  const host = useRef<HTMLButtonElement>(null);
  const life = useRef<Life | null>(null);
  const [still, setStill] = useState(reducedMotion);
  const [paused, setPaused] = useState(false);
  useEffect(() => {
    const preference = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    const check = () => setStill(reducedMotion());
    preference?.addEventListener("change", check);
    return () => preference?.removeEventListener("change", check);
  }, []);
  useEffect(() => {
    const box = lane.current!, node = host.current!;
    const position = course();
    let seconds = 0, width = box.clientWidth, height = box.clientHeight;
    const draw = (time: number) => {
      seconds = time;
      const p = position(time, width, height);
      node.style.transform = still ? "" : `translate(${p.x - width / 2}px, ${p.y - height / 2}px) rotate(${p.tilt}deg)`;
      return p.stroke;
    };
    const fit = new ResizeObserver(() => {
      width = box.clientWidth;
      height = box.clientHeight;
      draw(seconds);
    });
    fit.observe(box);
    draw(0);
    const animal = bringToLife(node, { still, pokes: false, tick: draw });
    life.current = animal;
    return () => {
      fit.disconnect();
      animal.stop();
    };
  }, [still]);
  useEffect(() => life.current?.pause(paused), [still, paused]);
  const label = paused ? "Resume motion" : "Pause motion";
  const toggle = () => setPaused((value) => !value);
  return (
    <div className="chat-swim">
      <div ref={lane} className="chat-lane" aria-hidden={still || undefined}>
        <button
          ref={host}
          type="button"
          disabled={still}
          aria-label={still ? "Muxxy octopus" : paused ? "Resume swimming" : "Pause swimming"}
          onClick={toggle}
          style={{ width: SIZE, height: SIZE }}
        />
      </div>
      {!still && (
        <Tooltip label={label}>
          <ActionIcon variant="subtle" color="gray" aria-label={label} onClick={toggle}>
            {paused ? <IconPlayerPlay size={16} /> : <IconPlayerPause size={16} />}
          </ActionIcon>
        </Tooltip>
      )}
    </div>
  );
}
