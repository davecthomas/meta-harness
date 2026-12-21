// Created by the meta-harness in run t-2b069d4cd0f3:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useState } from "react";
import { Code, SegmentedControl, Stack, UnstyledButton, Text } from "@mantine/core";
import { callBody, outputText } from "../toolCalls";
import { number } from "../display";

const WRAP = { whiteSpace: "pre-wrap", overflowWrap: "anywhere" } as const;

function json(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

// One opened tool call, as a person reads it or as the raw JSON the harness recorded.
export function ToolCall({ tool, args, output, error = false }: { tool: string; args: unknown; output: unknown; error?: boolean }) {
  const [view, setView] = useState("readable");
  const [more, setMore] = useState(false);
  const out = outputText(output);
  const color = error ? "red" : undefined;
  return (
    <Stack gap={4} data-testid="tool-call">
      <SegmentedControl size="xs" value={view} onChange={setView} data={[{ label: "Readable", value: "readable" }, { label: "Raw JSON", value: "raw" }]} />
      {view === "raw" ? (
        <>
          <Code block style={WRAP}>{json(args)}</Code>
          {output !== null && output !== undefined && <Code block c={color} style={WRAP}>{json(output)}</Code>}
        </>
      ) : (
        <>
          <Code block style={WRAP}>{callBody(tool, args)}</Code>
          {output !== null && output !== undefined && (
            <Code block c={color} style={WRAP}>
              {out.first.length === 0 && out.cut === 0 ? "(no output)" : out.first.join("\n")}
              {more && out.rest.length > 0 ? `\n${out.rest.join("\n")}` : ""}
              {(more || out.rest.length === 0) && out.cut > 0 ? `\n… ${number(out.cut)} more characters were not kept` : ""}
            </Code>
          )}
          {!more && out.rest.length > 0 && (
            <UnstyledButton onClick={() => setMore(true)}>
              <Text size="xs" c="blue">{out.rest.length} more line{out.rest.length === 1 ? "" : "s"}</Text>
            </UnstyledButton>
          )}
        </>
      )}
    </Stack>
  );
}
