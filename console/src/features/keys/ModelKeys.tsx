import { useEffect, useState } from "react";
import { StateLabel } from "../../components/StateLabel";
import { Button, Group, Paper, PasswordInput, Stack, Text, TextInput, Title } from "@mantine/core";
import { call } from "../../client";
import { ErrorAlert } from "../../components/ui";
import { ActionButton } from "../../components/ActionButton";

// One provider's key, as the planner reports it: whether it is set, and its last four characters. Never the key.
export interface ModelKey {
  provider: string;
  name: string;
  set: boolean;
  // Whether a model Muxxy uses for this user's work needs a key from this provider.
  needed?: boolean;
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

// The signed-in user's own model provider keys, on their Settings page: one for each provider, set or removed
// here. Their keys pay for every model call made for their work. A saved key is never shown again: the field
// empties and the row says which key is set by its last four characters.
// embedded: in new user setup, which has its own title and words. onChanged: a key was saved or removed.
export function ModelKeysSection({ embedded = false, onChanged }: { embedded?: boolean; onChanged?: () => void }) {
  const [found, setFound] = useState<ModelKeys | null>(null);
  const [error, setError] = useState<Error | null>(null);
  // What to press to try again, when a save or remove failed.
  const [again, setAgain] = useState<string | null>(null);
  const [typed, setTyped] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);
  // The providers whose key is being typed: a stored key, or the deployment's, shows as it stands until asked.
  const [editing, setEditing] = useState<Record<string, boolean>>({});
  useEffect(() => {
    keysApi.mine().then(setFound, (err) => setError(err instanceof Error ? err : new Error(String(err))));
  }, []);
  if (found && !found.enabled) return null;

  const act = async (provider: string, action: () => Promise<ModelKeys>, press: string) => {
    setBusy(provider);
    setError(null);
    setAgain(press);
    try {
      setFound(await action());
      onChanged?.();
      setTyped((now) => ({ ...now, [provider]: "" }));
      // Saved or removed: the row goes back to showing how the key stands.
      setEditing((now) => ({ ...now, [provider]: false }));
    } catch (err) {
      setError(err instanceof Error ? err : new Error(String(err)));
    } finally {
      setBusy(null);
    }
  };

  const ownKey = (found?.keys ?? []).some((key) => key.set);
  return (
    <Paper p={embedded ? 0 : "md"} withBorder={!embedded} maw={720} mb={embedded ? 0 : "lg"} id={embedded ? undefined : "model-keys"} data-testid="model-keys">
      {!embedded && (
        <>
          <Title order={2} size="h4" mb="sm">Model keys</Title>
          <Text size="sm" c="dimmed" mb="md">
            {found?.deployment_keys && !ownKey
              ? "Your work uses the deployment's keys. You can add a key of your own, and it will pay for your work instead."
              : "Your keys pay for your goals' planning, coding and reviews."}
          </Text>
        </>
      )}
      <ErrorAlert error={error} remedy={again ? <Text size="xs">Press {again} to try again.</Text> : undefined} />
      <Stack gap="sm">
        {(found?.keys ?? []).map((key) => {
          const value = typed[key.provider] ?? "";
          const entering = editing[key.provider] || (!key.set && !found?.deployment_keys);
          const stop = () => setEditing((now) => ({ ...now, [key.provider]: false }));
          if (!entering) {
            // A stored key shows as stars and its last four characters, so its owner knows it at a glance. No
            // eye: the key itself never comes back to the browser, so there is nothing an eye could show.
            return (
              <Group key={key.provider} gap="sm" align="flex-end" wrap="wrap" data-testid={`model-key-${key.provider}`}>
                <TextInput
                  label={key.name}
                  aria-label={`${key.name} API key`}
                  readOnly
                  value={key.set ? `*********${key.hint}` : "The deployment's key"}
                  styles={{ input: { fontFamily: key.set ? "var(--mantine-font-family-monospace)" : undefined, cursor: "default" } }}
                  style={{ flex: "1 1 280px" }}
                />
                <Button variant="default" disabled={busy !== null} onClick={() => setEditing((now) => ({ ...now, [key.provider]: true }))}>
                  {key.set ? "Replace" : "Use my own key"}
                </Button>
                {key.set && (
                  <ActionButton variant="default" disabled={busy !== null} doing="Removing…" run={() => act(key.provider, () => keysApi.remove(key.provider), "Remove")}>Remove</ActionButton>
                )}
              </Group>
            );
          }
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
                {/* The eye shows what is being typed, so a pasted key can be checked before it is saved. */}
                <PasswordInput
                  id={`model-key-${key.provider}-input`}
                  label={
                    <Group gap={6} component="span">
                      {key.name}
                      {!key.set && !found?.deployment_keys && (key.needed === false ? <Text span size="xs" c="dimmed">Optional</Text> : <StateLabel state="warn">Not set</StateLabel>)}
                    </Group>
                  }
                  aria-label={`${key.name} API key`}
                  placeholder={key.set ? "Paste the new key" : "Paste your key"}
                  autoComplete="off"
                  value={value}
                  onChange={(e) => setTyped((now) => ({ ...now, [key.provider]: e.currentTarget.value }))}
                  style={{ flex: "1 1 280px" }}
                />
                <Button type="submit" loading={busy === key.provider} disabled={!value.trim() || busy !== null}>Save</Button>
                {editing[key.provider] && <Button variant="default" disabled={busy !== null} onClick={stop}>Cancel</Button>}
              </Group>
            </form>
          );
        })}
      </Stack>
    </Paper>
  );
}
