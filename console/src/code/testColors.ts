import { act } from "@testing-library/react";
import { createTokenizer } from "./tokenizer";
import { tokenizeWith, type Tokenize } from "./tokens";

// Colors code inside a test, with the tokenizer the worker runs and no worker. A test calls it before it draws, and
// every element counts as in view.
export function colorsHere(tokenize: Tokenize = createTokenizer()) {
  const asked: string[] = [];
  const going: Promise<unknown>[] = [];
  window.IntersectionObserver = InView as unknown as typeof IntersectionObserver;
  tokenizeWith((block, theme) => {
    asked.push(block.text);
    const answer = tokenize(block, theme);
    going.push(answer.catch(() => null));
    return answer;
  });
  return {
    // The text of each block that was colored, in order.
    asked,
    // Resolves once every block asked for has its colors on the page.
    colored: () => act(async () => {
      while (going.length) await Promise.all(going.splice(0));
    }),
  };
}

class InView {
  constructor(private tell: IntersectionObserverCallback) {}
  observe(target: Element) {
    this.tell([{ target, isIntersecting: true } as unknown as IntersectionObserverEntry], this as unknown as IntersectionObserver);
  }
  unobserve() {}
  disconnect() {}
}

// The color of the first piece of code that is these words alone, as the browser writes it; "" when none is.
export function colorOf(words: string, within: ParentNode = document): string {
  const span = [...within.querySelectorAll<HTMLElement>("span")].find((el) => el.textContent?.trim() === words && el.style.color && !el.querySelector("span"));
  return span?.style.color ?? "";
}
