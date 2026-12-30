import { startTransition, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { moneyAsSet } from "../../display";
import type { Conversation } from "./conversation";
import type { Filled, PageField, PageForm, WhyNot } from "./form";

// Gives a page's form to the conversation, so Muxxy can read it, fill it in and press its buttons (form.ts). A fill does
// what a hand would, one thing at a time: each value goes through the field's own setter, and the next waits until the
// page shows it, since a later field can depend on an earlier one.

// How long a fill waits for what the person is asked about next, before it answers with the form as it is: what Muxxy
// is writing into the form, such as a description drafted from its issues, and the choices of a field the open step
// needs. Choices of any other field hold nothing up.
const WAIT_MS = 45_000;
const waitsFor = (form: PageForm | null): boolean => !!form && (form.busy || form.fields.some((field) => field.reading && field.needed && field.step === form.step));
const NOT_HERE = "The form has no such field now.";
const NO_BUTTON = "The form has no such button now.";
const ASK_FIRST = "Ask the person first.";
const NOT_PRESSED = "It was not pressed, because not everything was filled in.";

// Whether a conversation is on, for a page that gives its form only then.
export function useTalking(conversation: Conversation): boolean {
  return useSyncExternalStore(conversation.watch, () => ["opening", "listening", "speaking"].includes(conversation.shown().state));
}

// Why a value cannot go in a field, before its setter is asked. Anything can be emptied.
function misfit(field: PageField, value: unknown): WhyNot {
  if (value === null) return null;
  const { label, choices, least, most } = field;
  if (choices) {
    const odd = (Array.isArray(value) ? value : [value]).find((one) => !choices.some((choice) => choice.value === one));
    if (odd !== undefined) return `"${String(odd)}" is not one of the choices for ${label}.`;
  }
  if (typeof value === "number") {
    if (least !== undefined && value < least) return `${label} takes ${said(field, least)} at the least.`;
    if (most !== undefined && value > most) return `${label} takes ${said(field, most)} at the most.`;
  }
  return null;
}
const said = (field: PageField, value: number): string => (field.kind === "amount" ? moneyAsSet(value) : String(value));

export function useSpokenForm(conversation: Conversation, form: PageForm): void {
  // The form as the page last drew it, and null once the page is gone.
  const held = useRef<PageForm | null>(null);
  // What waits for the page to show something, and the last pass it has shown.
  const waiting = useRef<{ ready: () => boolean; go: () => void }[]>([]);
  const [shown, setShown] = useState(0);
  const drawn = useRef(0);
  const passes = useRef(0);

  const [fill] = useState(() => {
    // Resolves once `ready` holds after the page has drawn itself, once the page is gone, or after `ms`.
    const until = (ready: () => boolean, ms?: number) =>
      new Promise<void>((go) => {
        if (!held.current || ready()) return go();
        const one = { ready, go };
        waiting.current.push(one);
        if (ms !== undefined) {
          setTimeout(() => {
            waiting.current = waiting.current.filter((other) => other !== one);
            go();
          }, ms);
        }
      });
    // Resolves once the page shows every change made so far. A step is in the address, and the router draws a new
    // address in a transition, which React draws after everything else: so this waits for a transition of its own.
    const pass = () => {
      const mine = ++passes.current;
      startTransition(() => setShown(mine));
      return until(() => drawn.current >= mine);
    };
    // Twice, since what the page shows can change something in turn, as a new choice empties what hung on the last.
    const settled = async () => {
      await pass();
      await pass();
    };

    // Opens the next step while the open one lacks nothing, up to the step after the last one just filled in. A step
    // with a field that stays keeps the form there.
    async function goOn(filled: PageField[]): Promise<void> {
      const last = Math.max(0, ...filled.map((field) => field.step));
      for (let now = held.current; now?.next && now.step <= last; now = held.current) {
        const { step } = now;
        if (filled.some((field) => field.step === step && field.stays)) return;
        now.next();
        await settled();
        if (held.current?.step === step) return;
      }
    }

    async function pressed(label: string, yes: boolean): Promise<Pick<Filled, "pressed" | "why">> {
      const button = held.current?.buttons.find((one) => one.label === label);
      if (!button) return { pressed: false, why: NO_BUTTON };
      if (button.why) return { pressed: false, why: button.why };
      if (button.asks && !yes) return { pressed: false, why: ASK_FIRST };
      const why = await button.press();
      await settled();
      return { pressed: true, why: why ?? "" };
    }

    return async (values: Record<string, unknown>, press: string, yes: boolean): Promise<Filled> => {
      await settled();
      const from = held.current;
      const notSet: Filled["notSet"] = [];
      const filled: PageField[] = [];
      for (const [name, value] of Object.entries(values)) {
        const field = held.current?.fields.find((one) => one.name === name);
        const why = field ? misfit(field, value) ?? (await field.set(value)) : NOT_HERE;
        if (why) notSet.push({ name, why });
        else if (field) filled.push(field);
        await settled();
      }
      await goOn(filled);
      let done: Pick<Filled, "pressed" | "why"> = { pressed: false, why: "" };
      // A step that opened the next by itself has had its Continue pressed.
      if (press && press === from?.nextLabel && held.current?.step !== from.step) done = { pressed: true, why: "" };
      else if (press) done = notSet.length ? { pressed: false, why: NOT_PRESSED } : await pressed(press, yes);
      const by = Date.now() + WAIT_MS;
      while (waitsFor(held.current) && Date.now() < by) {
        await until(() => !waitsFor(held.current), by - Date.now());
        await settled();
      }
      return { notSet, ...done };
    };
  });

  // Before the page is painted, so the conversation never holds an older form than the person sees.
  useLayoutEffect(() => {
    held.current = form;
    drawn.current = shown;
    conversation.form({ form, fill });
  });
  // After the page's own effects, which can change the form in turn.
  useEffect(() => {
    const [ready, rest] = [waiting.current.filter((one) => one.ready()), waiting.current.filter((one) => !one.ready())];
    waiting.current = rest;
    for (const one of ready) one.go();
  });
  useLayoutEffect(
    () => () => {
      held.current = null;
      conversation.form(null);
      for (const one of waiting.current.splice(0)) one.go();
    },
    [conversation],
  );
}
