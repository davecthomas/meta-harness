// Created by Muxxy in run t-8b5ab10ef1e8:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Box } from "@mantine/core";
import { useReadOnlySays } from "../access";
import { StateLabel } from "./StateLabel";

// The strip that says a page, or a tab, is read only and who can change it. It has a gray border and ground that
// stand out from the page's text in the light and dark themes, and no button's look or a warning's. The words come
// from access.ts (Holds), so no page writes its own.
export function ReadOnlyLabel({ says }: { says: string }) {
  return (
    <Box
      px="sm"
      py={6}
      data-testid="read-only"
      style={{
        border: "1px solid var(--mantine-color-default-border)",
        background: "var(--mantine-color-default-hover)",
        borderRadius: "var(--mantine-radius-sm)",
      }}
    >
      <StateLabel state="readonly"><b>Read only</b>. {says}</StateLabel>
    </Box>
  );
}

// The label for the part of a page inside a `Holds` the viewer cannot change, drawn at the top of a tab, since each
// tab has its own level. Nothing when they can change it.
export function ReadOnlyNotice() {
  const says = useReadOnlySays();
  return says ? <ReadOnlyLabel says={says} /> : null;
}
