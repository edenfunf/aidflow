// The operator's security contact; see lib/securityTxt.ts.

import { securityTxtResponse } from "@/lib/securityTxt";

// read at run time, never at build time
export const dynamic = "force-dynamic";

export function GET(): Response {
  // bracket access: the value is looked up per request, not inlined by the build
  return securityTxtResponse(process.env["SECURITY_CONTACT"]);
}
