import type { ReactNode } from "react";
import { Anchor, Text } from "@mantine/core";
import { IconCloudOff } from "@tabler/icons-react";
import { api, type Condition } from "../api";
import { useData } from "../data";
import { dateTimeWithZone } from "../display";
import { say } from "../said";
import { KillSwitchBanner } from "./KillSwitch";
import { Late } from "./Late";
import { Notice } from "./Notice";

// The notices about what is true for more than one page, such as an outage or trouble at GitHub. The planner serves
// each with what it affects (planner/conditions.py), and one is drawn only where something it affects shows. A page
// says which tasks, goals and repos it shows, and works out nothing else: a new kind of notice changes no page.
//
// EveryPage draws the ones that affect everything, over every page. NoticesFor leaves those out, so no page says one
// thing twice.

const NONE: Condition[] = [];

// The conditions that hold now. None before the first read answers, and the last ones read while a read fails.
export function useConditions(): Condition[] {
  return useData(api.conditions()).data ?? NONE;
}

type Ids = readonly (string | null | undefined)[];

export type Shows = {
  // The tasks, goals and repos the page shows, by id. A repo is owner/name.
  tasks?: Ids;
  goals?: Ids;
  repos?: Ids;
  // A page about all of the reader's work shows each condition that affects any of it ("mine"). One about the
  // deployment shows each there is ("any").
  all?: "mine" | "any";
};

const sum = (counts: Record<string, number>, ids: Ids = [], as = (id: string) => id) =>
  [...new Set(ids.filter((id): id is string => !!id).map(as))].reduce((all, id) => all + (counts[id] ?? 0), 0);

// How many pieces of the work on the page a condition affects, and whether the page shows it.
export function affected({ affects }: Condition, shows: Shows): { here: boolean; count: number } {
  if (affects.everything) return { here: false, count: 0 };
  if (shows.all) return { here: shows.all === "any" || affects.count > 0, count: affects.count };
  const count = sum(affects.tasks, shows.tasks) + sum(affects.goals, shows.goals) + sum(affects.repos, shows.repos, (repo) => repo.toLowerCase());
  return { here: count > 0, count };
}

// What the notice says: the planner's sentence, since when, and how much on this page it affects.
export function conditionWords(condition: Condition, count = 0): string {
  const since = condition.since ? ` Since ${dateTimeWithZone(condition.since)}.` : "";
  return `${say(condition.says)}${since}${count > 0 ? ` It affects ${count} ${count === 1 ? "item" : "items"} here.` : ""}`;
}

function ConditionNotice({ condition, count = 0 }: { condition: Condition; count?: number }) {
  return (
    <Notice tone={condition.tone} mb="md" icon={<IconCloudOff size={18} />} role="status" data-testid="condition" data-condition={condition.key}>
      <Text size="sm">
        {conditionWords(condition, count)}
        {condition.url && /^https?:/.test(condition.url) && (
          <> <Anchor href={condition.url} target="_blank" rel="noreferrer" size="sm">{condition.label || "See its status"}</Anchor></>
        )}
      </Text>
    </Notice>
  );
}

// The notices for what a page shows: one for each condition that affects any of it. `otherwise` shows when there is
// none. A page about one task gives no count, since it would only say 1.
export function NoticesFor({ otherwise = null, ...shows }: Shows & { otherwise?: ReactNode }) {
  const found = useConditions().map((condition) => ({ condition, ...affected(condition, shows) })).filter((each) => each.here);
  if (!found.length) return <>{otherwise}</>;
  const one = !shows.all && !shows.goals && !shows.repos && shows.tasks?.length === 1;
  return <>{found.map(({ condition, count }) => <ConditionNotice key={condition.key} condition={condition} count={one ? 0 : count} />)}</>;
}

// The notices over every page: what affects everything. The first two have their own source, since they must show
// when the planner does not answer: only the browser knows its live updates are down, and the scheduler has the kill
// switch.
export function EveryPage() {
  const everything = useConditions().filter((condition) => condition.affects.everything);
  return (
    <>
      <Late />
      <KillSwitchBanner />
      {everything.map((condition) => <ConditionNotice key={condition.key} condition={condition} />)}
    </>
  );
}
