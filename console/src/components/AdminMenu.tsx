import type { ComponentType } from "react";
import { NavLink as RouterLink, useLocation } from "react-router-dom";
import { Menu, NavLink } from "@mantine/core";
import { IconChevronRight, IconShieldCog } from "@tabler/icons-react";
import { useAccess } from "../access";
import { usePhone } from "./ui";

// The admin pages as one entry at the bottom of the left pane. A click opens them in a menu beside the pane, so
// they take one row of it whether open or not; on a phone, in a list under the entry. The entry is highlighted while an admin page is showing.
export function AdminMenu(props: { items: { label: string; to: string; icon: ComponentType<{ size?: number; stroke?: number }> }[] }) {
  const path = useLocation().pathname;
  // The first page is /sysadmin itself, which every other page's address starts with: it shows only on its own.
  const showing = (to: string) => path === to || (to !== "/sysadmin" && path.startsWith(to + "/"));
  const phone = usePhone();
  const name = useAccess().adminMenu;
  if (!props.items.length) return null;
  const active = props.items.some((item) => showing(item.to));
  // On a phone the left pane is the screen's width, so a menu beside it opens off the screen: the pages open as a
  // list under the entry instead. Picking one closes the pane, as any page change does.
  if (phone) {
    return (
      <NavLink
        component="button"
        label={name}
        leftSection={<IconShieldCog size={18} stroke={1.6} />}
        defaultOpened={active}
        active={active}
        variant="light"
        style={{ borderRadius: "var(--mantine-radius-md)" }}
      >
        {props.items.map((item) => (
          <NavLink
            key={item.to}
            component={RouterLink}
            to={item.to}
            label={item.label}
            leftSection={<item.icon size={16} stroke={1.6} />}
            active={showing(item.to)}
            variant="light"
            style={{ borderRadius: "var(--mantine-radius-md)" }}
          />
        ))}
      </NavLink>
    );
  }
  return (
    <Menu position="right-end" offset={12} width={220} withinPortal>
      <Menu.Target>
        <NavLink
          component="button"
          label={name}
          leftSection={<IconShieldCog size={18} stroke={1.6} />}
          rightSection={<IconChevronRight size={14} />}
          active={active}
          variant="light"
          style={{ borderRadius: "var(--mantine-radius-md)" }}
        />
      </Menu.Target>
      <Menu.Dropdown>
        <Menu.Label>{name}</Menu.Label>
        {props.items.map((item) => (
          <Menu.Item
            key={item.to}
            component={RouterLink}
            to={item.to}
            leftSection={<item.icon size={16} stroke={1.6} />}
            color={showing(item.to) ? "indigo" : undefined}
            fw={showing(item.to) ? 600 : undefined}
          >
            {item.label}
          </Menu.Item>
        ))}
      </Menu.Dropdown>
    </Menu>
  );
}
