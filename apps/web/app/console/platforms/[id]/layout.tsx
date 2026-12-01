// Server part of the console pages of one platform. Whether the platform
// exists is only known to a signed-in browser (the token never reaches this
// server), but an id that is not a UUID cannot name one: that answers 404.

import { notFound } from "next/navigation";
import { routeId } from "@/lib/safeUrl";

export default async function ConsolePlatformLayout({ children, params }: { children: React.ReactNode; params: Promise<{ id: string }> }) {
  if (!routeId((await params).id)) notFound();
  return children;
}
