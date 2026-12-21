import { Anchor } from "@mantine/core";
import { Link } from "react-router-dom";
import { useAccess } from "../access";

// Where a link to one Advanced setting goes: its tab, which scrolls to the field and opens it.
export function settingPath(field: string): string {
  return `/config?kind=advanced&field=${encodeURIComponent(field)}`;
}

// A link to the Advanced field a message names, beside the message: the service's words say a sysadmin can change
// it, and serve the setting's key with them (`fix_field`). Only whoever changes the Advanced settings sees the link.
// Anyone else reads the words alone. Nothing for a message that names no field.
export function SettingLink({ field, label = "Open the setting", size = "xs" }: { field?: string | null; label?: string; size?: "xs" | "sm" }) {
  const changes = useAccess().changes("advanced");
  if (!changes || !field) return null;
  return (
    <Anchor component={Link} to={settingPath(field)} size={size} data-testid="setting-link">
      {label}
    </Anchor>
  );
}
