import { useEffect } from "react";
import { Anchor, Code, Group, Paper, Stack, Text, Title } from "@mantine/core";
import { api } from "../../api";
import { ErrorAlert } from "../../components/ui";
import { useData } from "../../data";
import { providerName } from "../config/catalog";
import { ModelHelp } from "../config/ModelHelp";

export function ModelProviders({ project }: { project?: string | null }) {
  const { data, error } = useData(api.configCatalog());
  const providers = Object.entries(data?.provider_setup ?? {}).filter(([, setup]) => setup.setting);
  useEffect(() => {
    if (window.location.hash === "#model-providers") document.getElementById("model-providers")?.scrollIntoView();
  }, [project, providers.length]);
  return (
    <Paper component="section" withBorder p="md" mt="md" id="model-providers" style={{ scrollMarginTop: "6rem" }}>
      <Stack gap="sm">
        <Group gap={4}>
          <Title order={2} size="h4">Model providers</Title>
          <ModelHelp about="Model providers">
            These keys apply to the whole deployment. Personal keys in Settings don't change which providers you can use here.
            Muxxy checks for a key without sending it to the provider.
          </ModelHelp>
        </Group>
        <Text size="sm">Add a version of the provider's key in Secret Manager. Muxxy reads the new key on the next deploy. Then reload AI models.</Text>
        <ErrorAlert error={error} />
        {data && !providers.length && <Text size="sm">Muxxy couldn't list the provider settings. Reload the page to try again.</Text>}
        {providers.map(([provider, { setting, configured }]) => (
          <Group key={provider} justify="space-between" gap="xs">
            <Text size="sm" fw={500}>{providerName(provider)}</Text>
            <Group gap="sm">
              <Text size="sm">{configured ? "Key set" : "Not configured"}</Text>
              {project && setting ? (
                <Anchor size="sm" target="_blank" rel="noopener noreferrer" style={{ overflowWrap: "anywhere" }}
                  href={`https://console.cloud.google.com/security/secret-manager/secret/${encodeURIComponent(setting)}/versions?project=${encodeURIComponent(project)}`}>
                  {setting}
                </Anchor>
              ) : <Code style={{ overflowWrap: "anywhere" }}>{setting}</Code>}
            </Group>
          </Group>
        ))}
      </Stack>
    </Paper>
  );
}
