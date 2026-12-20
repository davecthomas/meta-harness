import { Fragment, type ReactNode } from "react";
import { api } from "../api";
import { useData } from "../data";
import { setLocale } from "../display";

// Hands display.ts the locale the services write in (GET /v1/display), so every page writes numbers, money and dates
// as the services' messages do. Until the read lands, en-US. A saved Advanced setting reads it again, and the parts
// under it are drawn anew in the new locale: display.ts holds no React state a part could watch, so the parts are
// keyed by the locale. That happens once in a deployment's life, when a sysadmin picks another locale.
export function DisplayLocale({ signedIn, children }: { signedIn: boolean; children: ReactNode }) {
  const served = useData(signedIn ? api.display() : null);
  const locale = setLocale(served.data?.locale);
  return <Fragment key={locale}>{children}</Fragment>;
}
