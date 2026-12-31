import { useEffect, useRef } from "react";
import { Image } from "@mantine/core";
import lockup from "../brand/muxxy-lockup.svg";
import symbol from "../brand/muxxy-symbol.svg";
import { reducedMotion } from "../brand/motion";
import { useWins } from "../wins";

// The header's logo: the octopus with the name, and the octopus alone at phone width. At each win, a goal met or a
// pull request merged, a charge runs through it and its camouflage changes, for one round (brand/camo.ts). A win during
// a round asks for one more after it, however many came. With the system's reduced-motion setting on, it stays still.
export function Logo({ height }: { height: number }) {
  const wide = useRef<HTMLSpanElement>(null);
  const phone = useRef<HTMLSpanElement>(null);
  const playing = useRef(false);
  const again = useRef(false);
  const gone = useRef<AbortController | null>(null);
  useEffect(() => {
    const ends = new AbortController();
    gone.current = ends;
    return () => ends.abort();
  }, []);

  useWins(async () => {
    const signal = gone.current?.signal;
    if (!signal || reducedMotion()) return;
    again.current = true;
    if (playing.current) return;
    playing.current = true;
    try {
      const { playRound } = await import("../brand/camo");
      while (again.current && !signal.aborted) {
        again.current = false;
        // The logo this screen's width shows. The other has no size.
        const small = !wide.current?.offsetWidth && !!phone.current?.offsetWidth;
        const host = small ? phone.current : wide.current;
        if (host) await playRound(host, small ? "symbol" : "lockup", signal);
      }
    } catch (error) {
      console.warn("The logo could not change its camouflage:", error);
    } finally {
      playing.current = false;
    }
  });

  return (
    <>
      <span ref={wide} style={{ display: "block", position: "relative" }}>
        <Image src={lockup} alt="Muxxy" h={height} w="auto" fit="contain" visibleFrom="sm" />
      </span>
      <span ref={phone} style={{ display: "block", position: "relative" }}>
        <Image src={symbol} alt="Muxxy" h={height} w="auto" fit="contain" hiddenFrom="sm" />
      </span>
    </>
  );
}
