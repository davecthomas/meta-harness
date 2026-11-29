import { useEffect, useState } from "react";
import { StateLabel } from "../../components/StateLabel";
import { Button, Group, Paper, PasswordInput, Stack, Text, Title } from "@mantine/core";
import { call } from "../../client";
import { ErrorAlert } from "../../components/ui";

// One provider's key, as the planner reports it: whether it is set, and its last four characters. Never the key.
export interface ModelKey {
  provider: string;
  name: string;
  set: boolean;
  hint: string;
  set_at: string | null;
}

export interface ModelKeys {
  // False when the deployment has not turned users' own keys on: every run then uses the deployment's keys.
  enabled: boolean;
  // An admin with no key of their own: the deployment's keys pay for their work.
  deployment_keys?: boolean;
  keys: ModelKey[];
}

export const keysApi = {
  mine: () => call<ModelKeys>("/v1/me/keys"),
  set: (provider: string, key: string) => call<ModelKeys>(`/v1/me/keys/${provider}`, { method: "PUT", body: JSON.stringify({ key }) }),
  remove: (provider: string) => call<ModelKeys>(`/v1/me/keys/${provider}`, { method: "DELETE" }),
};

const say = (err: unknown): string => (err instanceof Error ? err.message : String(err));

// The signed-in user's own model provider keys, on their Settings page: one for each provider, set or removed
// here. Their keys pay for every model call made for their work. A saved key is never shown again: the field
// empties and the row says which key is set by its last four characters.
export function ModelKeysSection() {
  const [found, setFound] = useState<ModelKeys | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [typed, setTyped] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);
  useEffect(() => {
    keysApi.mine().then(setFound, (err) => setError(`${say(err)}. Reload the page to try again.`));
  }, []);
  if (found && !found.enabled) return null;

  const act = async (provider: string, action: () => Promise<ModelKeys>, again: string) => {
    setBusy(provider);
    setError(null);
    try {
      setFound(await action());
      setTyped((now) => ({ ...now, [provider]: "" }));
    } catch (err) {
      setError(`${say(err)}. Press ${again} to try again.`);
    } finally {
      setBusy(null);
    }
  };

  return (
    <Paper p="md" withBorder maw={720} mb="lg" data-testid="model-keys">
      <Title order={4} mb="sm">Model keys</Title>
      <Text size="sm" c="dimmed" mb="md">Your keys pay for every model call made for your work.</Text>
      <ErrorAlert error={error} />
      <Stack gap="sm">
        {(found?.keys ?? []).map((key) => {
          const value = typed[key.provider] ?? "";
          return (
            <form
              key={key.provider}
              data-testid={`model-key-${key.provider}`}
              onSubmit={(e) => {
                e.preventDefault();
                void act(key.provider, () => keysApi.set(key.provider, value), "Save");
              }}
            >
              <Group gap="sm" align="flex-end" wrap="wrap">
                <PasswordInput
                  id={`model-key-${key.provider}-input`}
                  label={
                    <Group gap={6} component="span">
                      {key.name}
                      {key.set ? <StateLabel state="good">{`Set, ends in ${key.hint}`}</StateLabel> : <StateLabel state={found?.deployment_keys ? "info" : "warn"}>{found?.deployment_keys ? "Using the deployment's key" : "Not set"}</StateLabel>}
                    </Group>
                  }
                  aria-label={`${key.name} API key`}
                  placeholder={key.set ? "Paste a new key to replace it" : "Paste your key"}
                  autoComplete="off"
                  value={value}
                  onChange={(e) => setTyped((now) => ({ ...now, [key.provider]: e.currentTarget.value }))}
                  style={{ flex: "1 1 280px" }}
                />
                <Button type="submit" loading={busy === key.provider} disabled={!value.trim() || busy !== null}>Save</Button>
                {key.set && (
                  <Button variant="default" disabled={busy !== null} onClick={() => void act(key.provider, () => keysApi.remove(key.provider), "Remove")}>Remove</Button>
                )}
              </Group>
            </form>
          );
        })}
      </Stack>
    </Paper>
  );
}
