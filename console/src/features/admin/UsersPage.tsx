import { useCallback, useEffect, useState } from "react";
import { InviteDialog, inviteText } from "./InviteEmail";
import { Badge, Button, Group, NativeSelect, Paper, Stack, Table, Text, TextInput } from "@mantine/core";
import { IconUserPlus } from "@tabler/icons-react";
import { api, type ConsoleUser } from "../../api";
import { DataTable, Empty, ErrorAlert, PageHeader, when } from "../../components/ui";
import { errorText } from "../../components/ReadFailed";

// The console's users, for an admin: invite one, set each one's role, and end one's access. There is always an
// admin: the last one's row says why it cannot be changed, and the server refuses it too.

const ROLES = [{ value: "user", label: "Regular user" }, { value: "admin", label: "Admin" }];
const STATUS_COLOR: Record<string, string> = { active: "teal", invited: "blue", deprovisioned: "gray" };
const STATUS_NAME: Record<string, string> = { active: "Active", invited: "Invited", deprovisioned: "Access ended" };

export function UsersPage() {
  const [users, setUsers] = useState<ConsoleUser[] | null>(null);
  const [me, setMe] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("user");
  const [busy, setBusy] = useState(false);
  // The user whose Deprovision was clicked once: a second click does it.
  const [confirming, setConfirming] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);

  const load = useCallback(() => api.users().then(setUsers, (err) => setError(err instanceof Error ? err.message : String(err))), []);
  // The domains an invite may go to, as the admin types them and as they were last saved.
  const [domains, setDomains] = useState("");
  const [savedDomains, setSavedDomains] = useState<string[]>([]);
  const typedDomains = domains.split(/[\s,]+/).map((d) => d.trim().toLowerCase().replace(/^@/, "")).filter(Boolean);
  const took = (found: string[]) => {
    setSavedDomains(found);
    setDomains(found.join(", "));
  };
  useEffect(() => {
    void load();
    api.inviteDomains().then(took, (err) => setError(err instanceof Error ? err.message : String(err)));
    api.me().then((m) => setMe(m.identity), () => setMe(""));
  }, [load]);

  async function act(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await action();
      setConfirming(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  const [inviting, setInviting] = useState<ConsoleUser | null>(null);
  const admins = (users ?? []).filter((u) => u.role === "admin" && u.status !== "deprovisioned").length;
  const invite = () =>
    act(async () => {
      await api.inviteUser(email.trim(), role);
      setEmail("");
      setRole("user");
    });
  // "Copied" only once the invite is on the clipboard: a browser may refuse, and then the text is shown to
  // copy by hand.
  const copy = async (u: ConsoleUser) => {
    const text = inviteText(u.email, u.invited_by, window.location.origin);
    try {
      if (!navigator.clipboard) throw new Error("this browser does not let pages copy to the clipboard");
      await navigator.clipboard.writeText(text);
      setCopied(u.email);
    } catch (err) {
      window.prompt(`The invite could not be copied (${errorText(err)}). Copy it from here:`, text);
    }
  };

  return (
    <>
      <PageHeader title="Users" description="An admin can change the configuration, use the kill switch and open the sysadmin pages." />
      <ErrorAlert error={error} />
      {inviting && <InviteDialog email={inviting.email} by={inviting.invited_by} onClose={() => setInviting(null)} />}
      <Paper p="md" mb="lg" withBorder maw={720}>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void invite();
          }}
        >
          <Group gap="sm" align="flex-end">
            <TextInput label="Invite a user" placeholder={`name@${savedDomains[0] ?? "example.com"}`} value={email} onChange={(e) => setEmail(e.currentTarget.value)} style={{ flex: 1 }} />
            <NativeSelect label="Role" data={ROLES} value={role} onChange={(e) => setRole(e.currentTarget.value)} />
            <Button type="submit" loading={busy} disabled={!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.trim())} leftSection={<IconUserPlus size={16} />}>Invite</Button>
          </Group>
          <Text size="sm" c="dimmed" mt="xs">Muxxy does not send the invite itself. After you invite someone, press Email invite on their row. It shows the email, copies it and opens a draft in your mail program.</Text>
        </form>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void act(async () => took(await api.setInviteDomains(typedDomains)));
          }}
        >
          <Group gap="sm" align="flex-end" mt="md">
            <TextInput label="Only allow invites to these email domains" placeholder="example.com, partner.org" value={domains} onChange={(e) => setDomains(e.currentTarget.value)} style={{ flex: 1 }} />
            <Button type="submit" variant="default" loading={busy} disabled={typedDomains.length === 0 || typedDomains.join(",") === savedDomains.join(",")}>Save</Button>
          </Group>
        </form>
      </Paper>
      {users && users.length === 0 && <Empty>No one has been invited yet. Until someone is, only the admins in the deployment's MH_CONSOLE_ADMINS setting can sign in. Invite an account above to manage access here.</Empty>}
      {users && users.length > 0 && (
        <DataTable head={["User", "Role", "Status", "Invited by", "Last sign-in", ""]}>
          {users.map((u) => {
            const gone = u.status === "deprovisioned";
            const lastAdmin = u.role === "admin" && !gone && admins === 1;
            return (
              <Table.Tr key={u.email} data-testid={`user-${u.email}`} opacity={gone ? 0.6 : 1}>
                <Table.Td>
                  <Text size="sm" fw={500}>{u.email}{u.email === me && <Text span size="xs" c="dimmed"> (you)</Text>}</Text>
                </Table.Td>
                <Table.Td>
                  {gone ? (
                    <Text size="sm" c="dimmed">{u.role === "admin" ? "Admin" : "Regular user"}</Text>
                  ) : (
                    <Stack gap={2}>
                      <NativeSelect
                        aria-label={`Role of ${u.email}`}
                        size="xs"
                        w={150}
                        data={ROLES}
                        value={u.role}
                        disabled={busy || lastAdmin}
                        onChange={(e) => void act(() => api.setUserRole(u.email, e.currentTarget.value))}
                      />
                      {lastAdmin && <Text size="sm" c="dimmed">The only admin: make someone else an admin first.</Text>}
                    </Stack>
                  )}
                </Table.Td>
                <Table.Td><Badge color={STATUS_COLOR[u.status] ?? "gray"} variant="light" tt="none">{STATUS_NAME[u.status] ?? u.status}</Badge></Table.Td>
                <Table.Td><Text size="sm" c="dimmed">{u.invited_by}, {when(u.invited_at)}</Text></Table.Td>
                <Table.Td><Text size="sm" c="dimmed">{u.last_sign_in_at ? when(u.last_sign_in_at) : "Never"}</Text></Table.Td>
                <Table.Td>
                  <Group gap="xs" justify="flex-end" wrap="nowrap">
                    {u.status === "invited" && (
                      <>
                        <Button size="compact-xs" onClick={() => setInviting(u)}>Email invite</Button>
                        <Button size="compact-xs" variant="light" onClick={() => copy(u)}>{copied === u.email ? "Copied" : "Copy invite"}</Button>
                      </>
                    )}
                    {gone ? (
                      <Button size="compact-xs" variant="light" loading={busy} onClick={() => void act(() => api.inviteUser(u.email, u.role))}>Invite again</Button>
                    ) : confirming === u.email ? (
                      <Button size="compact-xs" color="red" loading={busy} onClick={() => void act(() => api.deprovisionUser(u.email))}>Confirm: end their access</Button>
                    ) : (
                      <Button size="compact-xs" variant="light" color="red" disabled={lastAdmin} onClick={() => setConfirming(u.email)}>
                        {u.status === "invited" ? "Remove" : "End access"}
                      </Button>
                    )}
                  </Group>
                </Table.Td>
              </Table.Tr>
            );
          })}
        </DataTable>
      )}
    </>
  );
}
