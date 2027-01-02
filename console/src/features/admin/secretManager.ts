const PAGE = "https://console.cloud.google.com/security/secret-manager";

// Where a Google Cloud project's secrets are, in its console: the list of them, or the versions of one.
export function secretManager(project: string, secret?: string): string {
  return `${PAGE}${secret ? `/secret/${encodeURIComponent(secret)}/versions` : ""}?project=${encodeURIComponent(project)}`;
}
