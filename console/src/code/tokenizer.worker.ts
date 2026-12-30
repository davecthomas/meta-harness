import { createTokenizer } from "./tokenizer";
import type { Answer, Ask } from "./tokens";

// The worker that colors code: one for the page, started on the first code it shows (tokens.ts inWorker).
const tokenize = createTokenizer();

self.onmessage = async ({ data }: MessageEvent<Ask>) => {
  const answer: Answer = { id: data.id, tokens: await tokenize(data.block, data.theme).catch(() => null) };
  self.postMessage(answer);
};
