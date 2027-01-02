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
// EveryPage draws the ones that affect everything, over every page. The planner serves those apart, so no page says one
// thing twice, and they show even while it can't read the reader's work.

const NONE: Condition[] = [];

// The conditions that affect some of the reader's work. None before the first read answers, and the last ones read
// while a read fails.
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

const any = (affected: string[], ids: Ids = []) => ids.some((id) => !!id && affected.includes(id));

// Whether a page shows a condition: one that affects any of the work on it.
function here({ affects }: Condition, shows: Shows): boolean {
  if (shows.all === "any") return true;
  if (shows.all === "mine") return affects.tasks.length + affects.goals.length + affects.repos.length > 0;
  // GitHub reads a repo's name the same however it is written, and the planner serves it in lower case.
  return any(affects.tasks, shows.tasks) || any(affects.goals, shows.goals) || any(affects.repos, shows.repos?.map((repo) => repo?.toLowerCase()));
}

// What the notice says: the planner's sentence, and since when. It gives no count: each affected row says so itself.
export function conditionWords(condition: Condition): string {
  return `${say(condition.says)}${condition.since ? ` Since ${dateTimeWithZone(condition.since)}.` : ""}`;
}

// The link the planner serves with it is what the reader can do. One with none ends by itself, as an outage does.
function ConditionNotice({ condition }: { condition: Condition }) {
  const { url, label } = condition;
  return (
    <Notice
      tone={condition.tone}
      mb="md"
      icon={<IconCloudOff size={18} />}
      role="status"
      data-testid="condition"
      data-condition={condition.key}
      action={url && /^https?:/.test(url) ? <Anchor href={url} target="_blank" rel="noreferrer" size="sm">{label || "See its status"}</Anchor> : { none: "ends" }}
    >
      <Text size="sm">{conditionWords(condition)}</Text>
    </Notice>
  );
}

// The notices for what a page shows: one for each condition that affects any of it. waitsOn: the system the page's one
// task or goal waits on (heldBy), which the page says in a line of its own. That line says that this work stands still,
// where the notice about the same system may say that Muxxy keeps working, so the notice is left out.
export function NoticesFor({ waitsOn = null, ...shows }: Shows & { waitsOn?: string | null }) {
  const found = useConditions().filter((condition) => here(condition, shows) && !(waitsOn && condition.system === waitsOn));
  return <>{found.map((condition) => <ConditionNotice key={condition.key} condition={condition} />)}</>;
}

// The notices over every page: what affects everything. The first two have their own source, since they must show
// when the planner does not answer: only the browser knows its live updates are down, and the scheduler has the kill
// switch.
export function EveryPage() {
  const everything = useData(api.conditionsEverywhere()).data ?? NONE;
  return (
    <>
      <Late />
      <KillSwitchBanner />
      {everything.map((condition) => <ConditionNotice key={condition.key} condition={condition} />)}
    </>
  );
}
