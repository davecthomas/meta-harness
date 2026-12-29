// The language a piece of code is in, by the name Shiki has for it (or one of its aliases): read from a file's name or
// from the name on a fenced code block, never guessed from the code. Shiki's aliases hold most file endings ("py",
// "tsx", "yml"), so the tables here hold only what they miss. A name Shiki does not know leaves the code plain
// (tokenizer.ts).

export const SHELL = "shellscript";
// One word of a shell command as typed, quotes and all, as a piece of a pattern.
export const SHELL_WORD = /(?:[^\s'"`|&;<>()\\]|\\.|"(?:[^"\\]|\\.)*"|'[^']*')+/.source;
export const JSON_CODE = "json";
// A terminal's output with escape codes, which Shiki draws in the colors they name.
export const ANSI = "ansi";
export const DIFF = "diff";
// What a person or a model writes in words.
export const MARKDOWN = "markdown";

const ENDINGS: Record<string, string> = {
  pyi: "python", rake: "ruby", gemspec: "ruby", ex: "elixir", exs: "elixir", hrl: "erlang", ml: "ocaml", mli: "ocaml",
  h: "cpp", hh: "cpp", hpp: "cpp", hxx: "cpp", cc: "cpp", cxx: "cpp", inl: "cpp", ino: "cpp", m: "objective-c", mm: "objective-cpp",
  csx: "csharp", fsi: "fsharp", fsx: "fsharp", sc: "scala", sbt: "scala", gradle: "groovy", cljs: "clojure", cljc: "clojure", edn: "clojure",
  pl: "perl", pm: "perl", phtml: "php", pas: "pascal", adb: "ada", ads: "ada", cr: "crystal", el: "emacs-lisp", scm: "scheme", rkt: "racket",
  sol: "solidity", vhd: "vhdl", s: "asm", wat: "wasm", vert: "glsl", frag: "glsl", purs: "purescript", hx: "haxe",
  htm: "html", xhtml: "html", svg: "xml", xsd: "xml", plist: "xml", csproj: "xml", ndjson: "jsonl", ipynb: "json", webmanifest: "json", map: "json",
  cfg: "ini", conf: "ini", editorconfig: "ini", env: "dotenv", service: "systemd", timer: "systemd",
  ksh: "shellscript", psm1: "powershell", psd1: "powershell", mk: "make", patch: DIFF, sty: "latex", bib: "bibtex",
  j2: "jinja", jinja2: "jinja", mustache: "handlebars",
};

// Files known by their whole name.
const NAMES: Record<string, string> = {
  dockerfile: "docker", containerfile: "docker", makefile: "make", gnumakefile: "make", justfile: "just", "cmakelists.txt": "cmake",
  gemfile: "ruby", rakefile: "ruby", podfile: "ruby", vagrantfile: "ruby", jenkinsfile: "groovy", build: "python", "build.bazel": "python",
  codeowners: "codeowners", "nginx.conf": "nginx", ".env": "dotenv", ".bashrc": SHELL, ".zshrc": SHELL, ".profile": SHELL, ".prettierrc": "json",
  "uv.lock": "toml", "poetry.lock": "toml", "cargo.lock": "toml", "flake.lock": "json",
};

// The language of a file, by its name; "" when its name says none.
export function languageOfPath(path: string): string {
  const name = path.slice(path.lastIndexOf("/") + 1).toLowerCase();
  if (NAMES[name]) return NAMES[name];
  if (/^(docker|container)file\./.test(name)) return "docker";
  const dot = name.lastIndexOf(".");
  return dot < 0 ? "" : named(name.slice(dot + 1));
}

// The language a name says, such as the one on a fenced code block.
export function named(name: string): string {
  const key = name.toLowerCase();
  return ENDINGS[key] ?? key;
}

// The line that opens a fenced code block in Markdown: its marks, and the name after them. A line that also closes the
// marks is code inside a sentence.
export const FENCE = /^\s*(```+|~~~+)\s*([\w+#.-]*)[^`]*$/;
