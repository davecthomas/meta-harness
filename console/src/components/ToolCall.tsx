// Created by the meta-harness in run t-2b069d4cd0f3:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useState } from "react";
import { SegmentedControl, Stack, UnstyledButton, Text } from "@mantine/core";
import { CodeBlock } from "../code/Code";
import { JSON_CODE } from "../code/languages";
import type { Part } from "../code/parts";
import { bodyParts, fileShown, outputBlock, outputText } from "../toolCalls";
import { number } from "../display";

const WRAP = { whiteSpace: "pre-wrap", overflowWrap: "anywhere" } as const;

// A value as the harness recorded it: JSON, or a string as it is.
function Raw({ value, color }: { value: unknown; color?: string }) {
  const text = typeof value === "string";
  return <CodeBlock c={color} style={WRAP} language={text ? "" : JSON_CODE} text={text ? value : JSON.stringify(value, null, 2)} />;
}

// One opened tool call, as a person reads it or as the raw JSON the harness recorded.
export function ToolCall({ tool, args, output, error = false }: { tool: string; args: unknown; output: unknown; error?: boolean }) {
  const [view, setView] = useState("readable");
  const [more, setMore] = useState(false);
  const out = outputText(output);
  const lines: Part[] = [
    out.first.length === 0 && out.cut === 0 ? "(no output)" : { block: outputBlock(out, error ? "" : fileShown(tool, args)), from: 0, to: more ? Infinity : out.first.length, indent: "" },
    (more || out.rest.length === 0) && out.cut > 0 ? `\n… ${number(out.cut)} more characters were not kept` : "",
  ];
  const color = error ? "red" : undefined;
  return (
    <Stack gap={4} data-testid="tool-call">
      <SegmentedControl size="xs" value={view} onChange={setView} data={[{ label: "Readable", value: "readable" }, { label: "Raw JSON", value: "raw" }]} />
      {view === "raw" ? (
        <>
          <Raw value={args} />
          {output !== null && output !== undefined && <Raw value={output} color={color} />}
        </>
      ) : (
        <>
          <CodeBlock style={WRAP} parts={bodyParts(tool, args)} />
          {output !== null && output !== undefined && <CodeBlock c={color} style={WRAP} parts={lines} />}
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
