import { setVoice } from "./said";
import { Fragment, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useChanges } from "./changes";
import { NavLink as RouterLink, Route, Routes, useLocation } from "react-router-dom";
import {
  ActionIcon,
  Alert,
  Anchor,
  AppShell,
  Avatar,
  Box,
  Burger,
  Button,
  Center,
  Group,
  Image,
  Loader,
  Menu,
  NavLink,
  ScrollArea,
  Text,
  Tooltip,
  UnstyledButton,
  useComputedColorScheme,
  useMantineColorScheme,
} from "@mantine/core";
import { useDisclosure, useHotkeys } from "@mantine/hooks";
import { IconEye, IconLayoutSidebarLeftCollapse, IconLayoutSidebarLeftExpand, IconMoon, IconPlus, IconSettings, IconSun } from "@tabler/icons-react";
import { AccessProvider, useServedAccess, type Access } from "./access";
import { api, type View } from "./api";
import { SIGNED_OUT } from "./client";
import { SignIn, signOut } from "./features/auth/SignIn";
import { Inbox } from "./components/Inbox";
import { FEATURES } from "./features";
import { CommandPalette } from "./components/CommandPalette";
import { TalkButton } from "./features/speech/TalkButton";
import { AdminMenu } from "./components/AdminMenu";
import { loadTrackers } from "./features/trackers/refs";
import { KillSwitchBanner, KillSwitchButton } from "./components/KillSwitch";
import { Late } from "./components/Late";
import { OutsideNotice } from "./components/Outside";
import { NavResizeHandle, useNavWidth } from "./components/NavResize";
import { TreeItem } from "./components/NavTree";
import { NewVersion } from "./components/NewVersion";
import { OTHER_VIEWS, switchView, ViewAsBanner, VIEWED_AS, VIEW_BANNER_HEIGHT, type OtherView } from "./components/ViewAs";
import { Announcer } from "./components/Announcer";
import { Celebrate } from "./features/celebrate/Celebrate";
import { Footer } from "./components/Footer";
import { DisplayLocale } from "./components/DisplayLocale";
import { SkipLink, MAIN_ID } from "./components/SkipLink";
import { RouteFocus } from "./components/RouteFocus";
import { NoSuchRecord } from "./components/NoSuchRecord";
import lockup from "./brand/muxxy-lockup.svg";
import symbol from "./brand/muxxy-symbol.svg";
import { LOGO_HEIGHT } from "./brand/sizes";
import { NotSent, type Run } from "./action";
import { forget, readNow, shown, useData } from "./data";
import { ActionIconButton } from "./components/ActionIconButton";
import { ActionButton } from "./components/ActionButton";
import { ActionMenu } from "./components/ActionMenu";

// The navigation's entries, from the features, in order; an entry that names an area of the access table only for
// someone who reads it (access.ts). The Admin section's entries go in one menu at the bottom of the pane.
// Entries with a history (Goals, Tasks) come after the plain links, so their long lists don't push the links down.
// New goal, which sits just above Goals in the pane.
const NEW_GOAL = (
  <NavLink
    component={RouterLink}
    to="/goals/new"
    label="New goal"
    leftSection={<IconPlus size={18} stroke={1.6} />}
    variant="filled"
    active
    mb={4}
    style={{ borderRadius: "var(--mantine-radius-md)" }}
  />
);

function navItems(access: Access, section: "Operate" | "Admin" | "Help") {
  const items = FEATURES.flatMap((f) => f.nav).filter((n) => (!n.area || access.reads(n.area)) && n.section === section);
  const placed = items.filter((n) => !n.last);
  return [...placed.filter((n) => !n.history), ...placed.filter((n) => n.history), ...items.filter((n) => n.last)];
}

function isActive(path: string, to: string): boolean {
  if (to === "/") return path === "/";
  return path === to || path.startsWith(to + "/");
}

// The header's height, and the logo's in it. At 53 pixels the lockup's name has letters about 22 pixels tall,
// which read; at the 32 it once had, on artwork with empty margins, they were 7.
export const HEADER_HEIGHT = 72;
export { LOGO_HEIGHT };
const MENU_HIDDEN = "mh:menu-hidden";

// Whether the menu was hidden last time. Storage that cannot be read leaves it shown.
function readHidden(): boolean {
  try {
    return window.localStorage.getItem(MENU_HIDDEN) === "1";
  } catch {
    return false;
  }
}

function keepHidden(hidden: boolean): boolean {
  try {
    window.localStorage.setItem(MENU_HIDDEN, hidden ? "1" : "0");
  } catch {
    // Not kept: the menu still hides or shows for this visit.
  }
  return hidden;
}

// The button that hides or shows the left menu on a wide screen. A phone has the burger instead.
function MenuToggle({ hidden, onToggle }: { hidden: boolean; onToggle: () => void }) {
  const label = hidden ? "Show the menu" : "Hide the menu";
  return (
    <Tooltip label={`${label} (⌘\\ or Ctrl+\\)`} withArrow>
      <ActionIcon variant="subtle" color="gray" size="lg" onClick={onToggle} aria-label={label} visibleFrom="sm">
        {hidden ? <IconLayoutSidebarLeftExpand size={20} /> : <IconLayoutSidebarLeftCollapse size={20} />}
      </ActionIcon>
    </Tooltip>
  );
}

export function App() {
  const [session, setSession] = useState(0);
  const [login, setLogin] = useState<"expired" | "out" | null>(null);
  const reset = useCallback((next: typeof login) => {
    forget();
    setLogin(next);
    setSession((current) => current + 1);
  }, []);
  if (login) return <SignIn onSignedIn={() => reset(null)} expired={login === "expired"} />;
  return <Session key={session} reset={reset} />;
}

// A session owns every page, draft and pending action. Never render a new identity over the old store.
function Session({ reset }: { reset: (login: "expired" | "out" | null) => void }) {
  // Who is signed in. A read that fails keeps the identity it had, so a session that ends says it ended.
  const me = useData(api.me());
  const identity = me.data?.identity ?? null;
  const owner = useRef<string | null>(null);
  const switched = owner.current !== null && owner.current !== identity;
  useLayoutEffect(() => {
    if (switched) reset(null);
    else owner.current = identity;
  }, [identity, switched, reset]);
  useLayoutEffect(() => {
    const ended = (event: Event) => reset(owner.current && !(event instanceof CustomEvent && event.detail === "logout") ? "expired" : "out");
    window.addEventListener(SIGNED_OUT, ended);
    return () => window.removeEventListener(SIGNED_OUT, ended);
  }, [reset]);
  if (switched) return null;
  return <Console />;
}

function Console() {
  const me = useData(api.me());
  const identity = me.data?.identity ?? null;
  // What the person may do: each area's level, as GET /v1/me serves it. Every page reads it (access.ts).
  const access = useServedAccess();
  // A sysadmin's view: their own, or the console as another role sees it (viewing). Null for everyone else.
  const view = me.data?.view ?? null;
  const viewing = view === "sysadmin" ? null : view;
  // Refused (403) is not the same as unreachable: each says what to do. A read that fails once someone is
  // signed in leaves the page as it is. Nobody signed in (401) is the sign-in screen's.
  const refused = me.data === null && me.error !== null && me.status !== 401 ? me.error : null;
  const notAllowed = me.status === 403;
  const [opened, { toggle, close }] = useDisclosure();
  // On a wide screen the menu can be hidden, for more room on the page; the choice is kept for next time.
  const [hidden, setHidden] = useState(() => readHidden());
  const [navWidth, setNavWidth] = useNavWidth();
  const toggleMenu = useCallback(() => setHidden((was) => keepHidden(!was)), []);
  // The key by its place on the keyboard, so the shortcut works whatever character a layout puts there.
  useHotkeys([["mod+backslash", toggleMenu, { usePhysicalKeys: true }]]);
  // The pane's lists that are closed: Goals, Tasks and Repos start open.
  const [shut, setShut] = useState<Record<string, boolean>>({});
  const location = useLocation();
  // Help's list is open on any Help page and closed elsewhere. A press on its arrow lasts until the person next
  // enters or leaves Help (the press records which side it was made on).
  const inHelp = isActive(location.pathname, "/help");
  const [helpPressed, setHelpPressed] = useState<{ inHelp: boolean; open: boolean } | null>(null);
  if (helpPressed && helpPressed.inHelp !== inHelp) setHelpPressed(null);
  const helpOpened = helpPressed && helpPressed.inHelp === inHelp ? helpPressed.open : inHelp;
  const { setColorScheme } = useMantineColorScheme();

  // The trackers first, so every page can link an issue whichever tracker it is in. refs.ts keeps them.
  const [trackersRead, setTrackersRead] = useState(false);
  useEffect(() => {
    if (identity) void loadTrackers().then(() => setTrackersRead(true));
  }, [identity]);
  // And the locale the pages write numbers and dates in (DisplayLocale), so the first page drawn is in it. A read
  // that fails leaves en-US.
  const display = useData(identity ? api.display() : null);
  const displaySettled = display.data !== null || display.error !== null;
  const who = trackersRead && displaySettled ? identity : null;

  // A signed-in user's saved appearance applies wherever they sign in, and again when they save another.
  // setColorScheme is not a dependency: Mantine makes a new one each time the theme changes, so the effect
  // ran again on every toggle and put the theme it last read back. The toggle took two presses.
  const settings = useData(identity ? api.settings() : null);
  const defaults = useData(identity ? api.settingDefaults() : null);
  const appearance = settings.data?.appearance;
  const applyScheme = useRef(setColorScheme);
  applyScheme.current = setColorScheme;
  useEffect(() => {
    if (appearance) applyScheme.current(appearance === "system" ? "auto" : appearance);
  }, [appearance]);
  // What Muxxy says on every page follows this person's voice: their own setting, else the sysadmin's.
  const own = settings.data?.overrides?.voice;
  const given = defaults.data?.voice;
  const defaultsSettled = defaults.data !== null || defaults.error !== null;
  useEffect(() => {
    if (!settings.data || !defaultsSettled) return;
    setVoice({ tone: own?.tone ?? given?.tone, detail: own?.detail ?? given?.detail });
  }, [settings.data, defaultsSettled, own?.tone, own?.detail, given?.tone, given?.detail]);

  // On a phone, following a link closes the menu: a tab's link changes only the address's query.
  useEffect(close, [location.pathname, location.search, close]);
  // One stream of everything that changes what a page shows, while someone is signed in.
  useChanges(who !== null);

  return (
    <DisplayLocale signedIn={identity !== null}>
    <AccessProvider value={access}>
    <AppShell header={{ height: viewing ? { base: HEADER_HEIGHT + VIEW_BANNER_HEIGHT.base, sm: HEADER_HEIGHT + VIEW_BANNER_HEIGHT.sm } : HEADER_HEIGHT }} navbar={{ width: navWidth, breakpoint: "sm", collapsed: { mobile: !opened, desktop: hidden } }} padding="lg">
      <SkipLink />
      <RouteFocus />
      <AppShell.Header>
        {viewing && <ViewAsBanner view={viewing} />}
        <Group className="header-bar" h={HEADER_HEIGHT} justify="space-between" wrap="nowrap">
          <Group gap="sm" wrap="nowrap">
            <Burger className="header-touch" opened={opened} onClick={toggle} hiddenFrom="sm" size="sm" aria-label="Menu" />
            {who && <MenuToggle hidden={hidden} onToggle={toggleMenu} />}
            <Anchor component={RouterLink} to="/" aria-label="Muxxy" display="flex" style={{ lineHeight: 0 }}>
              <Image src={lockup} alt="Muxxy" h={LOGO_HEIGHT} w="auto" fit="contain" visibleFrom="sm" />
              <Image src={symbol} alt="Muxxy" h={LOGO_HEIGHT} w="auto" fit="contain" hiddenFrom="sm" />
            </Anchor>
          </Group>
          <Group gap="xs" wrap="nowrap" style={{ minWidth: 0 }}>
            {who && <Box visibleFrom="sm"><NewVersion /></Box>}
            {who && access.changes("kill_switch") && <KillSwitchButton />}
            {who && <CommandPalette />}
            {who && <TalkButton />}
            {who && <Inbox />}
            <ColorSchemeToggle />
            {who && <UserMenu who={who} view={view} />}
          </Group>
        </Group>
      </AppShell.Header>

      <AppShell.Navbar p="sm">
        <NavResizeHandle width={navWidth} onChange={setNavWidth} />
        <AppShell.Section grow component={ScrollArea}>
          {navItems(access, "Operate").map((item) => (
            <Fragment key={item.to}>
              {item.to === "/goals" && NEW_GOAL}
              {item.history && who && !refused ? (
                <TreeItem
                  label={item.label}
                  to={item.to}
                  active={location.pathname === item.to}
                  leftSection={<item.icon size={18} stroke={1.6} />}
                  rightSection={item.badge && <item.badge />}
                  opened={!shut[item.to]}
                  onToggle={() => setShut({ ...shut, [item.to]: !shut[item.to] })}
                  bold
                >
                  <item.history />
                </TreeItem>
              ) : (
                <NavLink
                  component={RouterLink}
                  to={item.to}
                  label={item.label}
                  leftSection={<item.icon size={18} stroke={1.6} />}
                  rightSection={item.badge && who && !refused ? <item.badge /> : undefined}
                  active={isActive(location.pathname, item.to)}
                  variant="light"
                  style={{ borderRadius: "var(--mantine-radius-md)" }}
                />
              )}
            </Fragment>
          ))}
        </AppShell.Section>
        <AppShell.Section pt="xs">
          {navItems(access, "Help").map((item) => (
            <TreeItem
              key={item.to}
              label={item.label}
              to={item.to}
              active={location.pathname === item.to}
              leftSection={<item.icon size={18} stroke={1.6} />}
              opened={helpOpened}
              onToggle={() => setHelpPressed({ inHelp, open: !helpOpened })}
              bold
            >
              {/* On a phone, a press on a section closes the menu, also when it is the page already open. */}
              {item.history && <div role="presentation" onClick={(event) => { if ((event.target as Element).closest("a")) close(); }}><item.history /></div>}
            </TreeItem>
          ))}
          <AdminMenu items={navItems(access, "Admin")} />
        </AppShell.Section>
      </AppShell.Navbar>

      {/* A column, so the footer sits at the foot of a short page and after the content of a long one. */}
      <AppShell.Main id={MAIN_ID} tabIndex={-1} style={{ display: "flex", flexDirection: "column", outline: "none" }}>
        <Box style={{ flex: 1 }}>
        {refused ? (
          <Alert color="red" title={notAllowed ? "This account may not open the console" : "The console could not be reached"} maw={640} data-testid="refused">
            <Text size="sm" mb="sm">{refused}</Text>
            {notAllowed ? (
              <Group gap="sm">
                <Text size="sm">Ask an admin to invite this Google account, or sign in with an invited one.</Text>
                <ActionButton size="compact-sm" variant="white" color="red" doing="Signing out…" run={signOut}>Sign out and use another account</ActionButton>
              </Group>
            ) : (
              <Group gap="sm">
                <Text size="sm">Your account is fine. The console may be restarting for a deploy.</Text>
                <Button size="compact-sm" variant="white" color="red" onClick={() => window.location.reload()}>Try again</Button>
              </Group>
            )}
          </Alert>
        ) : who === null ? (
          <Center h={240}><Loader /></Center>
        ) : (
          <>
          <Late />
          <KillSwitchBanner />
          <OutsideNotice />
          <Routes>
            {FEATURES.flatMap((f) => f.routes).map((r) => (
              <Route key={r.path} path={r.path} element={r.area && !access.reads(r.area) ? <AdminOnly viewing={viewing} /> : r.element} />
            ))}
            <Route path="*" element={<NoSuchRecord kind="page" id={location.pathname} />} />
          </Routes>
          </>
        )}
        </Box>
        {who !== null && <Announcer />}
        {who !== null && <Celebrate />}
        <Footer version={who !== null} />
      </AppShell.Main>
    </AppShell>
    </AccessProvider>
    </DisplayLocale>
  );
}

// A page opened by someone who reads none of its areas now: the page is not drawn, since every call it makes would be
// refused. A sysadmin viewing the console as another role is offered the way back.
function AdminOnly({ viewing }: { viewing: OtherView | null }) {
  return (
    <Alert color="yellow" title="This page is for admins" maw={640} data-testid="admin-only">
      {viewing ? (
        <Group gap="sm">
          <Text size="sm">You are viewing Muxxy as {VIEWED_AS[viewing]}, who cannot open this page.</Text>
          <ActionButton size="compact-sm" variant="white" color="gray" doing="Switching…" run={(run) => switchView(run, "sysadmin")}>Back to sysadmin view</ActionButton>
        </Group>
      ) : (
        <>
          <Text size="sm" mb="xs">Ask an admin if you need what it shows.</Text>
          <Anchor component={RouterLink} to="/" size="sm">Overview</Anchor>
        </>
      )}
    </Alert>
  );
}

// The theme, changed here or under Settings, Appearance: both keep it in the person's settings, so it is the
// same on the next visit and on another machine. The theme changes at the press. The press stays busy until
// the settings are read and the theme is saved on them; a save that fails says so beside the button, and the
// theme stays changed for this visit only.
function ColorSchemeToggle() {
  const { setColorScheme } = useMantineColorScheme();
  const dark = useComputedColorScheme("light", { getInitialValueInEffect: true }) === "dark";
  // Shown so the store holds the settings before a press, and keeps them current.
  useData(api.settings());
  async function choose(next: "light" | "dark", run: Run) {
    setColorScheme(next);
    if (shown(api.settings()) === null) await readNow(api.settings());
    const now = shown(api.settings());
    if (!now) throw new NotSent("Muxxy could not read your settings, so it did not save the theme.", "The theme stays until you reload the page.");
    await run(api.saveSettings({ ...now, appearance: next }));
  }
  return (
    <ActionIconButton
      variant="default"
      size="lg"
      className="header-touch"
      label={dark ? "Light theme" : "Dark theme"}
      aria-label="Toggle theme"
      run={(run) => choose(dark ? "light" : "dark", run)}
    >
      {dark ? <IconSun size={18} stroke={1.6} /> : <IconMoon size={18} stroke={1.6} />}
    </ActionIconButton>
  );
}

// The account menu. Signing out is carried out from the pick until the console opens again: the avatar says so,
// and a failure shows under it.
function UserMenu({ who, view }: { who: string; view: View | null }) {
  return (
    <ActionMenu
      position="bottom-end"
      width={280}
      target={(busy) => (
        <UnstyledButton aria-label="Your account" className="header-touch" aria-busy={busy || undefined} disabled={busy}>
          {busy ? <Loader size={24} aria-label="Working" /> : <Avatar name={who} color="initials" radius="xl" size={34} />}
        </UnstyledButton>
      )}
    >
      {(pick) => (
        <>
          <Menu.Label>Signed in with Google</Menu.Label>
          <Menu.Item disabled>{who}</Menu.Item>
          <Menu.Divider />
          <Menu.Item component={RouterLink} to="/settings" leftSection={<IconSettings size={16} />}>Settings</Menu.Item>
          {view === "sysadmin" && OTHER_VIEWS.map((other) => <Menu.Item key={other} leftSection={<IconEye size={16} />} onClick={() => pick((run) => switchView(run, other))}>View as {VIEWED_AS[other]}</Menu.Item>)}
          {view && view !== "sysadmin" && <Menu.Item leftSection={<IconEye size={16} />} onClick={() => pick((run) => switchView(run, "sysadmin"))}>Back to sysadmin view</Menu.Item>}
          <Menu.Item onClick={() => pick(signOut)}>Sign out</Menu.Item>
        </>
      )}
    </ActionMenu>
  );
}
