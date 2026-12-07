import { useEffect, useState } from "react";
import { Anchor, Button, Group, Paper, SimpleGrid, Stack, Tabs, Text, Textarea } from "@mantine/core";
import { useSearchParams } from "react-router-dom";
import { call } from "../../client";
import { ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { errorText } from "../../components/ReadFailed";
import { ActionButton } from "../../components/ActionButton";

// The privacy policy and the terms of service: the two pages anyone can read without signing in, at /privacy
// and /terms. Google's sign-in screen links to them. The sysadmin writes each one here, in Markdown, with the
// page as a visitor will see it beside the text. The planner draws the page, for the preview and for visitors
// alike, so the two cannot differ.

export interface PublicPage {
  name: string;
  title: string;
  path: string;
  body: string;
  shipped: boolean;
  saved_by: string | null;
  saved_at: string | null;
}

export const pagesApi = {
  read: () => call<{ pages: PublicPage[]; max_chars: number }>("/v1/admin/pages"),
  save: (name: string, body: string) => call<PublicPage>(`/v1/admin/pages/${name}`, { method: "PUT", body: JSON.stringify({ body }) }),
  reset: (name: string) => call<PublicPage>(`/v1/admin/pages/${name}`, { method: "DELETE" }),
  preview: (name: string, body: string) => call<{ html: string }>(`/v1/admin/pages/${name}/preview`, { method: "POST", body: JSON.stringify({ body }) }),
};

// How long the sysadmin stops typing before the preview is drawn again.
export const PREVIEW_WAIT_MS = 400;

export function PublicPagesPage() {
  usePageTitle("Privacy and terms");
  const [pages, setPages] = useState<PublicPage[] | null>(null);
  const [limit, setLimit] = useState(20000);
  const [error, setError] = useState<string | null>(null);
  const [params, setParams] = useSearchParams();
  useEffect(() => {
    pagesApi.read().then(
      (found) => {
        setPages(found.pages);
        setLimit(found.max_chars);
      },
      (err) => setError(`The pages could not be read: ${errorText(err)}. Reload the page to try again.`),
    );
  }, []);
  const shown = pages?.find((p) => p.name === params.get("page")) ?? pages?.[0];
  const took = (page: PublicPage) => setPages((all) => (all ?? []).map((p) => (p.name === page.name ? page : p)));
  return (
    <>
      <PageHeader title="Privacy and terms" />
      <ErrorAlert error={error} />
      {pages && shown && (
        <>
          <Tabs value={shown.name} onChange={(name) => setParams(name ? { page: name } : {})} mb="md">
            <Tabs.List>
              {pages.map((p) => <Tabs.Tab key={p.name} value={p.name}>{p.title}</Tabs.Tab>)}
            </Tabs.List>
          </Tabs>
          <PageEditor key={shown.name} page={shown} limit={limit} onSaved={took} />
        </>
      )}
    </>
  );
}

function PageEditor({ page, limit, onSaved }: { page: PublicPage; limit: number; onSaved: (page: PublicPage) => void }) {
  const [body, setBody] = useState(page.body);
  const [html, setHtml] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  // The preview follows the text, a moment after the typing stops. An answer to older text is dropped.
  useEffect(() => {
    if (!body.trim()) {
      setHtml("");
      return;
    }
    let current = true;
    const waiting = setTimeout(() => {
      pagesApi.preview(page.name, body).then(
        (drawn) => current && setHtml(drawn.html),
        (err) => current && setError(`The preview could not be drawn: ${errorText(err)}. Keep typing, or reload the page.`),
      );
    }, PREVIEW_WAIT_MS);
    return () => {
      current = false;
      clearTimeout(waiting);
    };
  }, [page.name, body]);
  const changed = body !== page.body;
  const act = async (action: () => Promise<PublicPage>, said: string, again: string) => {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const saved = await action();
      onSaved(saved);
      setBody(saved.body);
      setDone(said);
    } catch (err) {
      setError(`${errorText(err)}. Fix it and press ${again} again.`);
    } finally {
      setBusy(false);
    }
  };
  const address = `${window.location.origin}${page.path}`;
  return (
    <Paper p="md" withBorder data-testid="public-page-editor">
      <ErrorAlert error={error} />
      <SimpleGrid cols={{ base: 1, md: 2 }} spacing="lg">
        <Stack gap="sm">
          <Textarea
            label={`Text of the ${page.title.toLowerCase()}`}
            description="Plain text. Markdown works: # and ## for headings, **bold**, - for a list, [words](https://address) for a link."
            value={body}
            onChange={(e) => setBody(e.currentTarget.value)}
            maxLength={limit}
            autosize
            minRows={18}
            maxRows={30}
            styles={{ input: { fontFamily: "var(--mantine-font-family-monospace)", fontSize: 13 } }}
          />
          <Group gap="xs">
            <Button loading={busy} disabled={!changed || !body.trim()} onClick={() => void act(() => pagesApi.save(page.name, body), "Saved. Visitors see this text now.", "Save")}>Save</Button>
            {changed && <Button variant="default" disabled={busy} onClick={() => setBody(page.body)}>Undo my changes</Button>}
            {!page.shipped && <ActionButton variant="default" disabled={busy} doing="Restoring…" run={() => act(() => pagesApi.reset(page.name), "The page is back to the text Muxxy came with.", "Use Muxxy's own text")}>Use Muxxy&apos;s own text</ActionButton>}
          </Group>
          {done && <Text size="sm" data-testid="public-page-saved">{done}</Text>}
          <Text size="xs" c="dimmed" className="mh-wrap-phone" data-testid="public-page-source">
            {page.shipped ? "This is the text Muxxy came with." : `Last saved by ${page.saved_by}${page.saved_at ? ` on ${new Date(page.saved_at).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" })}` : ""}.`}
          </Text>
        </Stack>
        <Stack gap={4}>
          <Text size="sm" fw={600}>Preview</Text>
          <Text size="xs" c="dimmed">
            Anyone can read this page at <Anchor href={page.path} target="_blank" rel="noreferrer" size="xs" data-testid="public-page-address">{address}</Anchor>
          </Text>
          <iframe title={`The ${page.title.toLowerCase()} page`} srcDoc={html} sandbox="" style={{ width: "100%", height: "70vh", border: "1px solid var(--mantine-color-default-border)", borderRadius: 8, background: "#ffffff" }} />
        </Stack>
      </SimpleGrid>
    </Paper>
  );
}
