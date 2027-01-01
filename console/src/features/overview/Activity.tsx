import { Anchor, Group, Stack, Text } from "@mantine/core";
import {
  IconActivity, IconAlertTriangle, IconArrowBackUp, IconArrowsSplit, IconCircleCheck, IconCircleOff, IconCirclePlus,
  IconEye, IconEyeOff, IconGitPullRequestClosed, IconLink, IconListCheck, IconPlayerPause, IconPlayerPlay, IconRefresh, IconTarget, IconTargetArrow,
} from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api } from "../../api";
import { useNow } from "../../clock";
import { ReadFailed } from "../../components/ReadFailed";
import { Empty, FoldSection } from "../../components/ui";
import { useData } from "../../data";
import { dateTimeWithZone, monthDay, time } from "../../display";
import { issueAddress } from "../goals/issueAddress";
import { BOX_KINDS, KIND_COLORS, KIND_ICONS, OUTCOME_ICONS } from "../tasks/kinds";
import { issueUrl } from "../trackers/refs";
import type { ActivityPart } from "./api";

function Reference({ part }: { part: Exclude<ActivityPart, string> }) {
  const { kind, label, id } = part;
  const url = kind === "pr" ? id : kind === "issue" ? issueUrl(id) : null;
  if (url && /^https?:\/\//i.test(url)) {
    return <Anchor inherit href={url} target="_blank" rel="noreferrer" underline="always">{label}</Anchor>;
  }
  const to = kind === "issue" && part.goal_id ? issueAddress(part.goal_id, id)
    : kind === "task" || kind === "goal" ? `/${kind}s/${encodeURIComponent(id)}` : null;
  return to && <Anchor inherit component={Link} to={to} underline="always">{label}</Anchor>;
}

function Line({ parts }: { parts: ActivityPart[] }) {
  return <>{parts.map((part, i) => typeof part === "string" ? part : <Reference key={i} part={part} />)}</>;
}

// Use the task path's shapes and colors. Other actions have no box on the Board.
const marks: Record<string, [typeof IconActivity, string]> = {
  failed: [OUTCOME_ICONS.failed, "red"],
  stopped: [OUTCOME_ICONS.stopped, "orange"],
  ready: [KIND_ICONS.merged, "teal"],
  pr_closed: [IconGitPullRequestClosed, "red"],
  approved: [IconCircleCheck, "teal"],
  approval_ended: [IconCircleOff, "orange"],
  sent_back: [IconArrowBackUp, "orange"],
  issue_added: [IconCirclePlus, "blue"],
  issue_joined: [IconLink, "indigo"],
  issue_closed: [IconCircleCheck, "teal"],
  issue_reopened: [IconRefresh, "blue"],
  issue_split: [IconArrowsSplit, "grape"],
  issue_held: [IconPlayerPause, "orange"],
  issue_released: [IconPlayerPlay, "blue"],
  issue_stuck: [IconAlertTriangle, "red"],
  issue_planned_again: [IconRefresh, "blue"],
  issue_unstuck: [IconPlayerPlay, "blue"],
  goal_created: [IconTarget, "blue"],
  goal_met: [IconTargetArrow, "green"],
  plan_approved: [IconListCheck, "teal"],
  watch: [IconEye, "blue"],
  watch_stopped: [IconEyeOff, "gray"],
};

function ActivityIcon({ action }: { action: string }) {
  const kind = BOX_KINDS.find((key) => key === action);
  const [Other, color] = marks[action] ?? [IconActivity, "gray"];
  const Shape = kind ? KIND_ICONS[kind] : Other;
  return <Shape size={17} aria-hidden="true" color={kind ? KIND_COLORS[kind] : `var(--mantine-color-${color}-6)`}
    style={{ flexShrink: 0, marginTop: 2 }} />;
}

const DAY_MS = 24 * 60 * 60 * 1000;

export function Activity() {
  const { data, error, more } = useData(api.overviewActivity());
  const now = useNow(!!data?.items.length, 60_000);
  const recent = data?.items.filter((entry) => now - Date.parse(entry.at) <= DAY_MS);
  return (
    <FoldSection id="activity" title="Activity" right={<Text size="xs" c="dimmed">Last 24 hours</Text>}>
      {error && <ReadFailed what="recent activity" error={error} more={more} stale={!!data} />}
      {!data && !error && <Text size="sm" c="dimmed">Loading…</Text>}
      {recent && !recent.length && !error && <Empty>No activity in the last 24 hours.</Empty>}
      <Stack gap={0} component="ol" m={0} p={0} style={{ listStyle: "none" }}>
        {recent?.map((entry) => (
          <Group component="li" key={entry.id} align="flex-start" wrap="nowrap" gap="xs" py="sm"
            style={{ borderBottom: "1px solid var(--mantine-color-default-border)" }}>
            <Text component="time" dateTime={entry.at} title={dateTimeWithZone(entry.at)} size="xs" c="dimmed"
              style={{ fontVariantNumeric: "tabular-nums", flex: "0 0 4.5rem" }}>
              {time(entry.at)}<br />{monthDay(entry.at)}
            </Text>
            <ActivityIcon action={entry.action} />
            <Stack gap={4} style={{ minWidth: 0, overflowWrap: "anywhere" }}>
              <Text size="sm"><Line parts={entry.line} /></Text>
              {entry.context.length > 0 && <Text size="xs" c="dimmed"><Line parts={entry.context} /></Text>}
            </Stack>
          </Group>
        ))}
      </Stack>
    </FoldSection>
  );
}
