// Created by the meta-harness in run t-ab4cd83a8df4:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Text } from "@mantine/core";
import { api } from "../../api";
import { useData } from "../../data";
import { monthDay } from "../../display";
import { bucketFor } from "./MetricChart";

// Beside the range picker: says when the range starts before the first record, since the figures then cover
// fewer days than the range names. from: the range's first day (YYYY-MM-DD). first_record is from GET /v1/performance,
// asked as the key numbers ask it, so the page reads it once.
export function RecordsStart({ from, to }: { from: string; to: string }) {
  const first = useData(api.performance({ from, to, bucket: bucketFor(from, to) }), { keep: true }).data?.first_record ?? null;
  if (!first || from >= first) return null;
  return <Text size="sm" c="dimmed" data-testid="records-start">Records start {monthDay(first)}</Text>;
}
