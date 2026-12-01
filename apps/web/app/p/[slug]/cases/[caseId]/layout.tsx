// Server part of a public case page: a case id that is not a UUID, or a case
// the API says is not public on this platform, answers 404 (see ../../layout.tsx).

import { notFound } from "next/navigation";
import { routeId, routeSlug, seg } from "@/lib/safeUrl";
import { lookup } from "@/lib/serverLookup";

export const dynamic = "force-dynamic";

export default async function PublicCaseLayout({ children, params }: { children: React.ReactNode; params: Promise<{ slug: string; caseId: string }> }) {
  const p = await params;
  const slug = routeSlug(p.slug);
  const caseId = routeId(p.caseId);
  if (!slug || !caseId) notFound();
  if ((await lookup(`/v1/public/platforms/${seg(slug)}/cases/${seg(caseId)}`)) === "missing") notFound();
  return children;
}
