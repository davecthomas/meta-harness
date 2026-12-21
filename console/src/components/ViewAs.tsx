import { useState } from "react";
import { Box, Button, Flex, Group, Menu, Portal, Text } from "@mantine/core";
import { IconChevronDown, IconEye } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api, type View } from "../api";
import { useAction, type Run } from "../action";
import { Celebration } from "../features/celebrate/Celebrate";
import { SAMPLES, type Notice } from "../features/celebrate/api";

// A sysadmin can see the console as a regular user or a Muxxy dev does: the pages and menus that role lacks go, and
// the edge and the services treat every request as that role's until they switch back. The edge keeps which view it is
// in the session, so the view holds across pages and reloads. While it is on, a strip across the top of every page
// names the view and holds the button that ends it. Show celebration plays a milestone's celebration with a sample
// line, as a user sees it: the same component, and it sends nothing, so it marks no notice seen.

export type OtherView = Exclude<View, "sysadmin">;
// Each view of another role, as the account menu, the strip and a page that role cannot open name it.
export const VIEWED_AS: Record<OtherView, string> = { user: "a regular user", muxxy_dev: "a Muxxy dev" };
export const OTHER_VIEWS = Object.keys(VIEWED_AS) as OtherView[];
// How tall the strip is: the header grows by this while it shows. On a phone its buttons have a line of their own.
export const VIEW_BANNER_HEIGHT = { base: 72, sm: 40 };
// Its buttons, which are smaller on a phone so all three fit there.
const STRIP_BUTTON = { size: "compact-sm", variant: "white", color: "dark", fz: { base: 12, sm: 14 }, px: { base: 6, sm: 8 } } as const;

// Switches the view and loads the console again, so every page, menu and count is read for the new view.
// The page they were on may not be one the other role opens, so its view starts on the Overview. `run` is the press's
// own (action.ts), so the control that asked is busy until the console loads again.
export async function switchView(run: Run, to: View): Promise<void> {
  await run(api.viewAs(to));
  if (to === "sysadmin") window.location.reload();
  else window.location.assign("/");
}

export function ViewAsBanner({ view }: { view: OtherView }) {
  const { busy, failed, act } = useAction();
  // The strip has room for one line, so a failure takes the place of what it says.
  const error = failed && `Could not switch back (${failed.said}). Press the button again, or sign out and sign in.`;
  // The sample playing, and how many have played, so a pick plays from the start even when it is the same one.
  const [preview, setPreview] = useState<{ notice: Notice; played: number } | null>(null);
  return (
    <Flex h={VIEW_BANNER_HEIGHT} px={{ base: "xs", sm: "md" }} gap={{ base: 6, sm: "md" }} direction={{ base: "column", sm: "row" }} justify="center" align="center" bg="orange.7" data-testid="view-as-banner" role="status">
      <Group gap="xs" wrap="nowrap" maw="100%" miw={0}>
        <IconEye size={18} color="white" aria-hidden style={{ flexShrink: 0 }} />
        <Text size="sm" fw={600} c="white" truncate>{error || `You are viewing Muxxy as ${VIEWED_AS[view]}.`}</Text>
      </Group>
      <Flex gap={{ base: 6, sm: "md" }} align="center" style={{ flexShrink: 0 }}>
        {/* At its first step, whatever this account has set up already. */}
        <Button {...STRIP_BUTTON} component={Link} to="/setup?step=1">New user setup</Button>
        <Menu position="bottom" withinPortal>
          <Menu.Target>
            <Button {...STRIP_BUTTON} rightSection={<IconChevronDown size={14} aria-hidden />}>Show celebration</Button>
          </Menu.Target>
          <Menu.Dropdown>
            {SAMPLES.map((sample) => (
              <Menu.Item key={sample.notice.key} onClick={() => setPreview((now) => ({ notice: sample.notice, played: (now?.played ?? 0) + 1 }))}>{sample.name}</Menu.Item>
            ))}
          </Menu.Dropdown>
        </Menu>
        <Button {...STRIP_BUTTON} aria-label="Back to sysadmin view" loading={busy} aria-busy={busy || undefined} onClick={() => void act((run) => switchView(run, "sysadmin"))}>
          <Box component="span" visibleFrom="sm">Back to sysadmin view</Box>
          <Box component="span" hiddenFrom="sm">Sysadmin view</Box>
        </Button>
      </Flex>
      {/* Drawn over the whole page, outside the strip. */}
      {preview && (
        <Portal>
          <Celebration key={preview.played} notice={preview.notice} close={() => setPreview(null)} />
        </Portal>
      )}
    </Flex>
  );
}
