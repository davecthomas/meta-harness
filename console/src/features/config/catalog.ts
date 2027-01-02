const PROVIDERS = new Map([
  ["openai", "OpenAI"], ["anthropic", "Anthropic"], ["google", "Google"], ["voyage", "Voyage AI"],
  ["typesafe", "TypeSafe (Jev)"], ["bedrock", "Amazon Bedrock"], ["aws", "AWS"], ["xai", "xAI"],
  ["openai-compatible", "OpenAI-compatible"],
]);

// A provider's name for people, from the name the gateway gives it.
export function providerName(id: string): string {
  return PROVIDERS.get(id) ?? id.charAt(0).toUpperCase() + id.slice(1);
}
