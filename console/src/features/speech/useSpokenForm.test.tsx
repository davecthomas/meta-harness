import { useState } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { FORM_QUIET_MS } from "./conversation";
import { fakeTalk, type FakeSocket, type FakeTalk } from "./fakeTalk";
import type { PageField, PageForm } from "./form";
import { useSpokenForm, useTalking } from "./useSpokenForm";

// A page that gives its form to a spoken conversation, on a small form of two steps: a color, which opens the second
// step, and a name and a size there. Nothing here is New goal's (goals/steps/SpokenGoal.test.tsx).

const COLORS = [{ value: "red" }, { value: "blue", words: ["Blue"] }];
const saved = vi.fn<(form: { color: string; name: string }) => string | null>(() => null);

// writing: whether Muxxy is writing into the form. reading: the field whose choices are still being read.
function Form({ conversation, writing, reading }: { conversation: FakeTalk["conversation"]; writing: boolean; reading: string }) {
  const [step, setStep] = useState(1);
  const [color, setColor] = useState("");
  const [name, setName] = useState("");
  const [size, setSize] = useState<number | null>(null);
  const [note, setNote] = useState("");
  const lacks: Record<number, string | null> = { 1: color ? null : "Choose a color.", 2: name ? null : "Type a name." };
  const form: PageForm = {
    name: "Paint",
    page: "/paint",
    about: name,
    step,
    steps: [1, 2].map((n) => ({ step: n, question: n === 1 ? "Which color?" : "What name?", answer: n === 1 ? color : name, lacks: lacks[n] })),
    fields: [
      { name: "color", label: "Color", step: 1, kind: "choice", value: color, choices: COLORS, needed: !color, set: (next: string | null) => setColor(next ?? "") },
      { name: "name", label: "Name", step: 2, kind: "words", value: name, needed: !name, set: (next: string | null) => setName(next ?? "") },
      { name: "size", label: "Size", step: 2, kind: "number", value: size, least: 1, most: 9, set: setSize },
      // What Muxxy wrote by itself, which is no change of the person's.
      { name: "note", label: "Note", step: 2, kind: "words", value: note, written: true, set: setNote },
    ].map((field) => ({ ...field, ...(field.name === reading ? { reading: true } : {}) }) as PageField),
    buttons: [
      ...(step === 1 ? [{ label: "Continue", why: lacks[1], press: () => setStep(2) }] : []),
      { label: "Save", why: lacks[1] ?? lacks[2], asks: true, press: () => saved({ color, name }) },
    ],
    next: step === 1 && !lacks[1] ? () => setStep(2) : null,
    nextLabel: "Continue",
    busy: writing,
    asks: "",
    questions: [],
  };
  useSpokenForm(conversation, form);
  return (
    <>
      <p data-testid="step">{step}</p>
      <input aria-label="Name" value={name} onChange={(e) => setName(e.currentTarget.value)} />
      <button onClick={() => setNote("Written by Muxxy")}>write</button>
    </>
  );
}

// Gives the form only while a conversation is on, as New goal does.
function Page({ conversation, writing = false, reading = "" }: { conversation: FakeTalk["conversation"]; writing?: boolean; reading?: string }) {
  return useTalking(conversation) ? <Form conversation={conversation} writing={writing} reading={reading} /> : <p>no conversation</p>;
}

type Frame = Record<string, any>;
const frames = (socket: FakeSocket, type: string): Frame[] =>
  socket.sent.filter((frame): frame is string => typeof frame === "string").map((frame) => JSON.parse(frame)).filter((frame) => frame.type === type);
const valueOf = (form: Frame, name: string) => form.fields.find((one: Frame) => one.name === name)?.value;

let calls = 0;
async function fill(socket: FakeSocket, given: Frame): Promise<Frame> {
  const id = `f-${++calls}`;
  await act(async () => socket.hears.frame(JSON.stringify({ type: "fill", id, set: {}, press: "", ...given })));
  return waitFor(() => {
    const answer = frames(socket, "filled").find((frame) => frame.id === id);
    expect(answer).toBeDefined();
    return answer!;
  });
}

const quiet = () => act(() => new Promise((done) => setTimeout(done, FORM_QUIET_MS + 60)));

async function open(ui: (fake: FakeTalk) => React.ReactElement = (fake) => <Page conversation={fake.conversation} />) {
  const fake = fakeTalk();
  const page = render(ui(fake));
  act(() => fake.conversation.press());
  const socket = await act(() => fake.started());
  return { fake, socket, page };
}

beforeEach(() => void saved.mockReset().mockReturnValue(null));
afterEach(cleanup);

test("the form is told once as the conversation opens, again when it changes, and as null once the page has none", async () => {
  const { socket, page, fake } = await open();
  const told = () => frames(socket, "form").map((frame) => frame.form);
  expect(told()).toHaveLength(1);
  const [first] = told();
  expect(first).toMatchObject({ name: "Paint", page: "/paint", step: 1, version: expect.any(Number) });
  expect(first.fields[0]).toEqual({ name: "color", label: "Color", step: 1, kind: "choice", value: "", choices: COLORS, needed: true });
  // What runs on the page is no part of the frame.
  expect(JSON.stringify(first)).not.toMatch(/"set"|"press"/);

  // Drawn again with nothing changed, it is not told again.
  page.rerender(<Page conversation={fake.conversation} />);
  await quiet();
  expect(told()).toHaveLength(1);

  // Typing is told once it stops, with a new version.
  for (const value of ["S", "Sk", "Sky"]) fireEvent.change(screen.getByRole("textbox"), { target: { value } });
  await quiet();
  expect(told()).toHaveLength(2);
  expect(valueOf(told()[1], "name")).toBe("Sky");
  expect(told()[1].version).toBeGreaterThan(first.version);

  page.rerender(<p>another page</p>);
  expect(told().at(-1)).toBeNull();
});

test("a fill goes through the form's own setters, opens the next step and answers with the form as it is then", async () => {
  const { socket } = await open();
  const [{ form }] = frames(socket, "form");
  const answer = await fill(socket, { version: form.version, set: { color: "blue" } });
  expect(answer).toMatchObject({ changed: false, not_set: [], pressed: false, why: "", form: { step: 2 } });
  expect(valueOf(answer.form, "color")).toBe("blue");
  expect(answer.form.version).toBeGreaterThan(form.version);
  expect(screen.getByTestId("step").textContent).toBe("2");
  // The answer told it: no `form` frame says it again.
  await quiet();
  expect(frames(socket, "form")).toHaveLength(1);
});

test("a fill made against an older form changes nothing, and answers with what the person typed since", async () => {
  const { socket } = await open();
  const [{ form }] = frames(socket, "form");
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "Mine" } });
  const answer = await fill(socket, { version: form.version, set: { name: "Muxxy's" }, press: "Continue" });
  expect(answer).toMatchObject({ changed: true, not_set: [], pressed: false });
  expect(valueOf(answer.form, "name")).toBe("Mine");
  expect(screen.getByRole<HTMLInputElement>("textbox").value).toBe("Mine");

  // Made against the form it answered with, the next one goes through.
  expect(await fill(socket, { version: answer.form.version, set: { name: "Muxxy's" } })).toMatchObject({ changed: false });
  expect(screen.getByRole<HTMLInputElement>("textbox").value).toBe("Muxxy's");
});

test("what Muxxy writes into the form by itself makes no older version of it", async () => {
  const { socket } = await open();
  const [{ form }] = frames(socket, "form");
  fireEvent.click(screen.getByText("write"));
  const answer = await fill(socket, { version: form.version, set: { color: "red" } });
  expect(answer).toMatchObject({ changed: false });
  expect(valueOf(answer.form, "note")).toBe("Written by Muxxy");
});

test("a value the field does not take is not set, and then nothing is pressed", async () => {
  const { socket } = await open();
  const [{ form }] = frames(socket, "form");
  const answer = await fill(socket, { version: form.version, set: { color: "green", size: 12, taste: "sweet" }, press: "Continue" });
  expect(answer.not_set).toEqual([
    { name: "color", why: '"green" is not one of the choices for Color.' },
    { name: "size", why: "Size takes 9 at the most." },
    { name: "taste", why: "The form has no such field now." },
  ]);
  expect(answer).toMatchObject({ pressed: false, why: "It was not pressed, because not everything was filled in.", form: { step: 1 } });
  expect(valueOf(answer.form, "color")).toBe("");
});

test("a button that asks first is pressed only on a yes, and says why it did not do its work", async () => {
  const { socket } = await open();
  let { form } = await fill(socket, { version: frames(socket, "form")[0].form.version, set: { color: "red", name: "Sky" } });
  let answer = await fill(socket, { version: form.version, press: "Save" });
  expect(answer).toMatchObject({ pressed: false, why: "Ask the person first." });
  expect(saved).not.toHaveBeenCalled();

  saved.mockReturnValue("The name is taken. Choose another.");
  ({ form } = answer);
  answer = await fill(socket, { version: form.version, press: "Save", yes: true });
  expect(answer).toMatchObject({ pressed: true, why: "The name is taken. Choose another." });
  expect(saved.mock.calls).toEqual([[{ color: "red", name: "Sky" }]]);
});

test("a button the page holds back is not pressed, even on a yes, and its reason is told", async () => {
  const { socket } = await open();
  const [{ form }] = frames(socket, "form");
  const answer = await fill(socket, { version: form.version, set: { color: "red" }, press: "Save", yes: true });
  expect(answer).toMatchObject({ pressed: false, why: "Type a name.", form: { step: 2 } });
  expect(saved).not.toHaveBeenCalled();
});

test("a fill waits for what Muxxy is writing into the form", async () => {
  const { socket, page, fake } = await open((fake) => <Page conversation={fake.conversation} writing />);
  const [{ form }] = frames(socket, "form");
  await act(async () => socket.hears.frame(JSON.stringify({ type: "fill", id: "f-slow", version: form.version, set: { color: "red" }, press: "" })));
  await quiet();
  expect(frames(socket, "filled")).toHaveLength(0);
  page.rerender(<Page conversation={fake.conversation} />);
  await waitFor(() => expect(frames(socket, "filled")).toHaveLength(1));
});

test("a fill waits for the choices of what the open step needs, and for no others", async () => {
  const { socket, page, fake } = await open((fake) => <Page conversation={fake.conversation} reading="size" />);
  // Step 2 opens and can go on without a size, so its choices hold nothing up.
  const { form } = await fill(socket, { version: frames(socket, "form")[0].form.version, set: { color: "red" } });
  expect(form.step).toBe(2);
  expect(form.fields.find((one: Frame) => one.name === "size").reading).toBe(true);

  // It cannot go on without a name.
  page.rerender(<Page conversation={fake.conversation} reading="name" />);
  await act(async () => socket.hears.frame(JSON.stringify({ type: "fill", id: "f-needed", version: form.version, set: { size: 3 }, press: "" })));
  await quiet();
  expect(frames(socket, "filled")).toHaveLength(1);
  page.rerender(<Page conversation={fake.conversation} />);
  await waitFor(() => expect(frames(socket, "filled")).toHaveLength(2));
});

test("a fill with no form on the page is answered, and so is one the form broke on", async () => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  const { socket, page } = await open();
  const { form } = await fill(socket, { version: frames(socket, "form")[0].form.version, set: { color: "red", name: "Sky" } });
  saved.mockImplementation(() => {
    throw new Error("broke");
  });
  expect(await fill(socket, { version: form.version, press: "Save", yes: true })).toMatchObject({ changed: false, pressed: false, why: "The page could not do this. Ask the person to do it on the screen." });
  page.rerender(<p>another page</p>);
  expect(await fill(socket, { version: form.version, set: { color: "blue" } })).toMatchObject({ changed: true, pressed: false, form: null });
});

test("a page that has a form is opened once its form is told", async () => {
  const { fake, socket, page } = await open(() => <p>another page</p>);
  fake.conversation.can({
    pages: [{ id: "page:/paint", label: "Paint", says: "", phrases: [], takes: {}, address: "/paint", may_open: true, form: true }],
    open: () => {
      setTimeout(() => page.rerender(<Page conversation={fake.conversation} />), 20);
      return Promise.resolve(true);
    },
  });
  await act(async () => socket.hears.frame(JSON.stringify({ type: "open", id: "o-1", address: "/paint" })));
  await waitFor(() => expect(frames(socket, "opened")).toEqual([{ type: "opened", id: "o-1", ok: true }]));
  const kinds = socket.sent.filter((frame): frame is string => typeof frame === "string").map((frame) => JSON.parse(frame).type);
  expect(kinds.indexOf("form")).toBeGreaterThan(-1);
  expect(kinds.indexOf("form")).toBeLessThan(kinds.indexOf("opened"));
});
