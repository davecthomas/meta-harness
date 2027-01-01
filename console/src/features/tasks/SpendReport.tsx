import { AsWritten } from "../../components/Said";
import { TIPS } from "../help/tips";
import { Anchor, Badge, Center, Group, Loader, Progress, Stack, Table, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { api, type TaskSpend } from "../../api";
import { DataTable, Empty, ErrorAlert } from "../../components/ui";
import { money, numberShort, share } from "../../display";
import { useData } from "../../data";
import { handedOver } from "./handover";
import { useTaskAddress } from "./taskAddress";

const KIND_NAMES: Record<string, string> = { task: "the task's own run", review: "review", fix: "fix" };

// A count of tokens, short, and nothing for a run that recorded none.
const tokens = (n: number | null) => (n === null || n === undefined ? "" : numberShort(n));

// The share of a run's input that came from the cache: what it did not pay full price to read again.
export function cachedShare(input: number | null, cached: number | null): string {
  if (!input || cached === null || cached === undefined) return "";
  return share(cached / input);
}

// How a run ended, in the table's words. One with no result was canceled or failed: nothing here says that it never
// started.
function ended(run: TaskSpend["runs"][number]): string {
  if (run.decision === "paused") return "paused";
  if (run.status === "FINISHED") return "finished";
  if (handedOver(run)) return "handed over";
  return run.status ?? (run.decision === "canceled" ? "canceled" : "failed");
}

// Where a task's money went: each run with its kind, turns, tokens and cost, the most expensive marked, and the
// totals against the task's spend limit. The store reads it again when the task changes or spend is recorded, one
// copy with the page's header, and a failed read keeps the report shown with the reason.
export function SpendReport({ taskId }: { taskId: string }) {
  const read = useData(api.taskSpend(taskId));
  const address = useTaskAddress();
  const spend: TaskSpend | null = read.data;
  const error = read.error;

  if (!spend && error) return <ErrorAlert error={error} />;
  if (!spend) return <Center h={120}><Loader /></Center>;
  if (!spend.runs.length) return <Empty>No run has finished yet. To see what a run in progress has cost so far, press Show details above.</Empty>;
  const total = Number(spend.totals.usd);
  const limit = spend.max_usd ? Number(spend.max_usd) : null;
  const writing = Number(spend.totals.writing_usd ?? 0);
  const costliest = Math.max(...spend.runs.map((r) => Number(r.usd)));
  return (
    <Stack gap="md">
      <ErrorAlert error={error} />
      <Group gap="xl" align="flex-end" data-testid="spend-totals">
        <Stack gap={2} w={260}>
          <Text size="sm">
            <Text span fw={650}>{money(total)}</Text> spent{limit !== null ? ` of ${money(limit)}` : ""}, in {spend.totals.runs} runs and {spend.totals.turns} turns
          </Text>
          {limit !== null && <Progress aria-label="Budget used" value={Math.min(100, (100 * total) / limit)} color={total >= limit ? "red" : total >= 0.8 * limit ? "orange" : "blue"} />}
        </Stack>
        {Object.entries(spend.totals.by_kind).filter(([, usd]) => Number(usd) > 0).map(([kind, usd]) => (
          <Text key={kind} size="sm" c="dimmed">
            {KIND_NAMES[kind] ?? kind}: {money(usd)}
          </Text>
        ))}
        {writing > 0 && (
          <Text size="sm" c="dimmed" data-testid="spend-writing">
            Writing checks cost {money(writing)}. They do not count toward the spend limit, so the total is {money(Number(spend.totals.all_usd ?? total + writing))}, as on the Costs page.
          </Text>
        )}
        <Text size="sm" c="dimmed">
          {tokens(spend.totals.input_tokens)} tokens in ({cachedShare(spend.totals.input_tokens, spend.totals.cached_input_tokens) || share(0)} from the cache), {tokens(spend.totals.output_tokens)} out
        </Text>
      </Group>
      <DataTable head={["Run", ["Kind", TIPS.kind], "Model", ["Turns", TIPS.turns], ["Tokens in", TIPS.tokensIn], ["Cached", TIPS.cached], ["Tokens out", TIPS.tokensOut], "Cost", "Ended"]} minWidth={860}>
        {spend.runs.map((run) => {
          const usd = Number(run.usd);
          return (
            <Table.Tr key={run.run_id ?? run.attempt} data-testid={`spend-run-${run.attempt}`}>
              <Table.Td>
                <Anchor component={Link} to={address(taskId, { run: run.run_id ?? "" })} size="sm">Run {run.attempt}</Anchor>
              </Table.Td>
              <Table.Td><Badge variant="light" tt="none" color={run.kind === "review" ? "grape" : run.kind === "fix" ? "orange" : "blue"}>{run.kind}</Badge></Table.Td>
              <Table.Td><Text size="xs" ff="monospace">{(run.candidate ?? "").replace(/^harness:/, "")}</Text></Table.Td>
              <Table.Td><Text size="sm">{run.turns ?? ""}</Text></Table.Td>
              <Table.Td><Text size="sm">{tokens(run.input_tokens)}</Text></Table.Td>
              <Table.Td><Text size="sm">{cachedShare(run.input_tokens, run.cached_input_tokens)}</Text></Table.Td>
              <Table.Td><Text size="sm">{tokens(run.output_tokens)}</Text></Table.Td>
              <Table.Td>
                <Group gap="xs" wrap="nowrap">
                  <Text size="sm" fw={usd === costliest ? 700 : 400}>{money(usd)}</Text>
                  {usd === costliest && spend.runs.length > 1 && <Badge size="xs" color="red" variant="light" tt="none">most expensive</Badge>}
                </Group>
                <Progress aria-label="Cost against the costliest run" value={costliest ? (100 * usd) / costliest : 0} size="xs" mt={4} />
              </Table.Td>
              <Table.Td><Text size="xs" c={run.status === "FINISHED" || handedOver(run) ? "dimmed" : "red"}>{ended(run)}{run.end_reason && run.status !== "FINISHED" && !handedOver(run) ? <> (<AsWritten>{run.end_reason}</AsWritten>)</> : null}</Text></Table.Td>
            </Table.Tr>
          );
        })}
        <Table.Tr data-testid="spend-total" style={{ borderTop: "2px solid var(--mantine-color-default-border)" }}>
          <Table.Td><Text size="sm" fw={650}>Total</Text></Table.Td>
          <Table.Td><Text size="sm" c="dimmed">{spend.totals.runs} runs</Text></Table.Td>
          <Table.Td />
          <Table.Td><Text size="sm" fw={650}>{spend.totals.turns}</Text></Table.Td>
          <Table.Td><Text size="sm" fw={650}>{tokens(spend.totals.input_tokens)}</Text></Table.Td>
          <Table.Td><Text size="sm" fw={650}>{cachedShare(spend.totals.input_tokens, spend.totals.cached_input_tokens)}</Text></Table.Td>
          <Table.Td><Text size="sm" fw={650}>{tokens(spend.totals.output_tokens)}</Text></Table.Td>
          <Table.Td><Text size="sm" fw={650}>{money(total)}</Text></Table.Td>
          <Table.Td />
        </Table.Tr>
      </DataTable>
    </Stack>
  );
}
