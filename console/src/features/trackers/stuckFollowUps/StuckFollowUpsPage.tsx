// Created by the meta-harness in run t-985626e1477c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Anchor, Group, Table, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { api } from "../../../api";
import { useData } from "../../../data";
import { ActionButton } from "../../../components/ActionButton";
import { ConfirmButton } from "../../../components/ConfirmButton";
import { Refreshing } from "../../../components/Refreshing";
import { DataTable, Empty, ErrorAlert, PageHeader, usePageTitle } from "../../../components/ui";
import { dateTimeWithZone } from "../../../display";

// The follow-up issues Muxxy filed that wait before their project's pick-up status (GET
// /v1/trackers/stuck-follow-ups). Some are done or out of date, so nothing moves on its own: a person moves each
// one they want kept, or closes it.
export function StuckFollowUpsPage() {
  usePageTitle("Stuck follow-ups");
  const { data, error, refreshing } = useData(api.stuckFollowUps());
  const issues = data?.issues ?? null;
  return (
    <>
      <PageHeader
        title="Stuck follow-ups"
        actions={
          <>
            <Refreshing on={refreshing} />
            <Anchor component={Link} to="/config?kind=trackers" size="sm">Issue trackers</Anchor>
          </>
        }
      />
      <Text size="sm" c="dimmed" mb="md">
        Muxxy filed these issues from reviews. They are open, and they are not in their project's pick-up status, so no goal takes them in. Some may be done or out of date. Nothing moves until you press a button.
      </Text>
      <ErrorAlert error={error} />
      {data && data.unread > 0 && (
        <Text size="sm" c="orange" mb="sm" data-testid="stuck-unread">
          {data.unread} {data.unread === 1 ? "issue" : "issues"} could not be read from the tracker, so this list may be missing some.
        </Text>
      )}
      {issues && issues.length === 0 && <Empty>No follow-up issue is waiting before its pick-up status.</Empty>}
      {issues && issues.length > 0 && (
        <DataTable head={["Issue", "Title", "Status", "Filed", "Pick-up status", ""]}>
          {issues.map((issue) => (
            <Table.Tr key={issue.ref} data-testid="stuck-follow-up">
              <Table.Td>
                {issue.url ? <Anchor href={issue.url} target="_blank" rel="noreferrer" size="sm">{issue.ref.replace(/^\w+:/, "")}</Anchor> : <Text size="sm">{issue.ref}</Text>}
              </Table.Td>
              <Table.Td><Text size="sm">{issue.title}</Text></Table.Td>
              <Table.Td><Text size="sm">{issue.status || "Not known"}</Text></Table.Td>
              <Table.Td><Text size="sm">{issue.filed_at ? dateTimeWithZone(issue.filed_at) : "Not known"}</Text></Table.Td>
              <Table.Td><Text size="sm">{issue.pickup_status}</Text></Table.Td>
              <Table.Td>
                <Group gap="xs" wrap="nowrap">
                  <ActionButton size="xs" variant="light" doing="Moving…" aria-label={`Move ${issue.ref} to ${issue.pickup_status}`} run={(run) => run(api.moveFollowUp(issue.ref))}>
                    Move to {issue.pickup_status}
                  </ActionButton>
                  <ConfirmButton
                    size="xs"
                    variant="subtle"
                    color="red"
                    label="Close"
                    aria-label={`Close ${issue.ref}`}
                    title="Close this issue?"
                    says={`${issue.ref} closes as work that will not be done. You can open it again in the tracker.`}
                    onConfirm={(run) => run(api.closeFollowUp(issue.ref))}
                  />
                </Group>
              </Table.Td>
            </Table.Tr>
          ))}
        </DataTable>
      )}
    </>
  );
}
