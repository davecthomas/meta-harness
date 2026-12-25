// Created by the meta-harness in run t-fc9eba5bd270:run-1 on harness:pi-careful/claude:claude-opus-5-5.

import { Anchor, Flex, Image, Text, Tooltip } from "@mantine/core";
import { api } from "../api";
import { TAGLINE } from "../brand/Splash";
import lockup from "../brand/muxxy-lockup.svg";
import { LOGO_HEIGHT } from "../brand/sizes";
import { useData } from "../data";

// The lockup's height in the footer: the header's, so the brand is one size wherever it is shown. At 32 and
// then 38 its name was still too small to read in either theme. The footer once showed a 20-pixel symbol.
export const FOOTER_LOGO_HEIGHT = LOGO_HEIGHT;
export const REPOSITORY = "https://github.com/davecthomas/meta-harness";
const GATEWAY_REPOSITORY = "https://github.com/davecthomas/ai-api-unified-http";
const LIBRARY_REPOSITORY = "https://github.com/davecthomas/ai-api-unified";

// The foot of every page, after its content: it scrolls with the page. One dimmed line on a wide screen; on a
// phone its parts stack. version: whether to read and show what runs. running: what runs, when the caller
// already has it. The sign-in screen passes it from /auth/config, since /v1/version needs a session. The gateway's
// version needs one too, so that screen shows Muxxy's alone.
type Running = { version: string; commit: string | null };
export function Footer({ version = true, running }: { version?: boolean; running?: Running | null }) {
  return (
    <Flex
      component="footer"
      data-testid="footer"
      direction={{ base: "column", sm: "row" }}
      align="center"
      justify="center"
      wrap={{ base: "nowrap", sm: "wrap" }}
      columnGap="md"
      rowGap={4}
      mt="xl"
      pt="md"
      pb="xs"
      style={{ borderTop: "1px solid var(--mantine-color-default-border)" }}
    >
      <Image src={lockup} alt="Muxxy" h={FOOTER_LOGO_HEIGHT} w="auto" fit="contain" data-testid="footer-logo" />
      <Text size="xs" c="dimmed" ta="center">{TAGLINE}</Text>
      {running ? <VersionText running={running} /> : version && <VersionTag />}
      <Anchor href={REPOSITORY} target="_blank" rel="noreferrer" size="xs" c="dimmed">GitHub</Anchor>
      {/* Plain links, not routes: the edge serves these two pages itself, to anyone. */}
      <Anchor href="/privacy" target="_blank" rel="noreferrer" size="xs" c="dimmed">Privacy</Anchor>
      <Anchor href="/terms" target="_blank" rel="noreferrer" size="xs" c="dimmed">Terms</Anchor>
    </Flex>
  );
}

// Muxxy's version and deployed commit, then the gateway's version and its library's. Each part shows once it is read,
// and a gateway that cannot be read leaves its part out.
function VersionTag() {
  const { data: running } = useData(api.version());
  const { data: gateway } = useData(api.gatewayVersion());
  return (
    <>
      {running && <VersionText running={running} />}
      {gateway && (gateway.gateway || gateway.library) && (
        <Text size="xs" c="dimmed" ta="center" data-testid="gateway-version">
          {gateway.gateway && <>Gateway <Release repository={GATEWAY_REPOSITORY} version={gateway.gateway} /></>}
          {gateway.gateway && gateway.library && " · "}
          {gateway.library && <>ai-api-unified <Release repository={LIBRARY_REPOSITORY} version={gateway.library} /></>}
        </Text>
      )}
    </>
  );
}

// A version that links to its release on GitHub.
function Release({ repository, version }: { repository: string; version: string }) {
  return (
    <Anchor href={`${repository}/releases/tag/v${version}`} target="_blank" rel="noreferrer" c="dimmed" size="xs">
      v{version}
    </Anchor>
  );
}

function VersionText({ running }: { running: Running }) {
  return (
    <Text size="xs" c="dimmed" data-testid="version">
      v{running.version}
      {running.commit && (
        <>
          {" · "}
          <Tooltip label={running.commit}>
            <Anchor href={`${REPOSITORY}/commit/${running.commit}`} target="_blank" rel="noreferrer" c="dimmed" size="xs" ff="monospace">
              {running.commit.slice(0, 7)}
            </Anchor>
          </Tooltip>
        </>
      )}
    </Text>
  );
}
