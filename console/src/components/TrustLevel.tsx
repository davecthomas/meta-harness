import { Group, Text } from "@mantine/core";
import { IconEyeCheck, IconSeedling, IconShieldCheck } from "@tabler/icons-react";
import type { TrustLevelName } from "../api";

// How far a Muxxy dev's changes to Muxxy are trusted: each level's name, its icon and what it means for the dev. The
// level is the planner's (planner/trust.py). No number is here: a dev never reads how a level is worked out.
export const TRUST_LEVELS = {
  new: { name: "New", icon: IconSeedling, color: "blue.6", says: "A sysadmin approves each of your first changes to Muxxy before it merges." },
  reviewed: { name: "Reviewed", icon: IconEyeCheck, color: "orange.6", says: "A sysadmin or a trusted Muxxy dev approves each of your changes to Muxxy before it merges." },
  trusted: { name: "Trusted", icon: IconShieldCheck, color: "teal.6", says: "Your changes to Muxxy merge the way their goal says, so at YOLO they merge on their own. A sysadmin still spot-checks some of them first." },
} as const satisfies Record<TrustLevelName, { name: string; icon: unknown; color: string; says: string }>;

// A Mantine color such as "teal.6" as the CSS value an icon takes.
export const colorOf = (color: string): string => `var(--mantine-color-${color.replace(".", "-")})`;

// The level as a page names it: its icon and its name.
export function TrustLevel({ level }: { level: TrustLevelName }) {
  const { name, icon: Icon, color } = TRUST_LEVELS[level];
  return (
    <Group gap={6} wrap="nowrap" component="span" display="inline-flex">
      <Icon size={18} color={colorOf(color)} aria-hidden />
      <Text span size="sm" fw={600}>{name}</Text>
    </Group>
  );
}
