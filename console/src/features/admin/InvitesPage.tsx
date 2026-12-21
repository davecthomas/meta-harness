import { useState } from "react";
import { Button, Group, Paper, TextInput } from "@mantine/core";
import { Holds, useAccess, useMayChange } from "../../access";
import { useAction } from "../../action";
import { api } from "../../api";
import { Failed } from "../../components/Failed";
import { ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { useData } from "../../data";
import { InviteEmailEditor } from "./InviteEmail";

// Who can be invited and what they are told: the email domains an invite may go to, and the email an invite sends
// (the access table's invites area). A sysadmin changes both. Everyone else reads them, with nothing to change.
export function InvitesPage() {
  usePageTitle("Invites");
  return (
    <Holds level={useAccess().level("invites")}>
      <PageHeader title="Invites" />
      <InviteDomains />
      <InviteEmailEditor />
    </Holds>
  );
}

// The domains an invite may go to. The field submits by its button or by Enter.
function InviteDomains() {
  const { data: savedDomains, error } = useData(api.inviteDomains());
  const changes = useMayChange();
  // The domains as the sysadmin types them, or null to show them as they were last saved.
  const [typed, setTyped] = useState<string | null>(null);
  const saved = savedDomains ?? [];
  const domains = typed ?? saved.join(", ");
  const typedDomains = domains.split(/[\s,]+/).map((d) => d.trim().toLowerCase().replace(/^@/, "")).filter(Boolean);
  const saveDomains = useAction();
  return (
    <Paper p="md" mb="lg" withBorder maw={720}>
      <ErrorAlert error={error} />
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!changes) return;
          void saveDomains.act(async (run) => {
            await run(api.setInviteDomains(typedDomains));
            setTyped(null);
          });
        }}
      >
        <Group gap="sm" align="flex-end">
          <TextInput label="Only allow invites to these email domains" placeholder="example.com, partner.org" value={domains} readOnly={!changes} onChange={(e) => setTyped(e.currentTarget.value)} style={{ flex: 1 }} />
          {changes && (
            <Button
              type="submit"
              variant="default"
              loading={saveDomains.busy}
              aria-busy={saveDomains.busy || undefined}
              disabled={typedDomains.length === 0 || typedDomains.join(",") === saved.join(",")}
            >
              Save
            </Button>
          )}
        </Group>
        {saveDomains.failed && <Failed failure={saveDomains.failed} />}
      </form>
    </Paper>
  );
}
