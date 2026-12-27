import type { PublicPlatform, Situation } from "./types";
import { SEVERITY_ORDER } from "./labels";

export const CASE_TABS = [
  ["all", "全部"], ["pending", "審核中"], ["active", "處理中"],
  ["community_open", "可協助"], ["community_submitted", "待確認"], ["done", "已結案"],
] as const;

const sorts = ["updated_desc", "created_desc", "severity_desc", "reports_desc"];

export function caseFilters(q: Pick<URLSearchParams, "get">, platform: PublicPlatform | null) {
  return {
    phase: CASE_TABS.find(([value]) => value === q.get("phase"))?.[0] ?? "all",
    severity: SEVERITY_ORDER.find((value) => value === q.get("severity")) ?? "",
    category: platform?.report_categories?.find((c) => c.key === q.get("category"))?.key ?? "",
    town: platform?.towns?.find((value) => value === q.get("town")) ?? "",
    sort: sorts.find((value) => value === q.get("sort")) ?? sorts[0],
  };
}

export function filterSuffix(values: ReturnType<typeof caseFilters>) {
  const q = new URLSearchParams();
  if (values.phase !== "all") q.set("phase", values.phase);
  if (values.category) q.set("category", values.category);
  if (values.town) q.set("town", values.town);
  if (values.severity) q.set("severity", values.severity);
  if (values.sort !== sorts[0]) q.set("sort", values.sort);
  return q.size ? `?${q}` : "";
}

export function caseStage(phase: ReturnType<typeof caseFilters>["phase"]) {
  if (phase === "community_open" || phase === "community_submitted") return { status: phase };
  return phase === "all" ? {} : { phase };
}

/** Cases behind each tab of CASE_TABS, for the whole event. */
export function stageCounts(s: Situation): Record<(typeof CASE_TABS)[number][0], number> {
  return {
    all: s.cases_total, pending: s.cases_pending, active: s.cases_active,
    community_open: s.cases_community - s.cases_community_submitted,
    community_submitted: s.cases_community_submitted, done: s.cases_done,
  };
}

// Match the public community-report API after trimming Taiwanese phone numbers.
export function validHelperPhone(value: string) {
  return /^(?:0|\+886)[0-9]{8,9}$/.test(value.trim().replace(/[ ()-]/g, ""));
}
