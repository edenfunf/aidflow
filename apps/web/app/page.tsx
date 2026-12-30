import { redirect } from "next/navigation";
import { serverApiBase } from "@/lib/serverLookup";
import { portalHref, routeSlug } from "@/lib/safeUrl";
import EventPicker from "@/components/portal/EventPicker";

export const dynamic = "force-dynamic";

export default async function HomePage() {
  const base = serverApiBase();
  if (base) {
    const result = await fetch(base + "/v1/public/platforms", {
      cache: "no-store", redirect: "error", signal: AbortSignal.timeout(2000),
    }).then(response => response.ok ? response.json() : null).catch(() => null);
    const slug = result?.total === 1 && routeSlug(result.items?.[0]?.slug);
    if (slug) redirect(portalHref(slug));
    if (Array.isArray(result?.items)) return <EventPicker initial={result.items} />;
  }
  // Installations without an internal API address use the browser's configured API.
  return <EventPicker />;
}
