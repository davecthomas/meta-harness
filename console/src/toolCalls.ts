// Created by the meta-harness in run t-2b069d4cd0f3:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { JSON_CODE, languageOfPath, SHELL, SHELL_WORD } from "./code/languages";
import { codePart, languageOfOutput, linesFrom, numberedLines, type Part } from "./code/parts";
import { callDuration, modelName, money, numberShort } from "./display";

// How many lines of an output show before the rest folds away.
export const OUTPUT_LINES = 6;

function short(value: unknown, n: number): string {
  const text = typeof value === "string" ? value : JSON.stringify(value ?? "");
  return text.length > n ? text.slice(0, n) + "…" : text;
}

// The text the harness sent: a string, or for one over its limit, `{truncated, chars, preview}`
// (images/harness-pi/server/harness.ts preview), whose cut-off part is said.
export function sent(value: unknown): { text: string; cut: number } {
  if (value && typeof value === "object" && "preview" in (value as Record<string, unknown>)) {
    const v = value as { preview?: unknown; chars?: unknown };
    const text = String(v.preview ?? "");
    return { text, cut: Math.max(0, Number(v.chars) - text.length || 0) };
  }
  return { text: typeof value === "string" ? value : value == null ? "" : JSON.stringify(value), cut: 0 };
}

// A tool call's arguments as an object, also when the harness cut them to a preview of their JSON: the fields
// it can still read whole, such as a command, come back from that preview.
export function argsOf(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !("preview" in (value as Record<string, unknown>))) return value as Record<string, unknown>;
  const { text } = sent(value);
  const found: Record<string, unknown> = {};
  for (const key of ["command", "path", "pattern"]) {
    const match = new RegExp(`"${key}":"((?:\\\\.|[^"\\\\])*)`).exec(text);
    if (match) {
      try { found[key] = JSON.parse(`"${match[1]}"`); } catch { found[key] = match[1]; }
    }
  }
  return found;
}

function field(args: Record<string, unknown>, key: string): string {
  return typeof args[key] === "string" ? String(args[key]) : "";
}

// A tool call as a person reads it: a command as it would be typed, a file tool with its file.
export function callParts(tool: string, value: unknown): Part[] {
  const args = argsOf(value);
  if (tool === "bash" && field(args, "command")) return ["$ ", codePart(SHELL, field(args, "command"))];
  const words = named(tool, args);
  return words === null ? [`${tool} `, codePart(JSON_CODE, short(value ?? {}, 160))] : [words];
}

// A command that only prints one file, or some of its lines: cat, head, tail or sed -n. It may come after a cd, and go
// through head, tail or cut -c, which leave each line a line of the file.
const CD = /^\s*(?:cd [^\s;&|]+ ?(?:&&|;) ?)?/.source;
const FILE = /([\w./@+-]*\w)/.source;
const LIMITS = /(?: ?\| ?(?:(?:head|tail)(?: -(?:n ?)?[+-]?\d+)?|cut -c ?[\d,-]+))*\s*$/.source;
const PRINTS = new RegExp(`${CD}(?:cat|(?:head|tail|sed -n)(?: (?:-[a-z]?\\d*|\\+?\\d+|(["']?)[\\d,$p]+\\1))*) ${FILE}${LIMITS}`);
// A command that searches one file and numbers the lines it prints.
const OPTIONS = /(?: (?:-\w*[ABCm] \d+|-[\w-]+(?:=\S+)?))*/.source;
const NUMBERS = new RegExp(`${CD}(?:grep|rg)${OPTIONS} (?:-\\w*n\\w*(?: \\d+)?|--line-number)${OPTIONS} ${SHELL_WORD} ${FILE}${LIMITS}`);

// What a call gives back, as its arguments name it: a file's lines, each after its number when `numbered`. No file when
// they name none.
export interface Shown {
  file: string;
  numbered: boolean;
}

export function fileShown(tool: string, value: unknown): Shown {
  const args = argsOf(value);
  if (tool === "read") return { file: field(args, "path"), numbered: false };
  const command = tool === "bash" ? field(args, "command") : "";
  const searched = NUMBERS.exec(command)?.[1];
  return { file: searched ?? PRINTS.exec(command)?.[2] ?? "", numbered: searched !== undefined };
}

function named(tool: string, args: Record<string, unknown>): string | null {
  const path = field(args, "path");
  const pattern = field(args, "pattern");
  if (path && pattern) return `${tool} ${pattern} in ${path}`;
  if (path) return `${tool} ${path}`;
  if (pattern) return `${tool} ${pattern}`;
  return null;
}

// The one line a call reads as: a command's first line, with how many lines it has when more than one.
export function callTitle(tool: string, value: unknown): string {
  const args = argsOf(value);
  const command = field(args, "command");
  if (tool === "bash" && command) {
    const lines = command.replace(/\s+$/, "").split("\n");
    return `$ ${lines[0]}${lines.length > 1 ? ` (${lines.length} lines)` : ""}`;
  }
  return named(tool, args) ?? `${tool} ${short(value ?? {}, 120)}`;
}

// The arguments that hold a file's text, in the tools that change a file.
const FILE_TEXT = new Set(["content", "oldText", "newText"]);

// The whole call: a command as typed, or one `name: value` line for each other argument.
export function bodyParts(tool: string, value: unknown): Part[] {
  const args = argsOf(value);
  const command = field(args, "command");
  if (tool === "bash" && command) return [codePart(SHELL, command)];
  const keys = Object.keys(args);
  if (keys.length === 0) return [sent(value).text];
  const language = languageOfPath(field(args, "path"));
  return keys.flatMap((key, i): Part[] => {
    const v = args[key];
    const name = `${i ? "\n" : ""}${key}:`;
    if (typeof v === "string") return FILE_TEXT.has(key) ? [`${name} `, codePart(language, v)] : [`${name} ${v}`];
    if (v && typeof v === "object") return [`${name}\n`, codePart(JSON_CODE, JSON.stringify(v, null, 2), 0, Infinity, "  ")];
    return [`${name} ${String(v)}`];
  });
}

// What a call gave back as code, or the lines of it asked for: colored by the escape codes in it, as a diff, or as the
// files its lines are from, which the output says itself or its call does (`shown`). Null for a failed call: what it
// gave back is its error, never the file it asked for.
export function outputParts({ first, rest, cut }: OutputText, shown: Shown | null, from = 0, to = Infinity, indent = ""): Part[] {
  const lines = [...first, ...rest];
  const text = lines.join("\n");
  const language = languageOfOutput(text) || (shown && !shown.numbered ? languageOfPath(shown.file) : "");
  const numbered = language || !shown ? null : numberedLines(lines, shown.numbered ? shown.file : "", cut > 0);
  return linesFrom(numbered ?? [codePart(language, text)], from, to, indent);
}

export interface OutputText {
  // The first OUTPUT_LINES lines, and the lines after them.
  first: string[];
  rest: string[];
  // How many characters the harness did not keep.
  cut: number;
}

// An output with its own line breaks, split into its first lines and the rest.
export function outputText(output: unknown): OutputText {
  const { text, cut } = sent(output);
  const trimmed = text.replace(/\s+$/, "");
  const all = trimmed ? trimmed.split("\n") : [];
  return { first: all.slice(0, OUTPUT_LINES), rest: all.slice(OUTPUT_LINES), cut };
}

// The model a call asked for, by its name alone: its event holds the engine and the model apart.
export function askedModel(p: Record<string, any>): string {
  return modelName(p.engine ? `${p.engine}:${p.model}` : String(p.model));
}

// A call's model: the exact version that answered, and the model it asked for when the event names none.
export function callModel(p: Record<string, any>): string {
  return p.model_version || askedModel(p);
}

// The model call that made something, as an API serves it under `provenance` (src/meta_harness/call_provenance.py shown).
// A text is "" when it is not known.
export interface CallProvenance {
  model_version: string;
  model: string;
  provider: string;
  at: string;
  request_id: string;
  fell_back: boolean;
}

// The same facts of a model_call event, which holds them itself. Null for one from before events held them. A call that
// failed can have its time alone.
export function callOf(p: Record<string, any>): CallProvenance | null {
  if (!p.model_version && !p.served_by && !p.request_id && !p.at) return null;
  const served = String(p.served_by ?? "");
  return {
    model_version: String(p.model_version ?? ""),
    model: served.slice(served.indexOf(":") + 1) || String(p.model ?? ""),
    provider: String(p.provider ?? ""),
    at: String(p.at ?? ""),
    request_id: String(p.request_id ?? ""),
    fell_back: p.fell_back === true,
  };
}

// A model call as a line: its tokens, cost and time. A call that failed carries its error and no model.
export function modelCallText(p: Record<string, any>): string {
  if (!p.model) return `model call failed${p.latency_ms == null ? "" : ` after ${callDuration(Number(p.latency_ms))}`}: ${short(p.error ?? p.error_code ?? "no answer", 240)}`;
  return `${numberShort(Number(p.input_tokens))} in · ${numberShort(Number(p.output_tokens))} out · ${money(p.usd)} · ${callDuration(Number(p.latency_ms) || 0)}`;
}
