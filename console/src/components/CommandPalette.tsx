import { useEffect, useMemo, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { Badge, Group, Kbd, Loader, Modal, Stack, Table, Text, TextInput, UnstyledButton } from "@mantine/core";
import { IconSearch } from "@tabler/icons-react";
import { useAccess } from "../access";
import { api, goalLabel, goalStatus } from "../api";
import { bind, givenBy, heldKey, keysShown, offered, type Command } from "../commands";
import { COMMANDS, FEATURES } from "../features";
import { needCommand } from "../features/goals/needCommands";
import { useNeedsYou } from "../features/overview/needsYou";
import { approvedOnItsPage } from "../features/tasks/shownChange";
import { ConfirmDialog } from "./ConfirmButton";
import { Failed } from "./Failed";
import { ReadFailed } from "./ReadFailed";
import { alone, plainKey } from "./rowKeys";
import { Said } from "./Said";
import { statusLabel } from "./status";
import { useData } from "../data";
import { useSettled } from "../hooks";
import { useCommandRunner } from "../runCommand";

// One line of the palette: a command to run, or a goal or task a search found, to open.
interface Row {
  key: string;
  group: "Pages" | "Actions" | "Needs you" | "Goals" | "Tasks";
  label: string;
  detail?: string;
  run: () => void;
}

// The keys the palette and the lists answer themselves. The rest of the list ? shows is every command with a
// shortcut (commands.ts `keys`).
const OWN_KEYS: [string, string][] = [
  ["⌘K / Ctrl+K", "Open the command palette"],
  ["⌘\\ / Ctrl+\\", "Hide or show the left menu"],
  ["j / k", "Move down or up a list"],
  ["Enter", "Open the selected row in a list"],
  ["?", "Show these shortcuts"],
];

// Keyboard shortcuts, shown by ?: the palette's own, then each command's with what the command does.
export function shortcuts(commands: readonly Command[]): [string, string][] {
  const keyed = commands.flatMap((command): [string, string][] => (command.keys ? [[keysShown(command.keys, " / "), command.says.replace(/\.$/, "")]] : []));
  return [...OWN_KEYS.slice(0, 2), ...keyed, ...OWN_KEYS.slice(2)];
}

// The command palette (⌘K or Ctrl+K), the commands' keyboard shortcuts, and ? for the list of them. It holds no
// list of its own: it offers the registry's commands (features/index.ts COMMANDS) whose arguments the open page
// gives, each item of the needs list as its first button's command (needCommands.ts), and the goals and tasks a
// search finds. A command that opens a page opens it; one that sends runs through useAction, after its question
// when its button asks first, so the answer shows on every page as it does after a press; and one the console
// does itself runs the function its button runs.
export function CommandPalette() {
  const { pathname } = useLocation();
  const access = useAccess();
  const [open, setOpen] = useState(false);
  const [help, setHelp] = useState(false);
  const [q, setQ] = useState("");
  const [at, setAt] = useState(0);
  // The command whose question is open, and the one whose send is under way.
  const [asking, setAsking] = useState<Command | null>(null);
  const [ran, setRan] = useState<string | null>(null);
  const pending = useRef<string | null>(null);
  const { busy, failed, clear, open: visit, runCommand } = useCommandRunner();
  const needs = useNeedsYou().items;

  // What this person may run on this page, each with its arguments given. On a goal's page the goal's row says
  // which of its moves it offers now: the page shows the same row, so the store reads it once.
  // A task its reader may not change (its row's `mine`, as a sysadmin reads another user's) offers none of its
  // commands, as its page draws none of its buttons.
  const named = useMemo(() => givenBy(FEATURES, pathname), [pathname]);
  const task = useData(named.task ? api.task(named.task) : null).data;
  const held = task?.mine === false;
  // A change a person approves is merged on its page alone. The command that opens the page to approve it stays.
  const merges = !!task && !approvedOnItsPage(task);
  const given = useMemo(() => (held ? { ...named, task: undefined } : named), [named, held]);
  const moves = useData(given.goal ? api.goal(given.goal) : null).data?.moves;
  const mine = useMemo(() => offered(COMMANDS, given, access, moves, merges).map((command) => bind(command, given)), [given, access, moves, merges]);
  const asked = useMemo(() => (needs ?? []).flatMap((item) => needCommand(item) ?? []), [needs]);

  const shut = () => {
    setOpen(false);
    clear();
  };
  const go = (to: string) => () => {
    shut();
    visit(to);
  };
  // Runs a command that takes nothing more (bind), as any caller does (runCommand.ts). The palette shuts at once
  // for anything but a send, and for a send once it is answered; a refusal stays under the list with what to do next.
  const run = (command: Command) => {
    // Its question takes the palette's place, so one dialog is open at a time.
    if (command.asks) return shut(), setAsking(command);
    if (!("send" in command.runs)) return shut(), void runCommand(command);
    setRan(command.id);
    void runCommand(command).then((why) => why ?? shut());
  };
  const latest = useRef({ mine, run, open });
  latest.current = { mine, run, open };

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        // It opens on every command, whatever was last searched for.
        if (!latest.current.open) {
          setQ("");
          setAt(0);
        }
        setOpen((o) => !o);
        return;
      }
      // A shortcut held with ⌘ or Ctrl is no text, so it runs wherever the cursor is.
      const held = (e.metaKey || e.ctrlKey) && !e.altKey ? heldKey(latest.current.mine, e.key) : undefined;
      if (held) {
        e.preventDefault();
        return latest.current.run(held);
      }
      // The palette takes a moment to open and give its field the focus. What is typed meanwhile is its search.
      if (latest.current.open) {
        if (!alone(e) || e.key.length !== 1 || e.key === " ") return;
        e.preventDefault();
        return setQ((was) => was + e.key);
      }
      if (!plainKey(e)) return;
      // A shortcut may be two keys, such as g then o: the first waits for the second, and any other key ends it.
      const begun = pending.current;
      const keys = begun ? `${begun} ${e.key}` : e.key;
      pending.current = null;
      const keyed = latest.current.mine.filter((command) => command.keys);
      const hit = keyed.find((command) => command.keys === keys);
      if (hit) return latest.current.run(hit);
      if (begun) return;
      if (keyed.some((command) => command.keys?.startsWith(`${keys} `))) pending.current = keys;
      else if (e.key === "?") setHelp(true);
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, []);

  // Goals and tasks matching the text, from the planner's search, once the typing pauses; commands match by
  // name. Each text is its own read, so a result never answers another text. While the next text's read is under
  // way, the store keeps what was last found on screen.
  const sought = useSettled(q.trim(), 200);
  const search = useData(open && sought ? api.search(sought) : null, { keep: true });
  const searchFailed = sought ? search.error : null;
  const results = q.trim() && sought && !searchFailed ? search.data : null;
  const found: Row[] = results
    ? [
        ...results.goals.map((g) => ({ key: `goal-${g.id}`, group: "Goals" as const, label: g.title, detail: goalLabel(g) ?? statusLabel(goalStatus(g)), run: go(`/goals/${g.id}`) })),
        ...results.tasks.map((t) => ({ key: `task-${t.id}`, group: "Tasks" as const, label: t.title, detail: statusLabel(t.shown ?? t.status), run: go(`/tasks/${t.id}`) })),
      ]
    : [];

  // A page's command is listed under Pages, anything else a person does under Actions, and what the needs list
  // asks under Needs you.
  const row = (group: Row["group"] | null) => (command: Command): Row => ({
    key: command.id,
    group: group ?? (command.id.startsWith("pages.") ? "Pages" : "Actions"),
    label: command.label,
    run: () => run(command),
  });
  const text = q.trim().toLowerCase();
  const shown = [...[...mine.map(row(null)), ...asked.map(row("Needs you"))].filter((r) => !text || r.label.toLowerCase().includes(text)), ...found];
  useEffect(() => setAt(0), [q, found.length]);

  const confirmed = asking?.runs;
  return (
    <>
      <Modal
        opened={open}
        onClose={shut}
        withCloseButton={false}
        size="lg"
        yOffset="10vh"
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") setAt((i) => Math.min(shown.length - 1, i + 1));
          if (e.key === "ArrowUp") setAt((i) => Math.max(0, i - 1));
          if (e.key === "Enter" && shown[at] && !busy) shown[at].run();
        }}
      >
        <TextInput
          data-autofocus
          aria-label="Search the console"
          placeholder="Go to a page, find a goal or task, or run an action"
          leftSection={<IconSearch size={16} />}
          value={q}
          onChange={(e) => setQ(e.currentTarget.value)}
          mb="sm"
        />
        <Stack gap={2} data-testid="palette-results" aria-busy={busy || undefined}>
          {shown.map((r, i) => (
            <UnstyledButton
              key={r.key}
              disabled={busy}
              onClick={r.run}
              onMouseEnter={() => setAt(i)}
              p={6}
              style={{ borderRadius: 6, background: i === at ? "var(--mantine-color-default-hover)" : undefined }}
            >
              <Group justify="space-between" wrap="nowrap">
                <Text size="sm" truncate>{r.label}</Text>
                <Group gap={6} wrap="nowrap">
                  {r.detail && <Text size="xs" c="dimmed"><Said raw={r.detail} inline /></Text>}
                  {busy && ran === r.key && <Loader size={12} aria-label="Working" />}
                  <Badge size="xs" variant="light">{r.group}</Badge>
                </Group>
              </Group>
            </UnstyledButton>
          ))}
          {failed && <Failed failure={failed} />}
          {searchFailed && <ReadFailed what="the goals and tasks that match" error={searchFailed} more={search.more} retries="Type again to retry; the pages and actions above still work." />}
          {shown.length === 0 && !searchFailed && <Text size="sm" c="dimmed">Nothing matches.</Text>}
        </Stack>
      </Modal>
      {asking?.asks && confirmed && "send" in confirmed && (
        <ConfirmDialog
          opened
          onClose={() => setAsking(null)}
          title={asking.asks.title}
          says={asking.asks.says}
          confirm={asking.asks.confirm}
          cancel={asking.asks.cancel}
          onConfirm={(send) => send(confirmed.described({}))}
        />
      )}
      <Modal opened={help} onClose={() => setHelp(false)} title="Keyboard shortcuts">
        <Table>
          <Table.Tbody>
            {shortcuts(mine).map(([keys, what]) => (
              <Table.Tr key={keys}>
                <Table.Td><Kbd>{keys}</Kbd></Table.Td>
                <Table.Td><Text size="sm">{what}</Text></Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      </Modal>
    </>
  );
}
