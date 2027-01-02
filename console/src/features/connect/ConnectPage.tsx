import { Group, List, Loader, Paper, Stack, Text } from "@mantine/core";
import { useSearchParams } from "react-router-dom";
import { api } from "../../api";
import { useAction, type Run } from "../../action";
import { ActionButton } from "../../components/ActionButton";
import { ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { useData } from "../../data";
import { AUTONOMY, autonomyOf, mergesItself } from "../goals/autonomy";
import { Notice } from "../../components/Notice";

// What the edge answers a request it cannot read: one that expired, was changed, or was never its own.
const NOT_READABLE = 422;

// Where an AI app sends a person to let it act for them in Muxxy (docs/specs/connect-apps.md). The address holds
// a request the edge sealed. The page shows what the edge read from it and sends it back with the person's
// choice: it reads nothing of the request itself, so nothing in the address can change what is shown or where
// the browser goes next. A person who is not signed in signs in first, and comes to this same address.
export function ConnectPage() {
  const [search] = useSearchParams();
  const request = search.get("request") ?? "";
  const { data: found, error, more, status } = useData(request ? api.connectDetails(request) : null);
  const title = found ? `Connect ${found.app} to Muxxy via MCP?` : "Connect an app";
  usePageTitle(title);
  // The mode the person saved for new goals is the most any app they connect may use (edge/connect_tools.py), so the
  // list names it. With the settings unread, it says so without the name and still connects.
  const settings = useData(api.settings()).data;
  const mode = settings ? autonomyOf(settings.planner) : null;
  // One action for both buttons: while one is carried out, the other waits, and the pair says it is busy.
  const action = useAction();
  // Sends the choice, then the browser to where the edge says: back to the app.
  const choose = (chosen: typeof api.connectAllow) => async (run: Run) => {
    const { redirect } = await run(chosen(request));
    window.location.assign(redirect);
  };

  let shown;
  if (!request || (!found && status === NOT_READABLE)) {
    shown = (
      <Notice tone="quiet" maw={720} title="Start again from the app" data-testid="connect-start-again" action={{ none: "elsewhere" }}>
        <Text size="sm">
          {request ? "This request to connect an app has expired or was changed." : "This address holds no request to connect an app."} Go back to the app and connect it again.
        </Text>
      </Notice>
    );
  } else if (!found) {
    shown = error ? <ErrorAlert error={error} more={more} /> : <Loader size="sm" />;
  } else {
    shown = (
      <Paper p="md" withBorder maw={720} data-testid="connect-app">
        <Stack gap="sm">
          <Text size="sm">You are signed in as <b>{found.who}</b>.</Text>
          <Text size="sm">Your browser goes back to <b>{found.host}</b> once you choose.</Text>
          <Text size="sm" c="dimmed">The app gave the name {found.app} itself. Muxxy cannot check it.</Text>
          {found.this_computer && (
            <Notice tone="warning" data-testid="connect-this-computer" action={{ none: "beside" }}>
              <Text size="sm">This app runs on this computer. Go on only if you started connecting it just now.</Text>
            </Notice>
          )}
          <div>
            <Text size="sm">If you allow it, {found.app} can:</Text>
            <List size="sm" withPadding>
              <List.Item>See your repos, your goals, their plans and their tasks</List.Item>
              <List.Item>Create goals, which spend up to your saved budget</List.Item>
              <List.Item>Change a goal's plan, and ask Muxxy to plan it again, which costs money</List.Item>
              <List.Item>Approve a plan, which starts work that spends the goal's budget</List.Item>
              <List.Item>
                Create and approve goals in your saved mode
                {mode && <>, <b>{AUTONOMY[mode].label}</b></>}
                {mode && mergesItself(mode) && ", where Muxxy merges pull requests without asking you"}
              </List.Item>
              {mode && mergesItself(mode) && <List.Item>Merge a pull request that waits for you</List.Item>}
            </List>
          </div>
          <Group gap="sm" align="flex-start" aria-busy={action.busy || undefined}>
            <ActionButton action={action} doing="Allowing…" run={choose(api.connectAllow)}>Allow</ActionButton>
            <ActionButton action={action} variant="default" doing="Canceling…" run={choose(api.connectCancel)}>Cancel</ActionButton>
          </Group>
        </Stack>
      </Paper>
    );
  }
  return (
    <>
      <PageHeader title={title} />
      {shown}
    </>
  );
}
