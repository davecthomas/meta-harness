import { useEffect, type ReactNode } from "react";
import { Anchor, Code, List, Stack, Text, Title } from "@mantine/core";
import { Link, Navigate, useLocation, useParams } from "react-router-dom";
import { Splash } from "../../brand/Splash";
import { PageHeader, usePageTitle } from "../../components/ui";
import { MOVED, TOPICS, type Block, type Topic } from "./topics";
import { OPENING, SECTIONS, sectionOf, type Section } from "./sections";
import { useAccess } from "../../access";

// /help holds the opening topics and a Contents list. Each section has a page at /help/<section>. A link to a topic
// (/help#spend-limits) forwards to its section's page. A topic about an area of the access table shows to those who read it.

// A link, [words](address), or code between backticks (\x60), in a topic string. Written as \x60, since the
// check of the console strings (tests/outbound/test_fixed_strings.py) reads a lone backtick as one that opens a string.
const MARKS = /\[([^\]]+)\]\(([^)\s]+)\)|\x60([^\x60]+)\x60/g;

// Where a link in a topic leads, as the router takes it: #slug is another topic, and the rest is a page.
export const addressOf = (target: string): string => {
  if (!target.startsWith("#")) return target;
  const slug = target.slice(1);
  const section = sectionOf(slug);
  return section ? `/help/${section.slug}${target}` : `/help${target}`;
};

// Every link in a string, by its address as written. For the tests, so they read links as the page does.
export const linksIn = (text: string): string[] => [...text.matchAll(MARKS)].flatMap((m) => (m[2] ? [m[2]] : []));

// Whether the reader can open where a link leads: a topic they see, or a Configuration kind they read. Every other
// page opens for everyone, or says who can open it.
export function opens(target: string, reads: (area: string) => boolean): boolean {
  if (target.startsWith("#")) {
    const topic = BY_SLUG.get(target.slice(1));
    return !topic?.area || reads(topic.area);
  }
  const kind = /^\/config\?kind=([a-z_]+)/.exec(target)?.[1];
  return !kind || reads(kind);
}

// A topic's string with its links and code drawn. A link the reader cannot open is drawn as its words alone.
function Marked({ text }: { text: string }) {
  const { reads } = useAccess();
  const parts: ReactNode[] = [];
  let at = 0;
  for (const found of text.matchAll(MARKS)) {
    parts.push(text.slice(at, found.index));
    parts.push(
      !found[2]
        ? <Code key={found.index} fz="0.9em">{found[3]}</Code>
        : opens(found[2], reads)
          ? <Anchor key={found.index} component={Link} to={addressOf(found[2])} inherit>{found[1]}</Anchor>
          : found[1],
    );
    at = found.index + found[0].length;
  }
  return <>{parts}{text.slice(at)}</>;
}

// A block heading sits one level under its topic's heading, or under the page's when the topic has none.
function Shown({ block, under }: { block: Block; under: 1 | 2 }) {
  if (block.kind === "heading") return <Title order={under === 1 ? 2 : 3} size="h5" mt="sm">{block.text}</Title>;
  if (block.kind === "steps" || block.kind === "list") {
    return (
      <List type={block.kind === "steps" ? "ordered" : "unordered"} spacing="xs" size="md" pr="md">
        {block.items.map((item) => <List.Item key={item}><Marked text={item} /></List.Item>)}
      </List>
    );
  }
  if (block.kind === "terms") {
    return (
      <Stack gap="sm">
        {block.items.map(([term, says]) => (
          <div key={term}>
            <Text fw={700}><Marked text={term} /></Text>
            <Text><Marked text={says} /></Text>
          </div>
        ))}
      </Stack>
    );
  }
  return <Text><Marked text={block.text} /></Text>;
}

const BY_SLUG = new Map(TOPICS.map((t) => [t.slug, t]));

// The topics of a section the reader may see, in the section's order.
export function readable(section: Section, reads: (area: string) => boolean): Topic[] {
  return section.topics.flatMap((slug) => {
    const topic = BY_SLUG.get(slug);
    return topic && (!topic.area || reads(topic.area)) ? [topic] : [];
  });
}

function TopicBody({ topic, heading }: { topic: Topic; heading: boolean }) {
  return (
    <Stack gap="sm" component="section" id={topic.slug}>
      {heading && <Title order={2} size="h3">{topic.title}</Title>}
      {topic.blocks.map((block, n) => <Shown key={n} block={block} under={heading ? 2 : 1} />)}
    </Stack>
  );
}

// Scrolls to the topic named in the address, again on each press of a link to it (the key changes).
function useScrollToHash(): string {
  const { hash, key } = useLocation();
  const asked = hash.slice(1);
  useEffect(() => {
    if (asked) document.getElementById(asked)?.scrollIntoView?.();
  }, [asked, key]);
  return asked;
}

export function HelpPage() {
  usePageTitle("Help");
  const asked = useScrollToHash();
  const access = useAccess();
  const opening = TOPICS.filter((t) => OPENING.includes(t.slug));
  const target = MOVED[asked] ?? asked;
  const section = sectionOf(target);
  if (section) return <Navigate to={`/help/${section.slug}#${target}`} replace />;
  if (target !== asked) return <Navigate to={`/help#${target}`} replace />;
  return (
    <Stack maw={720} gap="xl">
      <PageHeader title="Help" />
      {/* Help opens on the octopus: it plays in full the first time in a session, then stays settled. */}
      <Splash where="help" />
      {opening.map((t) => <TopicBody key={t.slug} topic={t} heading />)}
      <Stack gap="sm" component="nav" aria-label="Contents" data-testid="help-sections">
        <Title order={2} size="h3">Contents</Title>
        {SECTIONS.map((s) => {
          const topics = readable(s, access.reads);
          if (!topics.length) return null;
          return (
            <div key={s.slug}>
              <Anchor component={Link} to={`/help/${s.slug}`} fw={700}>{s.name}</Anchor>
              <List size="sm" listStyleType="none" ml="md">
                {topics.map((t) => <List.Item key={t.slug}><Anchor component={Link} to={`/help/${s.slug}#${t.slug}`} size="sm">{t.title}</Anchor></List.Item>)}
              </List>
            </div>
          );
        })}
      </Stack>
    </Stack>
  );
}

function SectionPage({ section, topics }: { section: Section; topics: Topic[] }) {
  usePageTitle(`Help: ${section.name}`);
  useScrollToHash();
  return (
    <Stack maw={720} gap="xl">
      <PageHeader title={section.name} />
      {topics.length > 1 && (
        <Stack gap={6} component="nav" aria-label="Topics in this section" data-testid="help-topics">
          {topics.map((t) => <Anchor key={t.slug} component={Link} to={`/help/${section.slug}#${t.slug}`} size="sm">{t.title}</Anchor>)}
        </Stack>
      )}
      {topics.map((t) => <TopicBody key={t.slug} topic={t} heading={topics.length > 1 && t.title !== section.name} />)}
    </Stack>
  );
}

// /help/<slug>: a section's page. The slug of a topic that had a page of its own (or a name it had before) forwards to
// the topic in its section. A section the reader has no topic in, and any other address, open /help.
export function HelpSection() {
  const { slug = "" } = useParams();
  const access = useAccess();
  const section = SECTIONS.find((s) => s.slug === slug);
  if (section) {
    const topics = readable(section, access.reads);
    return topics.length ? <SectionPage section={section} topics={topics} /> : <Navigate to="/help" replace />;
  }
  const now = MOVED[slug] ?? slug;
  const home = sectionOf(now);
  if (home) return <Navigate to={`/help/${home.slug}#${now}`} replace />;
  return <Navigate to={OPENING.includes(now) ? `/help#${now}` : "/help"} replace />;
}
