// The console's half of what Muxxy says (docs/technical-design.md, "What Muxxy says"): the cases a page may not add. A page
// draws server text through Said, an error through ErrorAlert or errorText, a name through IssueLink, TaskName or
// PrLink, and holds no promise of a time. saidRules.test.ts finds each case in console/src and fails a new one.
import ts from "typescript";

// What a sentence may never say: the same list as src/meta_harness/said.py REFUSED, which
// tests/test_said_rules.py checks. "As soon as" states a condition, so it passes.
export const REFUSED = [
  "would fail",
  "will fail",
  "in a moment",
  "within a minute",
  "in a few minutes",
  "shortly",
  "soon",
  "after a wait",
  "after a short wait",
] as const;

// Fields that hold text written for the log, or a decision's own words: a page draws them through Said.
export const RAW = new Set([
  "status_reason", "reason", "refused_reason", "held_reason", "why", "detail", "error", "last_error", "end_reason",
  "message", "ask", "saw", "cause", "summary", "fix",
]);
// The components and helpers inside which each kind of case is drawn right.
const DRAWS_TEXT = new Set(["Said", "Details", "AsWritten", "ErrorAlert", "ReadFailed"]);
// title and text are a drawing's own: an SVG shape's tooltip and label, where a link cannot go.
const DRAWS_NAME = new Set(["IssueLink", "TaskName", "PrLink", "Details", "title", "text"]);
// errorMore: what such an error says of itself, which a page shows only under Details.
const READS_ERRORS = new Set(["errorText", "errorMore", "ErrorAlert"]);
const CLEANS = new Set(["say", "sayInline"]);
const NAMES = new Set(["refLabel", "shortRef"]);

// A plan's, a review's and a conversation's own sentences name tickets: a page draws them through TicketText, Said or
// Markdown, so each ticket in them is a link. Each entry is a receiver's name and the fields of it that hold such text.
export const TICKET_FIELDS: Record<string, string[]> = {
  question: ["says", "note", "answer"],
  finding: ["says", "change"],
  f: ["says", "change"],
  review: ["says"],
  decision: ["says", "note"],
  again: ["says"],
  fix: ["gap", "change"],
  asked: ["question", "answer"],
  p: ["question", "answer"],
  answer: ["answer"],
  found: ["note"],
};
const DRAWS_TICKETS = new Set(["TicketText", "Said", "Markdown", "Details", "AsWritten", "ErrorAlert", "ReadFailed", "title", "text"]);

export type Kind = "raw" | "name" | "promise" | "message" | "ticket" | "address";
export interface Case { file: string; kind: Kind; code: string }

// What a text refuses: each phrase of REFUSED it holds, "as soon as" taken out first.
export function refused(text: string): string[] {
  const plain = text.replace(/\bas soon as\b/gi, "");
  return REFUSED.filter((phrase) => new RegExp(`\\b${phrase.replace(/ /g, "\\s+")}\\b`, "i").test(plain));
}

// The value an expression shows, past the wrappers that keep it: String(x), moneyText(x), x ?? y, x?.y, a ? x : y.
function shown(node: ts.Expression): ts.Expression[] {
  if (ts.isParenthesizedExpression(node) || ts.isNonNullExpression(node) || ts.isAsExpression(node)) return shown(node.expression);
  if (ts.isCallExpression(node) && ts.isIdentifier(node.expression) && ["String", "moneyText"].includes(node.expression.text) && node.arguments[0]) {
    return shown(node.arguments[0]);
  }
  if (ts.isBinaryExpression(node) && (node.operatorToken.kind === ts.SyntaxKind.QuestionQuestionToken || node.operatorToken.kind === ts.SyntaxKind.BarBarToken)) {
    return [...shown(node.left), ...shown(node.right)];
  }
  if (ts.isConditionalExpression(node)) return [...shown(node.whenTrue), ...shown(node.whenFalse)];
  return [node];
}

const isTicketField = (node: ts.Expression) => {
  if (!ts.isPropertyAccessExpression(node)) return false;
  const from = node.expression;
  const name = ts.isIdentifier(from) ? from.text : ts.isPropertyAccessExpression(from) ? from.name.text : "";
  return TICKET_FIELDS[name]?.includes(node.name.text) ?? false;
};

// Whether a text builds a ticket's address: a tracker's issue page, or its issue_url_prefix. refs.ts alone does.
const buildsAddress = (text: string) => /https?:\/\/[^\s"']*\/(issues|browse)\//.test(text);

const isRaw = (node: ts.Expression) => ts.isPropertyAccessExpression(node) && RAW.has(node.name.text);

// The names of the JSX elements, the calls and the functions a node sits inside.
function within(node: ts.Node): Set<string> {
  const names = new Set<string>();
  for (let at: ts.Node | undefined = node.parent; at; at = at.parent) {
    if (ts.isJsxElement(at)) names.add(at.openingElement.tagName.getText());
    else if (ts.isJsxSelfClosingElement(at)) names.add(at.tagName.getText());
    else if (ts.isCallExpression(at)) names.add(at.expression.getText());
    else if ((ts.isFunctionDeclaration(at) || ts.isVariableDeclaration(at)) && at.name) names.add(at.name.getText());
  }
  return names;
}

// Whether a node is drawn as the page's own text: inside a JSX child. A label read aloud and a window's title
// are attributes and a picker's option is data, none of which can hold a link.
function onPage(node: ts.Node): boolean {
  for (let at: ts.Node | undefined = node.parent; at; at = at.parent) {
    if (ts.isJsxAttribute(at) || ts.isObjectLiteralExpression(at)) return false;
    if (ts.isJsxExpression(at)) return !ts.isJsxAttribute(at.parent);
  }
  return false;
}

const meets = (names: Set<string>, allowed: Set<string>) => [...names].some((name) => allowed.has(name));

// Every case in one file's source.
export function cases(source: string, file: string): Case[] {
  const tree = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, file.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  const found: Case[] = [];
  const add = (kind: Kind, node: ts.Node) => found.push({ file, kind, code: node.getText().replace(/\s+/g, " ") });
  const drawn = (expression: ts.Expression, node: ts.Node) => {
    const names = within(node);
    for (const value of shown(expression)) {
      if (isRaw(value) && !meets(names, DRAWS_TEXT)) add("raw", value);
      else if (isTicketField(value) && !meets(names, DRAWS_TICKETS)) add("ticket", value);
    }
  };
  const visit = (node: ts.Node) => {
    // Drawn on the page: a JSX child, a template's part, or a + operand.
    if (ts.isJsxExpression(node) && node.expression && !ts.isJsxAttribute(node.parent)) drawn(node.expression, node);
    if (ts.isTemplateSpan(node)) drawn(node.expression, node);
    if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.PlusToken) {
      drawn(node.left, node);
      drawn(node.right, node);
    }
    // say or sayInline on a raw field outside Said: the page cleans text the server should have written.
    if (ts.isCallExpression(node) && ts.isIdentifier(node.expression) && CLEANS.has(node.expression.text)) {
      const names = within(node);
      if (node.arguments.some((arg) => shown(arg).some(isRaw)) && !meets(names, DRAWS_TEXT)) add("raw", node);
    }
    if (ts.isCallExpression(node) && ts.isIdentifier(node.expression) && NAMES.has(node.expression.text) && onPage(node) && !meets(within(node), DRAWS_NAME)) {
      add("name", node);
    }
    if (ts.isJsxExpression(node) && node.expression && ts.isPropertyAccessExpression(node.expression) && node.expression.name.text === "pr_url"
      && !ts.isJsxAttribute(node.parent) && !meets(within(node), DRAWS_NAME)) {
      add("name", node.expression);
    }
    if (ts.isPropertyAccessExpression(node) && node.name.text === "message" && ["err", "error", "e"].includes(node.expression.getText())
      && !meets(within(node), READS_ERRORS)) {
      add("message", node);
    }
    if (file !== "features/trackers/refs.ts") {
      if (ts.isPropertyAccessExpression(node) && node.name.text === "issue_url_prefix") add("address", node);
      else if (ts.isTemplateExpression(node) && buildsAddress(node.getText())) add("address", node);
      else if ((ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) && buildsAddress(node.text)) add("address", node);
    }
    if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node) || ts.isTemplateHead(node) || ts.isTemplateMiddle(node) || ts.isTemplateTail(node) || ts.isJsxText(node)) {
      if (!(node.parent && ts.isImportDeclaration(node.parent)) && refused(node.text).length && !inRefusedList(node)) add("promise", node);
    }
    ts.forEachChild(node, visit);
  };
  visit(tree);
  return found;
}

// The list of refused phrases itself is no promise.
function inRefusedList(node: ts.Node): boolean {
  for (let at: ts.Node | undefined = node.parent; at; at = at.parent) {
    if (ts.isVariableDeclaration(at) && at.name.getText() === "REFUSED") return true;
  }
  return false;
}

// A case as the list keeps it: file, kind and code, never a line, as deploy/type_ratchet.py keeps a type error.
export const key = (found: Case) => `${found.file}\t${found.kind}\t${found.code}`;
