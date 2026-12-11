import { Link } from "react-router-dom";
import { Alert, Anchor, Group, Text, Title } from "@mantine/core";
import { ApiError } from "../client";
import { usePageTitle } from "./ui";

// A task or goal read that the service answered with "no such": nothing failed, the id is not one. It reads
// like the page an unknown address gets, with the ways on.
export const isNotFound = (err: unknown): boolean => err instanceof ApiError && err.status === 404;
// The same, for a read through the store (data.ts), which keeps the status its last failed read was answered with.
export const readNotFound = (read: { status?: number }): boolean => read.status === 404;

export function NoSuchRecord({ kind, id }: { kind: "task" | "goal"; id: string }) {
  usePageTitle(`No such ${kind}`);
  return (
    <>
    <Title order={1} size="h2" mb="md">No such {kind}</Title>
    <Alert color="yellow" title="No such page" maw={640} data-testid="no-such-page">
      <Text size="sm" mb="xs">
        No {kind} has the id <Text span ff="monospace">{id}</Text>. The link may be old, or the address mistyped.
      </Text>
      <Group gap="md">
        <Anchor component={Link} to="/tasks" size="sm">Tasks</Anchor>
        <Anchor component={Link} to="/goals" size="sm">Goals</Anchor>
      </Group>
    </Alert>
    </>
  );
}
