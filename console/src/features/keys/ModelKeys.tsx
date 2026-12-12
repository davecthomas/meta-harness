import { useState } from "react";
import { StateLabel } from "../../components/StateLabel";
import { Button, Group, Paper, PasswordInput, Stack, Text, TextInput, Title } from "@mantine/core";
import { ErrorAlert } from "../../components/ui";
import { ActionButton } from "../../components/ActionButton";
import { useAction, type Run } from "../../action";
import { useData } from "../../data";
import { api } from "../../api";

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

// The signed-in user's own model provider keys, on their Settings page: one for each provider, set or removed
// here. Their keys pay for every model call made for their work. A saved key is never shown again: the field
// empties and the row says which key is set by its last four characters. A save shows at once in every part
// showing the keys, such as new user setup's step (keys/api.ts).
// embedded: in new user setup, which has its own title and words.
export function ModelKeysSection({ embedded = false }: { embedded?: boolean }) {
  const { data: found, error } = useData(api.modelKeys());
  if (found && !found.enabled) return null;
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
      {/* A read that fails after the keys are shown keeps them, and the store reads them again. */}
      <ErrorAlert error={found ? null : error} />
      <Stack gap="sm">
        {(found?.keys ?? []).map((key) => <KeyRow key={key.provider} entry={key} deploymentKeys={!!found?.deployment_keys} />)}
      </Stack>
    </Paper>
  );
}

// One provider's key: as it stands, or a field to type a new one. A save or a remove shows beside the row's
// control while it runs, and says why when it fails.
function KeyRow({ entry: key, deploymentKeys }: { entry: ModelKey; deploymentKeys: boolean }) {
  const [typed, setTyped] = useState("");
  // Whether the key is being typed: a stored key, or the deployment's, shows as it stands until asked.
  const [editing, setEditing] = useState(false);
  const action = useAction();
  const entering = editing || (!key.set && !deploymentKeys);
  // Saved or removed: the field empties and the row goes back to showing how the key stands.
  const done = () => {
    setTyped("");
    setEditing(false);
  };
  const save = async (run: Run) => {
    await run(api.setModelKey(key.provider, typed));
    done();
  };
  const remove = async (run: Run) => {
    await run(api.removeModelKey(key.provider));
    done();
  };
  if (!entering) {
    // A stored key shows as stars and its last four characters, so its owner knows it at a glance. No
    // eye: the key itself never comes back to the browser, so there is nothing an eye could show.
    return (
      <Group gap="sm" align="flex-end" wrap="wrap" data-testid={`model-key-${key.provider}`}>
        <TextInput
          label={key.name}
          aria-label={`${key.name} API key`}
          readOnly
          value={key.set ? `*********${key.hint}` : "The deployment's key"}
          styles={{ input: { fontFamily: key.set ? "var(--mantine-font-family-monospace)" : undefined, cursor: "default" } }}
          style={{ flex: "1 1 280px" }}
        />
        <Button variant="default" disabled={action.busy} onClick={() => setEditing(true)}>
          {key.set ? "Replace" : "Use my own key"}
        </Button>
        {key.set && <ActionButton variant="default" action={action} doing="Removing…" run={remove}>Remove</ActionButton>}
      </Group>
    );
  }
  return (
    <form
      data-testid={`model-key-${key.provider}`}
      onSubmit={(e) => {
        e.preventDefault();
        if (typed.trim()) void action.act(save);
      }}
    >
      <Group gap="sm" align="flex-end" wrap="wrap">
        {/* The eye shows what is being typed, so a pasted key can be checked before it is saved. */}
        <PasswordInput
          id={`model-key-${key.provider}-input`}
          label={
            <Group gap={6} component="span">
              {key.name}
              {!key.set && !deploymentKeys && (key.needed === false ? <Text span size="xs" c="dimmed">Optional</Text> : <StateLabel state="warn">Not set</StateLabel>)}
            </Group>
          }
          aria-label={`${key.name} API key`}
          placeholder={key.set ? "Paste the new key" : "Paste your key"}
          autoComplete="off"
          value={typed}
          onChange={(e) => setTyped(e.currentTarget.value)}
          style={{ flex: "1 1 280px" }}
        />
        <ActionButton action={action} doing="Saving…" run={save} disabled={!typed.trim()}>Save</ActionButton>
        {editing && <Button variant="default" disabled={action.busy} onClick={() => setEditing(false)}>Cancel</Button>}
      </Group>
    </form>
  );
}
