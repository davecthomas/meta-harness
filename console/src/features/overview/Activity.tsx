import { useState } from "react";
import { Anchor, Button, Group, Stack, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { api } from "../../api";
import { ReadFailed } from "../../components/ReadFailed";
import { Empty, SectionTitle } from "../../components/ui";
import { useData } from "../../data";
import { dateTimeWithZone, monthDay, time } from "../../display";
import { issueAddress } from "../goals/issueAddress";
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

const PAGE = 20;

export function Activity() {
  // A larger prefix replaces the old one, even if a new event arrived while the reader paged back.
  const [limit, setLimit] = useState(PAGE);
  const { data, error, more, loading, refreshing } = useData(api.overviewActivity(limit), { keep: true });
  return (
    <section>
      <SectionTitle right={<Text size="xs" c="dimmed">Last 24 hours</Text>}>Activity</SectionTitle>
      {error && <ReadFailed what="recent activity" error={error} more={more} stale={!!data} />}
      {!data && !error && <Text size="sm" c="dimmed">Loading…</Text>}
      {data && !data.items.length && !error && <Empty>No activity in the last 24 hours.</Empty>}
      <Stack gap={0} component="ol" m={0} p={0} style={{ listStyle: "none" }}>
        {data?.items.map((entry) => (
          <Group component="li" key={entry.id} align="flex-start" wrap="nowrap" gap="md" py="sm"
            style={{ borderBottom: "1px solid var(--mantine-color-default-border)" }}>
            <Text component="time" dateTime={entry.at} title={dateTimeWithZone(entry.at)} size="xs" c="dimmed"
              style={{ fontVariantNumeric: "tabular-nums", flex: "0 0 5rem" }}>
              {time(entry.at)}<br />{monthDay(entry.at)}
            </Text>
            <Stack gap={4} style={{ minWidth: 0, overflowWrap: "anywhere" }}>
              <Text size="sm"><Line parts={entry.line} /></Text>
              {entry.context.length > 0 && <Text size="xs" c="dimmed"><Line parts={entry.context} /></Text>}
            </Stack>
          </Group>
        ))}
      </Stack>
      {data?.more && limit < 5000 && (
        <Button mt="sm" variant="default" size="xs" disabled={loading || refreshing}
          onClick={() => setLimit(limit + PAGE)}>Show earlier activity</Button>
      )}
    </section>
  );
}
