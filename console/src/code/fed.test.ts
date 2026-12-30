import { bundledLanguages, type BundledLanguage } from "shiki/langs";
import { describe, expect, test } from "vitest";
import { FED, scriptsIn } from "./fed";
import { SHELL } from "./languages";
import { createTokenizer } from "./tokenizer";

// Every color here comes from the tokenizer the worker runs, whose engine drops a pattern it cannot read and says
// nothing. `alone` colors a command with the shell grammar and nothing added to it.
const tokenize = createTokenizer();
const alone = createTokenizer(() => []);

// How each character of a text is drawn. A space has no color of its own, so it says nothing.
async function drawn(language: string, text: string, by = tokenize): Promise<string[]> {
  const { lines } = (await by({ language, text }, "dark"))!;
  const styles = lines.map((line) => line.flatMap(([length, color, style]) => Array<string>(length).fill(`${color} ${style}`)));
  return text.split("\n").flatMap((line, i) => [...line, "\n"].map((letter, at) => (letter.trim() ? styles[i][at] ?? " 0" : "")));
}

const PYTHON = "import re\ndef f(x):  # it's one\n    return \"\"\"a\nb\"\"\" + str(x)";
const SCRIPT = "const s = `a\nb`; // it's one\nexport default (x) => ({ y: x + 1 });";
const SHELL_SCRIPT = "for f in *.py; do\n  echo \"$f\" # one\ndone";
const SQL = "select count(*) from a -- it's one\nwhere b = 'c';";

const FORMS: [form: string, before: string, script: string, after: string, language: string][] = [
  ["a here-document for python", "cd /w && python3 - <<'E'\n", PYTHON, "\nE\necho done", "python"],
  ["one with no quotes on its mark", "python - <<EOF\n", PYTHON, "\nEOF", "python"],
  ["one through uv", "uv run --with x python - <<'PY'\n", PYTHON, "\nPY\n", "python"],
  ["one with no dash, sent on", "/usr/bin/python3.12 -u <<\"E\" | tail -5\n", PYTHON, "\nE\nls -la", "python"],
  ["one with arguments, whose output goes to a file", "python3 -W ignore - \"$f\" 'a b' > out.txt 2>&1 <<'E' && echo ok\n", PYTHON, "\nE", "python"],
  ["one whose mark can be indented", "if true; then\n\tpython3 - <<-E\n", "\treturn 1", "\n\tE\nfi", "python"],
  ["one in a loop", "for f in a b; do python3 - \"$f\" <<'E'; done\n", PYTHON, "\nE", "python"],
  ["one in a command inside a string", "x=\"$(python3 - <<'E'\n", PYTHON, "\nE\n)\"; echo \"$x\"", "python"],
  ["one for node", "node - <<EOF\n", SCRIPT, "\nEOF\necho done", "javascript"],
  ["one for node with an option", "node --input-type=module <<'EOF'\n", SCRIPT, "\nEOF", "javascript"],
  ["one for tsx", "npx tsx <<'EOF'\n", SCRIPT, "\nEOF", "typescript"],
  ["one for a shell", "bash <<'EOF'\n", SHELL_SCRIPT, "\nEOF\necho done", SHELL],
  ["one for a shell that takes arguments", "ssh host sh -s -- a b <<EOF\n", SHELL_SCRIPT, "\nEOF", SHELL],
  ["one for a shell with an option that takes a value", "bash -euo pipefail <<'EOF'\n", SHELL_SCRIPT, "\nEOF", SHELL],
  ["one for a database", "docker exec -i db psql -U x \"$DB\" <<SQL\n", SQL, "\nSQL", "sql"],
  ["one for ruby", "ruby - <<'E'\n", "puts [1].map { |x| \"a#{x}\" }", "\nE", "ruby"],
  ["one written to a file", "mkdir -p a && cat > a/b.tsx <<'EOF'\n", "const x = <b>hi</b>;", "\nEOF\nnpm test", "tsx"],
  ["one added to a file named after it", "cat <<EOF >> \"$DIR/b.py\"\n", PYTHON, "\nEOF\necho done", "python"],
  ["one written with tee", "sudo tee /etc/b.yaml > /dev/null <<EOF\n", "a: \"b\"\nrun: |\n  x", "\nEOF\necho done", "yaml"],
  ["one sent on to tee", "cat <<'EOF' | sudo tee -a b.toml\n", "[a]\nb = \"c\"", "\nEOF", "toml"],
  ["a script in single quotes", "ls && python3 -c '", "import re; print(\"a\", re.M)  # b", "' a.txt | head -3", "python"],
  ["one in double quotes, with a shell's variable", "python3 -Xutf8 -c \"", "print('a', $HOME) or len('$x')", "\" 2>&1", "python"],
  ["one over several lines", "python3 -c '\n", "import re\ndef f(x):\n    return \"a\"\nprint(f(1))", "' && echo done", "python"],
  ["one over several lines, its last quote alone", "x=$(node -e \"\n", "const a = {\n  b: 'c', // d\n};", "\n\") && echo done", "javascript"],
  ["one a shell runs", "docker run a sh -lc '", "cd a && echo \"$b\" | wc -l", "' && ls", SHELL],
  ["a query", "psql \"$DB\" -tAc \"", "select count(*) from a where b = 'c'", "\" | head -1", "sql"],
  ["a ruby script", "ruby -rjson -e '", "puts [1].to_json.map { |x| x + 1 }", "'", "ruby"],
  ["a perl script", "perl -pi -e '", "s/a(\\d+)/b$1/g; print \"x\" if /c/", "' a.txt", "perl"],
  ["an awk script", "ls -l | awk -F, -v x=1 '", "NR > x { print $1, \"a\" }", "' f", "awk"],
  ["a jq script", "cat a.json | jq -r --arg x 1 '", ".a[] | select(.b == \"c\") | .d", "' | head", "jq"],
];

describe("a script inside a command", () => {
  test.each(FORMS)("%s has its own language's colors, and the command around it keeps the shell's", async (_form, before, script, after, language) => {
    const whole = await drawn(SHELL, before + script + after);
    const plain = await drawn(SHELL, before + script + after, alone);
    const from = [...before].length;
    const to = from + [...script].length;
    expect(whole.slice(from, to)).toEqual((await drawn(language, script)).slice(0, -1));
    expect([...whole.slice(0, from), ...whole.slice(to)]).toEqual([...plain.slice(0, from), ...plain.slice(to)]);
    if (language !== SHELL) expect(plain.slice(from, to)).not.toEqual(whole.slice(from, to));
  });

  // The endings whose files a command most often writes.
  test.each("py ts tsx js jsx json yaml yml toml md css html sql sh go rs rb java tf xml ini".split(" "))("a here-document written to a .%s file has that file's colors", async (ending) => {
    const text = "# one\nimport a from \"b\"; // two\n<a href=\"b\">c</a>\nkey = \"v\"\nselect 1;";
    const command = `cat > src/a.${ending} <<'EOF'\n`;
    expect((await drawn(SHELL, `${command}${text}\nEOF`)).slice(command.length, -4)).toEqual(await drawn(ending, text));
  });

  test("a variable set for the program leaves the script its colors", async () => {
    const found = await drawn(SHELL, `A=1 python3 - <<'E'\n${PYTHON}\nE\necho done`);
    expect(found.slice(20, 20 + PYTHON.length)).toEqual((await drawn("python", PYTHON)).slice(0, -1));
    expect(found.slice(-10)).toEqual(await drawn(SHELL, "echo done"));
  });

  test("a script inside a script a shell reads has its own language's colors too", async () => {
    const text = `bash <<'EOF'\necho a\npython3 - <<'PY'\n${PYTHON}\nPY\necho done\nEOF\nls`;
    const at = text.indexOf(PYTHON);
    const found = await drawn(SHELL, text);
    expect(found.slice(at, at + PYTHON.length)).toEqual((await drawn("python", PYTHON)).slice(0, -1));
    expect(found.slice(text.indexOf("echo done"), text.indexOf("\nEOF"))).toEqual((await drawn(SHELL, "echo done")).slice(0, -1));
  });

  test.each(["bash", "sh"])("a shell text that says it is %s has the same colors", async (name) => {
    const text = `python3 - <<'E'\n${PYTHON}\nE`;
    expect(await drawn(name, text, createTokenizer())).toEqual(await drawn(SHELL, text));
  });

  test("a command that a script only shows is the script's text", async () => {
    const text = "Run this:\npython3 -c 'import re'\nbash <<E";
    const command = "cat > a.md <<'EOF'\n";
    expect((await drawn(SHELL, `${command}${text}\nEOF`)).slice(command.length, -4)).toEqual(await drawn("markdown", text));
  });

  test("a quote written \\\" is the script's own, on one line and over several", async () => {
    const colorsOf = async (text: string, words: string) => {
      const found = (await drawn(SHELL, text)).slice(text.indexOf(words), text.indexOf(words) + words.length);
      return [...new Set(found.filter(Boolean))];
    };
    const [string] = await colorsOf("python3 -c 'a(\"b\")'", '"b"');
    expect(await colorsOf('python3 -c "f(\\"it is\\", 1)"', '\\"it is\\"')).toEqual([string]);
    expect(await colorsOf('python3 -c "f(\\"it is\\", x)"', ", x")).not.toEqual([string]);
    expect(await colorsOf('python3 -c "\nx = \\"\\"\\"a\nb\\"\\"\\"\ny"', '\\"\\"\\"a\nb\\"\\"\\"')).toEqual([string]);
    expect(await colorsOf('node -e "x(\\`a\\`, y)"', "\\`a\\`")).toEqual([string]);
    // In a string or a comment it is one more character of that.
    expect(await colorsOf('python3 -c "f(\'a \\" b\', x)"', ", x")).not.toEqual([string]);
    expect(await colorsOf('python3 -c "x # an \\"a\\" b"', 'an \\"a\\" b')).toHaveLength(1);
  });

  test("what a script leaves open ends with the script", async () => {
    for (const [before, after] of [["node - <<EOF\nconst x = `a", "\nEOF\necho done"], ["python3 -c '# a", "' && echo done"], ["python3 -c '\nx = \"\"\"a\n", "' && echo done"]]) {
      expect((await drawn(SHELL, before + after)).slice(-10), before).toEqual(await drawn(SHELL, "echo done"));
    }
  });
});

// Every grammar is loaded into the tokenizer first, as a page that showed every form has them.
test("a command with no script in it is colored as the shell grammar colors it alone", async () => {
  await tokenize({ language: SHELL, text: FORMS.map(([, before, script, after]) => before + script + after).join("\n") }, "dark");
  for (const command of [
    "npm test -- --run && git status --short | head -20 # python3 - <<'E'",
    "cat <<EOF\nimport re\nEOF\necho done",
    "cat <<'EOF' | wc -l\nimport re\nEOF",
    "cat > notes.txt <<EOF\nimport re\nEOF",
    "git commit -m \"$(cat <<'EOF'\nimport re\nEOF\n)\"",
    "echo \"python3 - <<'E'\"; echo 'node -e \"let a\"'; echo \"$(echo \"b; python3 -c 'import re'\")\"",
    "# python3 -c 'import re'\nls # a; python3 -c 'import re'",
    "python3 a.py <<'E'\nimport re\nE",
    "python3 -m json.tool <<'E'\n{\"import\": 1}\nE",
    "echo python3 - <<'E'\nimport re\nE",
    "bash run.sh <<EOF\nfor a in b\nEOF",
    "node a.js -e \"import re\" && python3 a.py -c 'import re'",
    "grep -c \"import re\" a.py; wc -c 'a'; ./python3-config -c 'import re'",
    "python3 <<< 'import re'",
    "python3 - <<\\E\nimport re\nE\necho done",
    "for f in *.py; do uv run pytest -q \"$f\" || echo \"failed: $f\"; done",
    "curl -s -X POST -d '{\"a\": 1}' \"$URL\" | tee out.txt",
  ]) expect(await drawn(SHELL, command), command).toEqual(await drawn(SHELL, command, alone));
});

test("a script whose grammar does not load is colored as the shell grammar has it", async () => {
  const text = `python3 - <<'E'\n${PYTHON}\nE`;
  const rules = { name: "broken", scopeName: "broken", embeddedLangs: ["nonesuch"], repository: {}, patterns: [] };
  for (const script of [{ language: "nonesuch", grammars: [] }, { language: "python", grammars: [rules] }]) {
    expect(await drawn(SHELL, text, createTokenizer(() => [script])), script.language).toEqual(await drawn(SHELL, text, alone));
  }
});

test("a shell text asks only for the languages of the scripts in it", () => {
  const asked = (text: string) => scriptsIn(text).map(({ language }) => language);
  expect(asked("npm test && cat a.py")).toEqual([]);
  expect(asked("cd a\npython3 - <<'E'\ncat > a.ts <<'F'\nE")).toEqual(["python", "typescript"]);
});

test("every row of the table names a language Shiki has, with that grammar's own scope", async () => {
  for (const { language, scope } of FED) {
    const { default: grammars } = await bundledLanguages[language as BundledLanguage]();
    expect(grammars.at(-1), language).toMatchObject({ name: language, scopeName: scope });
  }
});
