import { useState, type ReactNode } from "react";
import { Group, Paper, Stack, UnstyledButton } from "@mantine/core";
import { BOX_BORDER_WIDTH, BOX_EDGE_WIDTH, useBoxBorder, type BoxColor } from "../components/boxBorder";

// One box of a diagram, drawn the way a step of a task's path is drawn. The left edge says how it went
// (edge). The icon, which the caller gives, says what it is, in the icon's own color, never the edge's. A
// dashed box has not started, as a wait on the path is dashed. href opens that address in a new tab. onClick
// stays on the page. A box with neither is not a control.
export function DiagramCard({
  edge,
  dashed = false,
  pressed = false,
  icon,
  title,
  aside,
  children,
  href,
  onClick,
  testId,
  tone,
}: {
  edge: BoxColor;
  dashed?: boolean;
  pressed?: boolean;
  icon: ReactNode;
  title: ReactNode;
  aside?: ReactNode;
  children?: ReactNode;
  href?: string;
  onClick?: () => void;
  testId?: string;
  tone?: string;
}) {
  const colors = useBoxBorder();
  const [hovered, setHovered] = useState(false);
  // A picked box, or one under the pointer, has the strong border. Only the color changes, never the width,
  // so no box moves when its state does. The left edge keeps the color of how it went.
  const rest = pressed || hovered ? colors.strong : colors.neutral;
  const face = (
    <Paper
      p={8}
      withBorder
      data-tone={tone}
      style={{
        borderTopStyle: dashed ? "dashed" : "solid",
        borderRightStyle: dashed ? "dashed" : "solid",
        borderBottomStyle: dashed ? "dashed" : "solid",
        borderTopWidth: BOX_BORDER_WIDTH,
        borderRightWidth: BOX_BORDER_WIDTH,
        borderBottomWidth: BOX_BORDER_WIDTH,
        borderTopColor: rest,
        borderRightColor: rest,
        borderBottomColor: rest,
        borderLeftWidth: BOX_EDGE_WIDTH,
        borderLeftStyle: "solid",
        borderLeftColor: colors[edge],
      }}
    >
      <Stack gap={2}>
        <Group gap={6} wrap="nowrap" align="flex-start">
          {icon}
          {title}
          {aside}
        </Group>
        {children}
      </Stack>
    </Paper>
  );
  if (!href && !onClick) return face;
  const shared = {
    onClick,
    onMouseEnter: () => setHovered(true),
    onMouseLeave: () => setHovered(false),
    "aria-pressed": pressed || undefined,
    "data-testid": testId,
    w: "100%" as const,
  };
  // A log opens on the code host. Anything else the box does stays in Muxxy.
  return href ? (
    <UnstyledButton component="a" href={href} target="_blank" rel="noreferrer" {...shared}>{face}</UnstyledButton>
  ) : (
    <UnstyledButton {...shared}>{face}</UnstyledButton>
  );
}
