import { Alert, Button, Stack, Text } from "@mantine/core";
import { useState } from "react";
import type { Read } from "../../client";
import { readNow, shown, useData, useDataEach, type Data } from "../../data";
import { counted } from "../../display";
import { chatroomApi as api, type Filters } from "./api";

interface Bounds {
  filters: Filters;
  through?: number;
  before: number[];
}

// The store owns every page. A reader looking back pins the first page as well as each older boundary.
export function usePages(filters: Filters) {
  const [bounds, setBounds] = useState<Bounds>({ filters, before: [] });
  const same = JSON.stringify(bounds.filters) === JSON.stringify(filters);
  const { through, before }: Bounds = same ? bounds : { filters, before: [] };
  if (!same) setBounds({ filters, before });
  const first = api.chatEntries(filters, through);
  const rest = before.map((cursor) => api.chatEntries(filters, through, cursor));
  const top = useData(first, { keep: true });
  const older = useDataEach(rest);
  const pages = [top, ...older];
  const entries = pages.flatMap((page) => page.data?.entries ?? []);
  entries.sort((a, b) => filters.thread_of ? a.seq - b.seq : b.seq - a.seq);
  const latest = () => setBounds({ filters, before: [] });
  const next = pages.at(-1)?.data?.before;
  // `keep` may still show a different filter's results. Don't take a cursor from those.
  const pinned = through ?? shown(first)?.through;
  const failed = pages.findIndex((page) => page.error);
  const more = failed < 0 && next != null && pinned != null && !before.includes(next)
    ? () => setBounds({ filters, through: pinned, before: [...before, next] })
    : null;
  const newer = through === undefined ? 0 : top.data?.newer_count ?? 0;
  return {
    entries, top, more, latest, newer,
    pin: () => {
      if (through === undefined && pinned != null) setBounds({ filters, through: pinned, before });
    },
    pinned: through !== undefined,
    loading: pages.some((page) => page.loading),
    notice: failed < 0 ? null : <ReadProblem state={pages[failed]} read={[first, ...rest][failed]} thread={!!filters.thread_of} />,
  };
}

export function Newer({ count, show }: { count: number; show: () => void }) {
  return (
    <div role="status" aria-atomic="true">
      {count > 0 && <Button fullWidth variant="light" onClick={show}>Show {counted(count, "new message")}</Button>}
    </div>
  );
}

export function ReadProblem<T>({ state, read, thread }: { state: Data<T>; read: Read<T>; thread?: boolean }) {
  const missing = thread && (state.status === 403 || state.status === 404);
  return (
    <Alert color="red">
      <Stack gap="xs" align="flex-start">
        <Text size="sm">{missing ? "Muxxy couldn't find this thread. Go back to Agent Chat." : "Muxxy couldn't load Agent Chat. Try again."}</Text>
        {!missing && <Button variant="default" size="xs" loading={state.refreshing} onClick={() => void readNow(read)}>Try again</Button>}
      </Stack>
    </Alert>
  );
}
