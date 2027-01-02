import { Link } from "react-router-dom";
import { Anchor, Text } from "@mantine/core";
import { PageHeader, usePageTitle } from "./ui";
import { Notice } from "./Notice";

// A read through the store (data.ts) that the service answered with "no such": nothing failed, the id is not
// one. The store keeps the status its last failed read was answered with.
export const readNotFound = (read: { status?: number }): boolean => read.status === 404;

// The one page for something that is not there: an address that is no page's (kind "page", with the address),
// or a goal or task id the service does not know (with the id). It draws the page's h1 and sets its tab title,
// "No such page · Muxxy", and offers the ways on. A mistyped or old link says so, where it once showed nothing.
export function NoSuchRecord({ kind, id }: { kind: "page" | "goal" | "task"; id: string }) {
  usePageTitle(`No such ${kind}`);
  const at = <Text span ff="monospace">{id}</Text>;
  return (
    <>
      <PageHeader title={`No such ${kind}`} />
      <Notice
        tone="warning"
        maw={640}
        data-testid="no-such-page"
        action={
          <>
            <Anchor component={Link} to="/" size="sm">Overview</Anchor>
            <Anchor component={Link} to="/goals" size="sm">Goals</Anchor>
            <Anchor component={Link} to="/tasks" size="sm">Tasks</Anchor>
          </>
        }
      >
        <Text size="sm">
          {kind === "page" ? <>Nothing is at {at}.</> : <>No {kind} has the id {at}.</>} The link may be old, or the address mistyped.
        </Text>
      </Notice>
    </>
  );
}
