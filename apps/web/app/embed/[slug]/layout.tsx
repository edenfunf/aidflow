// Server part of the embeddable map (/embed/<slug>): the same check as
// app/p/[slug]/layout.tsx, so an unknown platform answers 404, not 200.

import { notFound } from "next/navigation";
import { routeSlug, seg } from "@/lib/safeUrl";
import { lookup } from "@/lib/serverLookup";

export const dynamic = "force-dynamic";

export default async function EmbedLayout({ children, params }: { children: React.ReactNode; params: Promise<{ slug: string }> }) {
  const slug = routeSlug((await params).slug);
  if (!slug) notFound();
  if ((await lookup(`/v1/public/platforms/${seg(slug)}`)) === "missing") notFound();
  return children;
}
