import type { ReportCategory } from "./types";

// Display only choices enabled by the event. Keep less frequent types and
// an explicit escape for people who do not know the official category name.
const priority = ["flooding","fallen_tree","road_blocked","landslide","trapped_person","fire","road_collapse","heavy_rain"];

export function groupChoices(choices: ReportCategory[]) {
  const common = priority.flatMap(key => choices.filter(c => c.key === key));
  const rest = choices.filter(c => c.key !== "other" && !priority.includes(c.key));
  const all = [...common, ...rest];
  return { main: all.slice(0, 6), more: all.slice(6), other: choices.find(c => c.key === "other") };
}

// Three steps, then send. Reading everything through once more (step 3) is optional.
export const steps = ["選災情", "說地點", "加照片送出"] as const;
export const REVIEW_STEP = steps.length;

export function nextCaption(step: number, hasPlace: boolean, hasExtras: boolean, same: boolean) {
  if (step === 0) return "下一步，說地點";
  if (step === 1) return hasPlace ? "下一步，照片選填" : "先不填地點";
  if (step === 2 && !same) return hasExtras ? "送出通報" : "不加照片，直接送出";
  return same ? "確認送出補充資料" : "確認送出";
}

export function validatePhotos(files: Pick<File, "size" | "type">[], remaining: number) {
  if (files.length > remaining) return `最多還能加 ${remaining} 張。這次沒有加入照片，請重新選擇。`;
  if (files.some(f => f.size > 8 * 1024 * 1024)) return "有照片超過 8 MB。請選小一點的照片。";
  if (files.some(f => f.size === 0 || !["image/png","image/jpeg","image/webp"].includes(f.type))) return "無法使用這張照片。請換一張 JPG、PNG 或 WebP 照片。";
  return "";
}

// The API's older "no location" message refers to missing coordinates.
// A typed landmark was still sent and must not be reported as lost.
export function receiptMessage(message: string, landmark: string, hasPin: boolean) {
  return !hasPin && landmark.trim()
    ? message.replace("未提供位置，將另行確認。", "已收到您填寫的地點，實際位置將由承辦人員確認。")
    : message;
}
