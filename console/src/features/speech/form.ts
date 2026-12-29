// A form that voice can fill in: what an open page gives the conversation, and what the conversation asks of it. A page
// gives its form with useSpokenForm, and New goal is one that does (goals/steps/SpokenGoal.tsx). Everything here is the
// page's own: its values, its setters and its buttons' handlers. The conversation keeps none of them.

// What a person can give a field, as the planner names it (src/meta_harness/spoken.py KINDS). A `repos` field takes a
// list, an `issues` field a list of refs, a `spec` field a file's path, and an `amount` dollars.
export type FieldKind = "words" | "choice" | "switch" | "amount" | "number" | "repo" | "repos" | "spec" | "issues";

// One value a field takes, with what people call it when that is not the value itself, the name to say first.
export interface FieldChoice {
  value: string;
  words?: string[];
}

// Why something was not done, in one sentence, or null once it was.
export type WhyNot = string | null;

export interface PageField {
  // The name Muxxy fills it in by. A field a route also takes by voice carries the route's name for it.
  name: string;
  label: string;
  // The step that shows it.
  step: number;
  kind: FieldKind;
  value: unknown;
  // The values it takes, when a service lists them: any other is not set.
  choices?: FieldChoice[];
  // Whether those choices are still being read, so none of them can be picked yet.
  reading?: boolean;
  // Whether its step cannot go on until it has a value.
  needed?: boolean;
  // Whether Muxxy wrote the value it holds: a new one is then no change of the person's.
  written?: boolean;
  // Whether its step stays open once voice fills it in, for something that step does next with it.
  stays?: boolean;
  // The least and the most a number takes, and the most characters of words.
  least?: number;
  most?: number;
  longest?: number;
  // The repo a `spec` field's file is in.
  repo?: string;
  // Sets it as typing or picking does. null empties it.
  set: (value: any) => WhyNot | void | Promise<WhyNot | void>;
}

export interface PageStep {
  step: number;
  question: string;
  // Its answer line, "" while it has none.
  answer: string;
  // What it still needs before the person can go on, or null once it lacks nothing.
  lacks: string | null;
}

export interface PageButton {
  label: string;
  // Why it cannot be pressed now, or null when it can.
  why: string | null;
  // Whether Muxxy asks the person first, as it does for a button that saves.
  asks?: boolean;
  // Whether pressing it says what the person answered to the page's own question.
  answers?: boolean;
  // Runs the button's own handler, and resolves once it has done its work: why it did not, or null.
  press: () => WhyNot | void | Promise<WhyNot | void>;
}

// A form as its page draws it now.
export interface PageForm {
  name: string;
  // The page's address, with nothing of the form in it.
  page: string;
  // What the form is for so far, such as the new goal's title. "" when it has no name yet.
  about: string;
  // The open step.
  step: number;
  steps: PageStep[];
  fields: PageField[];
  buttons: PageButton[];
  // Goes on from the open step, as its Continue does. null when it lacks something, and on the last step.
  next: (() => void) | null;
  // Continue's label among the buttons, which `next` presses.
  nextLabel?: string;
  // Whether Muxxy is writing something into the form now.
  busy: boolean;
  // A question the page asks and waits on, "" when it asks none.
  asks: string;
  // What Improve with AI left open for the person to answer.
  questions: string[];
}

// A form as a frame holds it: all of it but what runs on the page.
export type FormState = Omit<PageForm, "fields" | "buttons" | "next" | "nextLabel" | "busy"> & {
  fields: Omit<PageField, "set" | "stays" | "written">[];
  buttons: Omit<PageButton, "press">[];
};

export const stateOf = ({ name, page, about, step, steps, fields, buttons, asks, questions }: PageForm): FormState => ({
  name,
  page,
  about,
  step,
  steps,
  fields: fields.map(({ set: _set, stays: _stays, written: _written, ...shown }) => shown),
  buttons: buttons.map(({ press: _press, ...shown }) => shown),
  asks,
  questions,
});

const empty = (value: unknown): boolean => value === null || value === undefined || value === "" || (Array.isArray(value) && value.length === 0);

// What tells one version of a form from another: the open step and each value but the ones Muxxy wrote. A list or a
// title that lands while the person talks is no change of theirs.
export const holds = ({ step, fields }: PageForm): string => JSON.stringify([step, fields.filter((f) => !f.written && !empty(f.value)).map((f) => [f.name, f.value])]);

// What came of filling in a form. notSet: each field that was not set, with why. pressed: whether the button's
// handler ran. why: why the button was not pressed, or what kept it from doing its work, "" when nothing did.
export interface Filled {
  notSet: { name: string; why: string }[];
  pressed: boolean;
  why: string;
}

// A page's form, as it gives it to the conversation.
export interface SpokenForm {
  form: PageForm;
  // Fills in the values and presses the button, and resolves once the page shows what came of it. yes: the person said
  // yes to a button that asks first.
  fill: (values: Record<string, unknown>, press: string, yes: boolean) => Promise<Filled>;
}
