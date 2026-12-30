import { Alert, Group, List, Loader, Paper, Stack, Text } from "@mantine/core";
import { useSearchParams } from "react-router-dom";
import { api } from "../../api";
import { useAction, type Run } from "../../action";
import { ActionButton } from "../../components/ActionButton";
import { ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { useData } from "../../data";
import { useSaveSettings } from "../settings/saveSettings";
import { AppsMayMerge } from "./AppsMayMerge";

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
  const title = found ? `Connect ${found.app} to Muxxy?` : "Connect an app";
  usePageTitle(title);
  // The person's own setting for every app they connect: the list says all this one could do, and the switch under it
  // changes it here, as Settings does. With the settings unread, the page shows no switch and still connects.
  const settings = useData(api.settings()).data;
  const mayMerge = settings?.apps_may_merge ?? false;
  const save = useSaveSettings();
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
      <Alert color="gray" variant="light" maw={720} title="Start again from the app" data-testid="connect-start-again">
        <Text size="sm">
          {request ? "This request to connect an app has expired or was changed." : "This address holds no request to connect an app."} Go back to the app and connect it again.
        </Text>
      </Alert>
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
            <Alert color="yellow" variant="light" data-testid="connect-this-computer">
              <Text size="sm">This app runs on this computer. Go on only if you started connecting it just now.</Text>
            </Alert>
          )}
          <div>
            <Text size="sm">If you allow it, {found.app} can:</Text>
            <List size="sm" withPadding>
              <List.Item>See your repos, your goals, their plans and their tasks</List.Item>
              <List.Item>Create goals, which spend up to your saved budget</List.Item>
              <List.Item>Change a goal's plan, and ask Muxxy to plan it again, which costs money</List.Item>
              <List.Item>Approve a plan, which starts work that spends the goal's budget</List.Item>
              {mayMerge && <List.Item>Merge pull requests, and create and approve goals that merge themselves</List.Item>}
            </List>
          </div>
          {settings && <AppsMayMerge mayMerge={mayMerge} save={save} />}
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
