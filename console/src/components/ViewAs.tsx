import { useState } from "react";
import { Button, Group, Text } from "@mantine/core";
import { IconEye } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { errorText } from "./ReadFailed";
import { notMovedSend } from "../action";

// A sysadmin can see the console as a regular user does: the admin menus and pages go, and the edge and the
// services treat every request as a regular user's until they switch back. The edge keeps which view it is in
// the session, so the view holds across pages and reloads. While it is on, a strip across the top of every
// page says so and holds the button that ends it.

export type View = "user" | "sysadmin";
// How tall the strip is: the header grows by this while it shows.
export const VIEW_BANNER_HEIGHT = 40;

// Switches the view and loads the console again, so every page, menu and count is read for the new view.
// As a regular user the page they were on may not exist, so that view opens on the Overview.
export async function switchView(to: View): Promise<void> {
  await notMovedSend(api.viewAs(to));
  if (to === "user") window.location.assign("/");
  else window.location.reload();
}

export function ViewAsBanner() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const back = async () => {
    setBusy(true);
    setError(null);
    try {
      await switchView("sysadmin");
    } catch (err) {
      setError(`Could not switch back (${errorText(err)}). Press the button again, or sign out and sign in.`);
      setBusy(false);
    }
  };
  return (
    <Group h={VIEW_BANNER_HEIGHT} px="md" gap="md" justify="center" wrap="nowrap" bg="orange.7" data-testid="view-as-banner" role="status">
      <IconEye size={18} color="white" aria-hidden />
      <Text size="sm" fw={600} c="white" truncate>{error ?? "You are viewing Muxxy as a regular user."}</Text>
      {/* At its first step, whatever this account has set up already. */}
      <Button size="compact-sm" variant="white" color="dark" component={Link} to="/setup?step=1">New user setup</Button>
      <Button size="compact-sm" variant="white" color="dark" loading={busy} onClick={() => void back()}>Back to sysadmin view</Button>
    </Group>
  );
}
