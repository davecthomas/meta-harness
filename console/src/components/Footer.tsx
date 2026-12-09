// Created by the meta-harness in run t-fc9eba5bd270:run-1 on harness:pi-careful/claude:claude-opus-5-5.

import { useEffect, useState } from "react";
import { Anchor, Flex, Image, Text, Tooltip } from "@mantine/core";
import { api } from "../api";
import { TAGLINE } from "../brand/Splash";
import lockup from "../brand/muxxy-lockup.svg";
import { LOGO_HEIGHT } from "../brand/sizes";
import { notMoved } from "../client";

// The lockup's height in the footer: the header's, so the brand is one size wherever it is shown. At 32 and
// then 38 its name was still too small to read in either theme. The footer once showed a 20-pixel symbol.
export const FOOTER_LOGO_HEIGHT = LOGO_HEIGHT;
export const REPOSITORY = "https://github.com/davecthomas/meta-harness";

// The foot of every page, after its content: it scrolls with the page. One dimmed line on a wide screen; on a
// phone its parts stack. version: whether to read and show what runs. running: what runs, when the caller
// already has it. The sign-in screen passes it from /auth/config, since /v1/version needs a session.
type Running = { version: string; commit: string | null };
export function Footer({ version = true, running }: { version?: boolean; running?: Running | null }) {
  return (
    <Flex
      component="footer"
      data-testid="footer"
      direction={{ base: "column", sm: "row" }}
      align="center"
      justify="center"
      gap={{ base: 4, sm: "md" }}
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

// The version and the deployed commit. The commit links to it on GitHub.
function VersionTag() {
  const [running, setRunning] = useState<Running | null>(null);
  useEffect(() => {
    notMoved(api.version()).then(setRunning, () => setRunning(null));
  }, []);
  return running ? <VersionText running={running} /> : null;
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
