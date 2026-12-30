import type { LanguageRegistration } from "shiki/core";
import { SHELL, SHELL_WORD as WORD } from "./languages";

// Scripts inside a shell command, each in the colors of its own language: `python3 - <<'E'`, `cat > a.tsx <<EOF` and
// `node -e '…'`. Shiki's shell grammar colors such a script as one string. Shiki takes more grammars and adds their
// rules to the shell's, so the table below becomes one small grammar for each language, and nothing here reads a
// command itself. A rule looks back from where a script starts at the command before it, and changes no color but the
// script's.

interface Fed {
  // The script's language, by Shiki's name, and the scope Shiki has its grammar under.
  language: string;
  scope: string;
  // The programs that run it, and what the options that take a value look like, so the value is not read as a file.
  program?: string;
  valued?: string;
  // The option before a script in quotes, such as -c. With "" the first word that is no option is the script.
  flag?: string;
  // The argument that says the script comes in on the program's input, where it is not a dash alone.
  input?: string;
  // Whether other words can stand before the script, as a database's name does. For any other program such a word is a
  // file it runs, and what it is fed is that file's data.
  words?: boolean;
  // The endings of its files, for a here-document written to one.
  endings?: string;
}

// Every value but `language` and `scope` is a piece of a pattern.
export const FED: readonly Fed[] = [
  { language: "python", scope: "source.python", program: "python[\\d.]*", valued: "-[WX]", flag: "-\\w*c", endings: "py" },
  { language: "javascript", scope: "source.js", program: "node|bun", valued: "-r|--require|--import", flag: "-\\w*[ep]|--eval|--print", endings: "js|mjs|cjs" },
  { language: "typescript", scope: "source.ts", program: "tsx|ts-node", flag: "-e|--eval", endings: "ts|mts|cts" },
  { language: "tsx", scope: "source.tsx", endings: "tsx" },
  { language: "jsx", scope: "source.js.jsx", endings: "jsx" },
  { language: SHELL, scope: "source.shell", program: "(?:ba|z|da|k)?sh", valued: "-\\w*o", flag: "-\\w*c", input: "-\\w*s", endings: "sh|bash|zsh" },
  { language: "sql", scope: "source.sql", program: "psql|mysql|sqlite3", flag: "-\\w*c|--command|-e|--execute", words: true, endings: "sql" },
  { language: "ruby", scope: "source.ruby", program: "ruby", valued: "-[rI]", flag: "-\\w*e", endings: "rb" },
  { language: "perl", scope: "source.perl", program: "perl", flag: "-\\w*[eE]", endings: "pl|pm" },
  { language: "awk", scope: "source.awk", program: "[gm]?awk", valued: "-[Fv]", flag: "" },
  { language: "jq", scope: "source.jq", program: "jq", valued: "--(?:arg|argjson)\\s+\\w+|--indent", flag: "" },
  { language: "json", scope: "source.json", endings: "json" },
  { language: "yaml", scope: "source.yaml", endings: "ya?ml" },
  { language: "toml", scope: "source.toml", endings: "toml" },
  { language: "ini", scope: "source.ini", endings: "ini" },
  { language: "markdown", scope: "text.html.markdown", endings: "md" },
  { language: "html", scope: "text.html.basic", endings: "html" },
  { language: "css", scope: "source.css", endings: "css" },
  { language: "xml", scope: "text.xml", endings: "xml" },
  { language: "go", scope: "source.go", endings: "go" },
  { language: "rust", scope: "source.rust", endings: "rs" },
  { language: "java", scope: "source.java", endings: "java" },
  { language: "terraform", scope: "source.hcl.terraform", endings: "tf" },
];

// What can follow a command's name: words, and outputs sent to a file.
const REDIRECT = `\\s*>{1,2}(?:&\\d|\\s*${WORD})`;
const REST = `(?:\\s+${WORD}|${REDIRECT})*`;
// Where a command starts, up to its program's name: the variables set for it, a program that runs another, a folder.
const RUNNERS = "sudo|env|exec|command|time|timeout|nohup|xargs|uv|poetry|pipenv|conda|bundle|npx|pnpm|yarn|docker|podman|kubectl|ssh";
const COMMAND = `(?:^|[;&|(\`{!]|\\b(?:do|then|else|elif|if|while|until)\\s)\\s*(?:\\w+=(?:${WORD})?\\s+)*(?:(?:${RUNNERS})(?:\\s+${WORD})*?\\s+)?(?:[\\w.~$\{}-]*\\/)*`;
// The word that ends a here-document, as its start names it.
const MARK = "[^\\s\"'`&;<>()|\\\\]+";
const MARKED = `[\\t ]*(?:"${MARK}"|'${MARK}'|${MARK})(?=[\\s&;<>()|]|$)`;

// The patterns below test the character a script starts at before they look back, so a long line costs little.
const HEREDOC = "(?=<<)";

// Where a here-document in the row's language starts: one its program reads, and one written to a file of its kind.
function documents({ program, valued, input = "-", words, endings }: Fed): string[] {
  const file = `["']?[^\\s"'|&;<>()]*\\.(?:${endings})["']?`;
  const read = words ? REST : `${options(valued)}(?:\\s+(?:${input})${REST}|(?:${REDIRECT})*)`;
  return [
    ...(program ? [`${HEREDOC}(?<=${COMMAND}(?:${program})${read}\\s*)(<<-?)(?=${MARKED})`] : []),
    ...(endings ? [
      `${HEREDOC}(?<=${COMMAND}(?:cat\\s*>{1,2}|tee(?:\\s+-a)?\\s)\\s*${file}${REST}\\s*)(<<-?)(?=${MARKED})`,
      `${HEREDOC}(?<=${COMMAND}cat\\s*)(<<-?)(?=${MARKED}\\s*(?:>{1,2}|\\|\\s*(?:sudo\\s+)?tee(?:\\s+-a)?\\s)\\s*${file}(?:[\\s;&|<>)]|$))`,
    ] : []),
  ];
}

function options(valued?: string): string {
  return `(?:${valued ? `\\s+(?:${valued})\\s*${WORD}|` : ""}\\s+-[\\w-][\\w=.:/@,-]*)*`;
}

// Where a script in quotes starts, for each kind of quote with the characters it can hold on one line.
const QUOTES = [
  { quote: "'", holds: "[^'\\n]", kind: "single" },
  { quote: '"', holds: '(?:[^"\\\\\\n]|\\\\.|\\\\$)', kind: "double" },
];
function quoted({ program, valued, flag, words }: Fed): { quote: string; holds: string; kind: string; start: string }[] {
  if (flag === undefined) return [];
  const before = `${COMMAND}(?:${program})${words ? REST : options(valued)}\\s+${flag && `(?:${flag})[\\s=]*`}`;
  return QUOTES.map((one) => ({ ...one, start: `(?=${one.quote})(?<=${before})` }));
}

type Rule = LanguageRegistration["patterns"][number];

// The row's grammar. Each script is held by a `while`, which is tested at the start of every line before any rule of
// the script's language, so a quote the script leaves open never colors the command after it.
function grammarOf(row: Fed): LanguageRegistration {
  const patterns: Rule[] = [{ include: row.scope }];
  // The shell grammar knows a command by the line or the mark before it. In quotes the first one has neither.
  const inQuotes = row.language === SHELL ? [...patterns, { include: "source.shell#typical_statements" }] : patterns;
  // The name the themes draw in the plain text's color, also inside a string. A script holds no other script, unless
  // it is a shell's.
  const scoped = (kind: string) => `meta.embedded.expression fed.${kind}${row.language === SHELL ? "" : " fed.closed"}`;
  const marks = [{ after: "<", tabs: "" }, { after: "-", tabs: "\\t*" }].map(({ after, tabs }): Rule => ({
    begin: `(?<=${after})[\\t ]*(["']?)(${MARK})(\\1)(.*)`,
    beginCaptures: {
      1: { name: "punctuation.definition.string.heredoc.quote.shell" },
      2: { name: "punctuation.definition.string.heredoc.delimiter.shell" },
      3: { name: "punctuation.definition.string.heredoc.quote.shell" },
      4: { patterns: [{ include: "source.shell#redirect_fix" }, { include: "source.shell#typical_statements" }] },
    },
    while: `^(?!${tabs}\\2$)`,
    contentName: scoped("document"),
    patterns,
  }));
  return {
    name: `fed-${row.language}`,
    scopeName: `fed.${row.language}`,
    injectTo: ["source.shell"],
    // Not in a string, but in a command inside one: "$(python3 - <<'E' …)". No rule is tried inside a shell's comment.
    injectionSelector: "L:source.shell -fed.closed -(string -(string meta.scope.subshell)) -(meta.scope.subshell string)",
    embeddedLangs: [row.language],
    repository: {},
    patterns: [
      ...documents(row).map((begin): Rule => ({
        begin,
        beginCaptures: { 1: { name: "keyword.operator.heredoc.shell" } },
        end: "^\\t*(\\S+)$",
        endCaptures: { 1: { name: "punctuation.definition.string.heredoc.delimiter.shell" } },
        patterns: marks,
      })),
      ...quoted(row).flatMap(({ quote, holds, kind, start }): Rule[] => {
        const mark = { name: `string.quoted.${kind}.shell` };
        const script = { name: scoped(kind), patterns: inQuotes };
        return [
          { match: `${start}(${quote})(${holds}*)(${quote})`, captures: { 1: mark, 2: script, 3: mark } },
          // Over several lines, the last of them holds the quote that ends it.
          {
            begin: `${start}(${quote})`,
            beginCaptures: { 1: mark },
            end: quote,
            endCaptures: { 0: mark },
            patterns: [
              { begin: "\\G", while: `^(?=${holds}*$)`, contentName: scoped(kind), patterns: inQuotes },
              { match: `^(${holds}+)(?=${quote})`, captures: { 1: script } },
            ],
          },
        ];
      }),
    ],
  };
}

// A script in double quotes writes its own quotes as \", which no language's grammar knows for a string.
const ESCAPED: LanguageRegistration = {
  name: "fed-escaped",
  scopeName: "fed.escaped",
  injectTo: ["source.shell"],
  injectionSelector: "L:fed.double -string -comment",
  repository: {},
  patterns: [
    { name: "string.quoted.docstring", begin: '\\\\"\\\\"\\\\"', end: '\\\\"\\\\"\\\\"' },
    { name: "string.quoted.double", begin: '\\\\"', end: '\\\\"|$' },
    { name: "string.template", begin: "\\\\`", end: "\\\\`" },
  ],
};

export interface Script {
  language: string;
  grammars: LanguageRegistration[];
}

const SCRIPTS = FED.map((row) => ({
  language: row.language,
  grammars: [ESCAPED, grammarOf(row)],
  starts: [...documents(row), ...quoted(row).map(({ start }) => start)].map((start) => new RegExp(start, "m")),
}));

// The languages a shell text may hold a script in, with the grammars that color one there. Shiki leaves out a rule
// whose language is not loaded, so each language is loaded before its grammars.
export function scriptsIn(text: string): Script[] {
  return SCRIPTS.filter(({ starts }) => starts.some((start) => start.test(text)));
}
