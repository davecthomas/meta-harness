import { Paper, Stack, Text, Title } from "@mantine/core";
import { api } from "../../api";
import { ReadFailed } from "../../components/ReadFailed";
import { TRUST_LEVELS, TrustLevel } from "../../components/TrustLevel";
import { Facts } from "../../components/ui";
import { useData } from "../../data";

// A Muxxy dev's own trust level and what it means for their changes, on their Settings alone. The service answers the
// level and nothing it is worked out from. The Trusted celebration links here (#trust).
export function MyTrust() {
  const dev = useData(api.me()).data?.role === "muxxy_dev";
  const { data, error, more } = useData(dev ? api.myTrust() : null);
  const level = data?.level;
  if (!dev || (!level && !error)) return null;
  return (
    <Paper id="trust" p="md" withBorder maw={720} mb="lg" data-testid="my-trust">
      <Title order={2} size="h4" mb="sm">Your work on Muxxy</Title>
      {error && <ReadFailed what="your trust level" error={error} more={more} />}
      {level && (
        <Facts
          items={[
            ["Trust level", (
              <Stack gap={4}>
                <TrustLevel level={level} />
                <Text size="sm">{TRUST_LEVELS[level].says}</Text>
              </Stack>
            )],
          ]}
        />
      )}
    </Paper>
  );
}
