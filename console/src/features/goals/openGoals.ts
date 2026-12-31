import { useMemo } from "react";
import { api, type Goal } from "../../api";
import { shown, useDataEach } from "../../data";
import { PAGE } from "./goalsToWaitFor";

// Every goal that has not ended, page by page up to the total the first page gives, so an older open goal is there
// too: for a part that must see each one, such as Start after's choices and the live region. Each page is the one
// open-goals read (goals/api.ts `openGoals`), shared with every part that shows it. goals: null until every page is
// read. error: why a page could not be read, or null.
export function useOpenGoals(): { goals: Goal[] | null; error: string | null; more?: string } {
  const total = shown(api.openGoals())?.total ?? 0;
  const pages = useDataEach(Array.from({ length: Math.max(1, Math.ceil(total / PAGE)) }, (_, i) => api.openGoals(i)));
  const goals = useMemo(() => (pages.every((page) => page.data) ? pages.flatMap((page) => page.data!.items) : null), [pages]);
  const failed = pages.find((page) => page.error !== null);
  return { goals, error: failed?.error ?? null, more: failed?.more };
}
