import { useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { Button, getDefaultZIndex, Group, Modal, Text } from "@mantine/core";
import { IconDeviceFloppy, IconTrash } from "@tabler/icons-react";
import { UNSAFE_DataRouterContext, useBlocker } from "react-router-dom";
import { NotSent, useAction, type Run } from "../action";
import { ActionButton } from "./ActionButton";

export interface UnsavedChangesOptions {
  // Whether anything differs from how the editor opened.
  dirty: boolean;
  // A line naming what is unsaved: "the new goal 'Fix the save bugs'".
  describe: string;
  // The editor's own save, each send through `run`, so the dialog's Save is busy until it ends. Resolves true
  // when saved. A send that failed throws its error: the dialog stays open and says what the failure means
  // beside Save, such as that nothing changed after a refusal, or to check the page after a lost answer.
  // Resolves false only when it sent nothing (the person closed the editor's own review): the dialog says so.
  // Omit it when saving would make something the person didn't choose to make: the dialog then offers only
  // Keep editing and Discard.
  save?: (run: Run) => Promise<boolean>;
  // Drops the changes.
  discard: () => void;
  // Whether save opens the editor's own dialog (such as a review with a note): the prompt steps aside while
  // it is open, and comes back if that dialog closes without saving.
  saveOpensDialog?: boolean;
  // The editor keeps its place in its own address (a step of a flow, in the query string): a move to another
  // query on the same page is the editor's own and is not asked about. A move to another page still is.
  ownsQuery?: boolean;
}

// The editors open now with something unsaved, so a page that would reload itself (NewVersion) waits for them.
const dirtyEditors = new Set<symbol>();

// Whether any editor on the page holds something unsaved.
export function anyUnsaved(): boolean {
  return dirtyEditors.size > 0;
}

export interface UnsavedChanges {
  // The modal and the route guard: render it once in the editor.
  element: ReactNode;
  // Runs a leave the router doesn't see (closing the editor, a tab inside it), after asking when dirty. `stay`
  // runs instead when the person keeps editing, so a caller waiting on the answer hears it.
  confirm: (leave: () => void, stay?: () => void) => void;
  // Lets the editor leave without asking, after its own save: call it before navigating away.
  release: () => void;
}

// Leaving an editor with unsaved changes asks first: save, discard or keep editing. It covers links,
// the back button and URL changes (through the router), closing the tab or reloading (through the
// browser's own prompt), and any other leave the editor routes through confirm.
export function useUnsavedChanges(options: UnsavedChangesOptions): UnsavedChanges {
  const latest = useRef(options);
  latest.current = options;
  const [self] = useState(() => Symbol("editor"));
  useEffect(() => {
    if (options.dirty) dirtyEditors.add(self);
    else dirtyEditors.delete(self);
    return () => void dirtyEditors.delete(self);
  }, [options.dirty, self]);
  const released = useRef(false);
  const [pending, setPending] = useState<{ go: () => void; stay: () => void } | null>(null);
  // The dialog's Save: busy until the editor's save ends, and a failure said beside it.
  const saving = useAction();
  const { clear } = saving;

  // A new change after a release asks again.
  useEffect(() => {
    if (options.dirty) released.current = false;
  }, [options.dirty]);

  useEffect(() => {
    if (!options.dirty) return;
    const warn = (e: BeforeUnloadEvent) => {
      if (released.current) return;
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [options.dirty]);

  // Each ask starts clean: why the last Save failed belongs to that one.
  const ask = useCallback(
    (go: () => void, stay: () => void) => {
      clear();
      setPending({ go, stay });
    },
    [clear],
  );
  const shouldBlock = useCallback(() => latest.current.dirty && !released.current, []);

  const confirm = useCallback(
    (leave: () => void, stay: () => void = () => undefined) => {
      if (shouldBlock()) ask(leave, stay);
      else leave();
    },
    [ask, shouldBlock],
  );

  // Saves, then leaves. A save that failed or sent nothing keeps the dialog open, with why beside Save.
  async function save(run: Run) {
    if (!pending) return;
    const saveIt = latest.current.save;
    if (!saveIt) return;
    if (!(await saveIt(run))) throw new NotSent("Muxxy sent nothing, so it saved nothing.", "Keep editing, or press Save again.");
    released.current = true;
    const { go } = pending;
    setPending(null);
    go();
  }

  function discard() {
    if (!pending) return;
    latest.current.discard();
    released.current = true;
    const { go } = pending;
    setPending(null);
    go();
  }

  function keepEditing() {
    pending?.stay();
    setPending(null);
  }

  const canSave = !!options.save;
  const element = (
    <>
      <RouteGuard shouldBlock={shouldBlock} ask={ask} ownsQuery={!!options.ownsQuery} />
      {/* Above any dialog open when it asks, such as the one whose action needs the changes saved first. */}
      {/* While Save is out, the dialog stays open, and Keep editing and Discard wait for it. */}
      <Modal
        opened={pending !== null && !(saving.busy && options.saveOpensDialog)}
        onClose={() => !saving.busy && keepEditing()}
        title={canSave ? "Save your changes?" : "Discard your changes?"}
        centered
        zIndex={getDefaultZIndex("modal") + 1}
      >
        <Text size="sm" mb="lg">
          {canSave ? `You have unsaved changes to ${options.describe}.` : `You have unsaved changes to ${options.describe}. Leaving discards them.`}
        </Text>
        <Group justify="flex-end" align="flex-start" gap="sm">
          <Button variant="default" disabled={saving.busy} onClick={keepEditing}>Keep editing</Button>
          <Button color="red" variant="light" leftSection={<IconTrash size={16} />} disabled={saving.busy} onClick={discard}>Discard</Button>
          {canSave && (
            <ActionButton action={saving} doing="Saving…" leftSection={<IconDeviceFloppy size={16} />} run={save}>
              Save
            </ActionButton>
          )}
        </Group>
      </Modal>
    </>
  );

  return {
    element,
    confirm,
    release: () => {
      released.current = true;
    },
  };
}

// The router half: blocks in-app navigation while dirty. useBlocker needs a data router; under a plain
// router (as some tests render) only the browser prompt and confirm guard the editor.
function RouteGuard(props: { shouldBlock: () => boolean; ask: (go: () => void, stay: () => void) => void; ownsQuery: boolean }) {
  const dataRouter = useContext(UNSAFE_DataRouterContext);
  return dataRouter ? <Blocker {...props} /> : null;
}

function Blocker(props: { shouldBlock: () => boolean; ask: (go: () => void, stay: () => void) => void; ownsQuery: boolean }) {
  const blocker = useBlocker(({ currentLocation, nextLocation }) => {
    const moving =
      currentLocation.pathname !== nextLocation.pathname || (!props.ownsQuery && currentLocation.search !== nextLocation.search);
    return moving && props.shouldBlock();
  });
  const { ask } = props;
  useEffect(() => {
    if (blocker.state === "blocked") ask(() => blocker.proceed(), () => blocker.reset());
  }, [blocker, ask]);
  return null;
}
