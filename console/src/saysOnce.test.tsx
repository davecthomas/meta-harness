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

test("a fact stated twice in different words fails, in sibling elements too", () => {
  const page = html("<p>Fix merged in #12</p><section><p>Pull request #12 merged</p></section>");
  expect(() => saysOnce(page)).not.toThrow();
  expect(() => saysOnce(page, { facts: [/#12/] })).toThrow();
  expect(() => saysOnce(page, { facts: ["merged"] })).toThrow();
  expect(() => saysOnce(page, { facts: [/#13/, "reverted"] })).not.toThrow();
});
