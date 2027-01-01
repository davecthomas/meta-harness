import { useEffect, useRef, useState } from "react";
import { usePhone } from "../../components/ui";
import type { Lane } from "./lanes";

// What a reader does to a page: a scroll by hand starts with one of these, and the page's own scroll to a tab does not.
const ACTS = ["pointerdown", "wheel", "keydown"] as const;

export interface Folds {
  folded: (lane: string) => boolean;
  toggle: (lane: string) => void;
}

// Which lanes are folded to their header. On a phone a Planner's lane that handed its work to the Builder is folded when
// the page opens. On a page left open it folds as the Builder's opens, unless the reader has done anything there: a fold
// would move what they are reading. What the reader folds or unfolds stays so for as long as the page is open.
export function useFolds(lanes: readonly Lane[]): Folds {
  const phone = usePhone();
  const acted = useRef(false);
  useEffect(() => {
    const act = () => {
      acted.current = true;
    };
    for (const type of ACTS) window.addEventListener(type, act, { passive: true });
    return () => {
      for (const type of ACTS) window.removeEventListener(type, act);
    };
  }, []);
  // Whether each lane that handed its work over was folded then. Null until the page has its lanes.
  const [handed, setHanded] = useState<Record<string, boolean> | null>(null);
  const [chosen, setChosen] = useState<Record<string, boolean>>({});
  const more = lanes.filter((lane, i) => lane.worker === "planner" && !(lane.key in (handed ?? {})) && lanes.slice(i + 1).some((next) => next.worker === "builder"));
  if (lanes.length && (!handed || more.length)) {
    const fold = phone && (!handed || !acted.current);
    setHanded({ ...handed, ...Object.fromEntries(more.map((lane) => [lane.key, fold])) });
  }
  const folded = (key: string) => chosen[key] ?? handed?.[key] ?? false;
  return { folded, toggle: (key) => setChosen((all) => ({ ...all, [key]: !folded(key) })) };
}
