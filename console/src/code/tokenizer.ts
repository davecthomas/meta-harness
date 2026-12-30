import { createHighlighterCore, guessEmbeddedLanguages, type HighlighterCore, type ThemedToken } from "shiki/core";
import { createJavaScriptRegexEngine } from "shiki/engine/javascript";
import { bundledLanguages, type BundledLanguage } from "shiki/langs";
import dark from "shiki/themes/github-dark-default.mjs";
import light from "shiki/themes/github-light-default.mjs";
import { scriptsIn, type Script } from "./fed";
import { ANSI, MARKDOWN, SHELL } from "./languages";
import type { Block } from "./parts";
import type { Theme, Token, Tokenize } from "./tokens";

// Shiki, which colors code with the grammars and themes VS Code uses. It runs in a worker (tokenizer.worker.ts), so
// none of this file is in the page's own script; a test runs it in place. Each language's grammar is a file of its own,
// fetched the first time a block is in it.

const THEMES: Record<Theme, string> = { dark: dark.name!, light: light.name! };
// A line longer than this stays plain, as one of a minified file does: VS Code stops there too.
const LONGEST_LINE = 20_000;
// How long one line may take. A grammar's first line also waits for its patterns to be built, and a line cut short
// leaves every line after it in the wrong colors, so this is longer than Shiki's own limit.
const LONGEST_LINE_MS = 5_000;
// How often a grammar that did not arrive is fetched, and the first wait between two tries. After that its language
// stays plain until the page is loaded again: a deploy may have replaced the file.
const TRIES = 3;
const FIRST_WAIT_MS = 500;

const UNDERLINED = 4 | 8;

// Tokens drawn alike are one, and space with nothing to draw joins the token before it.
function joined(tokens: ThemedToken[], plain: string): Token[] {
  const out: Token[] = [];
  for (const { content, color, bgColor, fontStyle } of tokens) {
    const shown = !color || color.toLowerCase() === plain.toLowerCase() ? "" : color;
    const style = Math.max(0, fontStyle ?? 0);
    const behind = bgColor ?? "";
    const last = out.at(-1);
    const alike = last && last[1] === shown && last[2] === style && last[3] === behind;
    const space = last && !content.trim() && !behind && !last[3] && !((style | last[2]) & UNDERLINED);
    if (alike || space) last[0] += content.length;
    else out.push([content.length, shown, style, behind]);
  }
  return out;
}

// scripts: the ones a shell text may hold. A test gives none, to see the shell grammar alone.
export function createTokenizer(scripts: (text: string) => Script[] = scriptsIn): Tokenize {
  let started: Promise<HighlighterCore> | undefined;
  const grammars = new Map<string, Promise<boolean>>();

  async function fetched(shiki: HighlighterCore, language: BundledLanguage): Promise<boolean> {
    for (let attempt = 1; attempt <= TRIES; attempt++) {
      try {
        await shiki.loadLanguage(bundledLanguages[language]);
        return true;
      } catch {
        if (attempt < TRIES) await new Promise((done) => setTimeout(done, FIRST_WAIT_MS * 2 ** (attempt - 1)));
      }
    }
    return false;
  }

  // Whether the language's grammar is here, fetched on its first use. False for a name Shiki does not have.
  function ready(shiki: HighlighterCore, language: string): Promise<boolean> {
    if (!Object.hasOwn(bundledLanguages, language)) return Promise.resolve(false);
    let grammar = grammars.get(language);
    if (!grammar) grammars.set(language, (grammar = fetched(shiki, language as BundledLanguage)));
    return grammar;
  }

  // Loads what colors the scripts inside a shell text. One that does not load leaves its script as the shell grammar has
  // it. Loading a grammar again does nothing.
  async function feed(shiki: HighlighterCore, text: string): Promise<void> {
    await Promise.all(scripts(text).map(async ({ language, grammars: rules }) => {
      if (await ready(shiki, language)) await shiki.loadLanguage(...rules).catch(() => undefined);
    }));
  }

  return async ({ language, text }: Block, theme: Theme) => {
    const shiki = await (started ??= createHighlighterCore({ themes: [dark, light], langs: [], engine: createJavaScriptRegexEngine({ forgiving: true }) }));
    if (language !== ANSI) {
      if (!(await ready(shiki, language))) return null;
      // The languages inside it that its own grammar leaves out, such as a fenced block's in a Markdown file.
      await Promise.all(guessEmbeddedLanguages(text, language).map((inner) => ready(shiki, inner)));
      if (shiki.getLanguage(language).name === SHELL) await feed(shiki, text);
    }
    const plain = shiki.getTheme(THEMES[theme]).fg;
    const lines = shiki.codeToTokensBase(text, { lang: language, theme: THEMES[theme], tokenizeMaxLineLength: LONGEST_LINE, tokenizeTimeLimit: LONGEST_LINE_MS });
    // Words keep the color of the text around them.
    return { color: language === ANSI || language === MARKDOWN ? "" : plain, lines: lines.map((line) => joined(line, plain)) };
  };
}
