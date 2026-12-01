// Server part of every public platform page (/p/<slug>/…). The pages
// themselves start in the browser; this is the one place that can still
// answer with a real HTTP status. A slug that cannot be a platform slug, or
// one the API says does not exist (or is not published), gets the 404 page
// with status 404 instead of a 200 shell (soft 404).

import { notFound } from "next/navigation";
import { routeSlug, seg } from "@/lib/safeUrl";
import { lookup } from "@/lib/serverLookup";

export const dynamic = "force-dynamic";

export default async function PlatformLayout({ children, params }: { children: React.ReactNode; params: Promise<{ slug: string }> }) {
  const slug = routeSlug((await params).slug);
  if (!slug) notFound();
  // "unknown" (no API configured, API slow or down) serves the page as before
  if ((await lookup(`/v1/public/platforms/${seg(slug)}`)) === "missing") notFound();
  return children;
}
