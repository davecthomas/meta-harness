import { useCallback, useEffect, useRef, useState, type AnimationEvent, type CSSProperties } from "react";
import { Link } from "react-router-dom";
import { Anchor, CloseButton, Group, Paper, Stack, Text } from "@mantine/core";
import { useAction } from "../../action";
import { useData } from "../../data";
import { bringToLife } from "../../brand/alive";
import { seeded } from "../../brand/ink";
import { reducedMotion } from "../../brand/motion";
import { NAME } from "../../brand/Splash";
import { celebrateApi, type Notice } from "./api";
import { Notices } from "./Notices";
import "./celebrate.css";

// The brand's colors, for the confetti.
const COLORS = ["#670fdc", "#08e7f5", "#fb5b52", "#c402f5"];
// When the octopus has come down and starts to throw, in seconds (celebrate.css, celebrate-drop).
export const LANDS_SECONDS = 0.9;
// How long it stays once it has landed, in seconds, before it flies back up with its line. The confetti is gone by
// then. While the pointer is over the line or the keyboard is in it, it waits (celebrate.css).
export const STAYS_SECONDS = 8;
// How his skin changes (brand/skin.ts): from the moment he lands, one whole round of his camouflage, over before he
// leaves. He is drawn small, so the pattern is coarse.
export const SKIN = { grain: 0.5, pace: { first: LANDS_SECONDS, every: 0.82, run: 0.7, read: 0 } };
// The animations that end a celebration: flying back up, or fading out with reduced motion (celebrate.css).
const LEAVES = new Set(["celebrate-leave", "celebrate-fade"]);

// The confetti the octopus throws once it has come down: how far across each piece flies and how high it goes
// first (pixels), how far down the screen it falls (percent of the screen's height), how much it spins (degrees),
// when it leaves after the octopus lands and how long it flies (seconds). Made from a fixed seed, so it is the
// same on every visit and in every test.
export const CONFETTI = (() => {
  const random = seeded(16637);
  return Array.from({ length: 48 }, (_, i) => ({
    x: Math.round((random() - 0.5) * 900),
    rise: Math.round(-80 - random() * 160),
    fall: Math.round(70 + random() * 25),
    spin: Math.round((random() - 0.5) * 1440),
    delay: Math.round(random() * 50) / 100,
    seconds: Math.round(220 + random() * 120) / 100,
    color: COLORS[i % COLORS.length],
    wide: random() > 0.5,
  }));
})();

// What the console tells the person once, from the one read of their notices. A milestone they reached, such as
// their first merged pull request, is celebrated once: the octopus comes down from the top of the screen and throws
// confetti, over one line that names the milestone and links to it. It is marked seen the moment it shows, so no
// other page or device shows it again. A mark that fails leaves it due, and the next page the person opens shows it
// then. It leaves STAYS_SECONDS after the octopus lands, or sooner when the person closes it. With the system's
// reduced-motion setting on, the octopus and the line show still, with no confetti, and fade out. Each due one shows
// in turn. A notice that is not celebrated, such as a sysadmin's
// stop of one of their goals, shows plainly at the top of every page until they close it (Notices.tsx).
export function Celebrate() {
  const { data } = useData(celebrateApi.notices());
  const { act, busy } = useAction();
  const [showing, setShowing] = useState<Notice | null>(null);
  const close = useCallback(() => setShowing(null), []);
  // Shown in this tab already: a mark that failed does not show the same one again until the next page.
  const shown = useRef(new Set<string>());

  useEffect(() => {
    if (showing) return;
    const next = data?.notices.find((notice) => notice.celebrate && !shown.current.has(notice.key));
    if (!next) return;
    shown.current.add(next.key);
    setShowing(next);
    void act((run) => run(celebrateApi.markNoticeSeen(next.key)));
  }, [data, showing, act]);

  const plain = (data?.notices ?? []).filter((notice) => !notice.celebrate);
  return (
    <>
      {showing && <Celebration key={showing.key} notice={showing} busy={busy} close={close} />}
      <Notices notices={plain} />
    </>
  );
}

// One celebration on the screen, for the milestone it is given: the live one above, or a sysadmin's preview from
// the View as strip (components/ViewAs.tsx). It sends nothing itself. A notice with no link names its milestone with
// no link, as a preview's sample does. When its leave ends, it calls close, as the X and Escape do.
export function Celebration({ notice, busy = false, close }: { notice: Notice; busy?: boolean; close: () => void }) {
  const [still] = useState(reducedMotion);
  const host = useRef<HTMLDivElement>(null);

  // Its arms flail as it comes down and throws, then settle into the splash's slow sway, and its skin goes through its
  // camouflage (brand/alive.ts).
  useEffect(() => {
    const node = host.current;
    if (!node) return;
    return bringToLife(node, { still, skin: SKIN }).stop;
  }, [still]);

  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      if (event.key === "Escape") close();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [close]);

  // Only the drop's own leave ends it: the confetti's and the drop's arrival end too.
  const ended = (event: AnimationEvent<HTMLDivElement>) => {
    if (event.target === event.currentTarget && LEAVES.has(event.animationName)) close();
  };

  const label = notice.label || notice.link;
  const outside = /^https?:/.test(notice.link);
  return (
    <div className="celebrate" data-testid="celebrate" data-kind={notice.kind} data-still={still || undefined} aria-busy={busy || undefined}>
      {/* Decoration only, so no reader is told of it, and with reduced motion there is none. */}
      {!still && (
        <div className="celebrate-confetti" aria-hidden="true" data-testid="celebrate-confetti">
          {CONFETTI.map((piece, i) => (
            <span
              key={i}
              className={`celebrate-piece${piece.wide ? " wide" : ""}`}
              style={
                {
                  "--x": `${piece.x}px`,
                  "--rise": `${piece.rise}px`,
                  "--fall": `${piece.fall}vh`,
                  "--spin": `${piece.spin}deg`,
                  background: piece.color,
                  animationDelay: `${LANDS_SECONDS + piece.delay}s`,
                  animationDuration: `${piece.seconds}s`,
                } as CSSProperties
              }
            />
          ))}
        </div>
      )}
      <div className="celebrate-drop" data-testid="celebrate-drop" onAnimationEnd={ended} style={{ "--leaves": `${LANDS_SECONDS + STAYS_SECONDS}s` } as CSSProperties}>
        {/* Empty to React: the effect above draws the octopus into it and moves its paths. */}
        <div ref={host} className="celebrate-octopus" role="img" aria-label={`${NAME} octopus`} />
        <Paper className="celebrate-card" withBorder shadow="md" radius="md" px="md" py="xs" role="status">
          <Group gap="xs" wrap="nowrap" align="flex-start">
            <Stack gap={2}>
              <Text size="sm" fw={700}>Congratulations!</Text>
              <Text size="sm">
                {notice.says}{" "}
                {!notice.link ? (
                  <Text span size="sm" fw={500}>{label}</Text>
                ) : outside ? (
                  <Anchor href={notice.link} target="_blank" rel="noopener noreferrer" fw={500}>{label}</Anchor>
                ) : (
                  <Anchor component={Link} to={notice.link} fw={500} onClick={close}>{label}</Anchor>
                )}
              </Text>
            </Stack>
            <CloseButton size="sm" aria-label="Close" onClick={close} />
          </Group>
        </Paper>
      </div>
    </div>
  );
}
