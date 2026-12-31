import { useState, type CSSProperties, type MouseEvent, type MouseEventHandler, type ReactNode, type Ref } from "react";
import { Group, Paper, Stack, UnstyledButton } from "@mantine/core";
import { BOX_BORDER_WIDTH, BOX_EDGE_WIDTH, useBoxBorder, type BoxColor } from "../components/boxBorder";

// One box of a diagram, drawn the way a step of a task's path is drawn. The left edge says how it went
// (edge). The icon, which the caller gives, says what it is, in the icon's own color, never the edge's. A
// dashed box has not started, as a wait on the path is dashed. href opens that address in a new tab. onClick
// stays on the page. A box with neither is not a control.
//
// ref and the props this does not name go on the element it draws. A tooltip wraps the box and gives that
// element its ref and its pointer handlers (TaskPath's step). Dropping them leaves the hover with nothing to open.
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
  ref,
  onMouseEnter,
  onMouseLeave,
  ...passed
}: {
  edge: BoxColor;
  dashed?: boolean;
  pressed?: boolean;
  icon: ReactNode;
  title: ReactNode;
  aside?: ReactNode;
  children?: ReactNode;
  href?: string;
  onClick?: MouseEventHandler<HTMLElement>;
  testId?: string;
  tone?: string;
  // A tooltip's ref is for whichever element it clones, a button or a link. Each element below takes the
  // ref of its own kind.
  ref?: Ref<HTMLButtonElement> | Ref<HTMLAnchorElement> | Ref<HTMLDivElement>;
  onMouseEnter?: MouseEventHandler<HTMLElement>;
  onMouseLeave?: MouseEventHandler<HTMLElement>;
  [passed: string]: unknown;
}) {
  const colors = useBoxBorder();
  const [hovered, setHovered] = useState(false);
  // A picked box, or one under the pointer, has the strong border. Only the color changes, never the width,
  // so no box moves when its state does. The left edge keeps the color of how it went.
  const border = pressed || hovered ? colors.strong : colors.neutral;
  const inner = (
    <Stack gap={2}>
      <Group gap={6} wrap="nowrap" align="flex-start">
        {icon}
        {title}
        {aside}
      </Group>
      {children}
    </Stack>
  );
  const frame = {
    p: 8 as const,
    withBorder: true,
    "data-tone": tone,
    style: {
      borderTopStyle: dashed ? "dashed" : "solid",
      borderRightStyle: dashed ? "dashed" : "solid",
      borderBottomStyle: dashed ? "dashed" : "solid",
      borderTopWidth: BOX_BORDER_WIDTH,
      borderRightWidth: BOX_BORDER_WIDTH,
      borderBottomWidth: BOX_BORDER_WIDTH,
      borderTopColor: border,
      borderRightColor: border,
      borderBottomColor: border,
      borderLeftWidth: BOX_EDGE_WIDTH,
      borderLeftStyle: "solid" as const,
      borderLeftColor: colors[edge],
    } satisfies CSSProperties,
  };
  // The caller's pointer handlers run too: they are how a tooltip around the box learns the pointer entered.
  const pointer = {
    ...passed,
    onMouseEnter: (event: MouseEvent<HTMLElement>) => {
      setHovered(true);
      onMouseEnter?.(event);
    },
    onMouseLeave: (event: MouseEvent<HTMLElement>) => {
      setHovered(false);
      onMouseLeave?.(event);
    },
    "data-testid": testId,
  };
  if (!href && !onClick) return <Paper {...pointer} {...frame} ref={ref as Ref<HTMLDivElement>}>{inner}</Paper>;
  const face = <Paper {...frame}>{inner}</Paper>;
  // A log opens on the code host. Anything else the box does stays in Muxxy.
  return href ? (
    <UnstyledButton component="a" href={href} target="_blank" rel="noreferrer" {...pointer} ref={ref as Ref<HTMLAnchorElement>} w="100%">{face}</UnstyledButton>
  ) : (
    <UnstyledButton {...pointer} ref={ref as Ref<HTMLButtonElement>} onClick={onClick} aria-pressed={pressed || undefined} w="100%">{face}</UnstyledButton>
  );
}
