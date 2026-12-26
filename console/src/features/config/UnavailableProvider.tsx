import { useId, useState } from "react";
import { Anchor, Group, Text, UnstyledButton } from "@mantine/core";
import { IconChevronDown, IconChevronRight, IconExternalLink, IconLock } from "@tabler/icons-react";
import { number } from "../../display";
import type { ProviderSetup } from "./api";
import { ModelHelp } from "./ModelHelp";

// The header can explain a disabled provider, but never opens its model controls, even during search.
export function UnavailableProvider({ label, setup, count, total, readOnly }: {
  label: string; setup?: ProviderSetup; count: number; total: number; readOnly?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const status = !setup ? "Setup unknown" : setup.setting ? "Not configured" : "Setup unavailable";
  const reason = !setup ? `Muxxy couldn't check the setup for ${label}. Reload the page before choosing models.` :
    setup.setting ? `Set up ${label} for this deployment before selecting its models. A personal key won't enable it here.` :
    `Muxxy doesn't support setting up ${label} yet. Choose a provider you can configure.`;
  return (
    <div className="model-block unavailable-provider" role="group" aria-label={label}>
      <Group wrap="nowrap" gap={4} pr="sm">
        <UnstyledButton flex={1} p="sm" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>
          <Group component="span" gap="xs" justify="space-between">
            <Group component="span" gap={6} wrap="nowrap">
              {open ? <IconChevronDown size={16} aria-hidden /> : <IconChevronRight size={16} aria-hidden />}
              <Text component="span" size="sm" fw={600}>{label}</Text>
              {total > 0 && <Text component="span" size="sm">{number(count)} of {number(total)}</Text>}
            </Group>
            <Group component="span" gap={6} wrap="nowrap">
              <IconLock size={16} aria-hidden />
              <Text component="span" size="sm" fw={500}>{status}</Text>
            </Group>
          </Group>
        </UnstyledButton>
        <ModelHelp about={`${label} provider`}>
          {reason} {count > 0 && "Existing selections stay saved, but they don't count toward the required model types."}
        </ModelHelp>
      </Group>
      <div id={id} hidden={!open}>
        {open && <Text size="sm" px="sm" pb="sm">
          {reason}{" "}
          {readOnly ? "Ask a sysadmin about provider setup." : (
            <Anchor href="/sysadmin/cloud#model-providers" target="_blank" rel="noopener noreferrer" size="sm">
              {setup?.setting ? `Configure ${label}` : "See provider settings"} <IconExternalLink size={13} aria-hidden />
            </Anchor>
          )}
        </Text>}
      </div>
    </div>
  );
}
