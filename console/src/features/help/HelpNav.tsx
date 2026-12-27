// Created by Muxxy in run t-e7d3c5e6195c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useState } from "react";
import { useLocation } from "react-router-dom";
import { Box, NavLink, Text } from "@mantine/core";
import { useAccess } from "../../access";
import { PageItem } from "../../components/NavTree";
import { readable } from "./HelpPage";
import { SECTIONS, type Section } from "./sections";

// The list under Help in the left menu: one row per section the person can read a topic of (the Contents list's
// rule), and the sections of a group under its heading. It takes at most half the menu's height, then scrolls.
export const HELP_LIST_HEIGHT = "50vh";

const ROUNDED = { borderRadius: "var(--mantine-radius-md)" };

// A heading with no page. It starts closed, and is open while one of its pages is. A press lasts until the open
// page changes into or out of the group.
function Group({ name, sections, path }: { name: string; sections: Section[]; path: string }) {
  const holds = sections.some((s) => path === `/help/${s.slug}`);
  const [pressed, setPressed] = useState<{ holds: boolean; open: boolean } | null>(null);
  if (pressed && pressed.holds !== holds) setPressed(null);
  const opened = pressed && pressed.holds === holds ? pressed.open : holds;
  return (
    <NavLink
      component="button"
      label={<Text size="sm" c="dimmed">{name}</Text>}
      opened={opened}
      onChange={(open) => setPressed({ holds, open })}
      py={4}
      style={ROUNDED}
      childrenOffset="sm"
    >
      <>{opened && sections.map((s) => <PageItem key={s.slug} label={s.name} to={`/help/${s.slug}`} active={path === `/help/${s.slug}`} />)}</>
    </NavLink>
  );
}

export function HelpNav() {
  const path = useLocation().pathname;
  const access = useAccess();
  const shown = SECTIONS.filter((s) => readable(s, access.reads).length > 0);
  const plain = shown.filter((s) => !s.group);
  const groups = [...new Set(shown.flatMap((s) => (s.group ? [s.group] : [])))];
  return (
    <Box style={{ maxHeight: HELP_LIST_HEIGHT, overflowY: "auto" }} data-testid="help-nav">
      {plain.map((s) => <PageItem key={s.slug} label={s.name} to={`/help/${s.slug}`} active={path === `/help/${s.slug}`} />)}
      {groups.map((g) => <Group key={g} name={g} sections={shown.filter((s) => s.group === g)} path={path} />)}
    </Box>
  );
}
