import { Center, Loader, Text } from "@mantine/core";
import { api, type VmNow } from "../../api";
import { useNow } from "../../clock";
import { ReadFailed, retriesOf } from "../../components/ReadFailed";
import { StatGrid, StatTile } from "../../components/StatTile";
import { useData } from "../../data";
import { number, stopwatch, time } from "../../display";
import { TASK_SANDBOX_INFO } from "../config/advanced";

// What fills the VM now, at the top of the Scale and cost page, and the drain while one is on, which the banner over
// every page ends. It is a read of its own, since every task changes it and the rest of the page is slow to read.

export function ScaleNow() {
  const { data: now, error, more } = useData(api.costsScaleNow());
  const since = now?.longest_wait_since ?? null;
  const clock = useNow(since !== null);
  const failed = error && <ReadFailed what="the task sandboxes in use" error={error} more={more} retries={retriesOf(api.costsScaleNow())} />;
  if (!now) return failed || <Center h={96}><Loader size="sm" aria-label="Loading the task sandboxes in use" /></Center>;
  return (
    <div data-testid="scale-now">
      {failed}
      <StatGrid>
        <StatTile label="Task sandboxes in use" value={now.limit === null ? number(now.sandboxes) : `${number(now.sandboxes)} of ${number(now.limit)}`} info={TASK_SANDBOX_INFO} />
        <StatTile
          label="Waiting for a task sandbox"
          value={number(now.waiting)}
          note={since === null ? undefined : `The longest ${stopwatch(clock - Date.parse(since))}`}
        />
        <StatTile label="Tasks in flight" value={number(now.tasks_in_flight)} />
      </StatGrid>
      {now.drain && <Text data-testid="scale-drain">{drainSaid(now.drain)}</Text>}
    </div>
  );
}

// A deploy says itself why it drains; a person's drain is named by who set it.
export function drainSaid(drain: NonNullable<VmNow["drain"]>): string {
  const until = drain.until ? ` until ${time(drain.until)}` : "";
  const why = drain.why.trim().replace(/\.$/, "");
  if (drain.by === "deploy") return `Muxxy starts no task sandbox${until}: ${why || "a deploy is under way"}.`;
  return `Muxxy starts no task sandbox${until}: ${drain.by} set this${why ? `, ${why}` : ""}.`;
}
