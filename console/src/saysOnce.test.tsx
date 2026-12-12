// Created by the meta-harness in run t-bd036949ce9c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render } from "@testing-library/react";
import { expect, test } from "vitest";
import { saysOnce } from "./saysOnce";

const html = (markup: string): Element => render(<div dangerouslySetInnerHTML={{ __html: markup }} />).container;

test("distinct sentences pass", () => {
  expect(() => saysOnce(html("<p>Pull request #12 is open.</p><p>Muxxy waits for its checks.</p>"))).not.toThrow();
});

test("a repeat that differs only in case, punctuation or a ref fails", () => {
  expect(() => saysOnce(html("<p>Muxxy waits for its checks.</p><p>muxxy waits, for its checks</p>"))).toThrow();
  expect(() => saysOnce(html("<p>Pull request #12 merged.</p><div>Pull request <a>#13</a> merged!</div>"))).toThrow();
  expect(() => saysOnce(html("<p>Muxxy waits. Muxxy waits.</p>"))).toThrow();
});

test("an abbreviation or a list item's number ends no sentence", () => {
  // Two sentences that start alike are two sentences, not one said twice.
  expect(() => saysOnce(html("<p>Use e.g. a cache.</p><p>Use e.g. a queue.</p>"))).not.toThrow();
  expect(() => saysOnce(html("<p>1. Add the field.</p><p>1. Run the tests.</p>"))).not.toThrow();
  // The check names the whole sentence said twice.
  expect(() => saysOnce(html("<p>Use e.g. a cache. Use e.g. a cache.</p>"))).toThrow('"Use e.g. a cache."');
  expect(() => saysOnce(html("<p>1. Run the tests.</p><p>Run the tests.</p>"))).toThrow('"Run the tests."');
});

test("a fact stated twice in different words fails, in sibling elements too", () => {
  const page = html("<p>Fix merged in #12</p><section><p>Pull request #12 merged</p></section>");
  expect(() => saysOnce(page)).not.toThrow();
  expect(() => saysOnce(page, { facts: [/#12/] })).toThrow();
  expect(() => saysOnce(page, { facts: ["merged"] })).toThrow();
  expect(() => saysOnce(page, { facts: [/#13/, "reverted"] })).not.toThrow();
});
