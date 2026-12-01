// Same rule as ../../layout.tsx for the case id.

import { notFound } from "next/navigation";
import { routeId } from "@/lib/safeUrl";

export default async function ConsoleCaseLayout({ children, params }: { children: React.ReactNode; params: Promise<{ caseId: string }> }) {
  if (!routeId((await params).caseId)) notFound();
  return children;
}
