# 安全性政策（Security Policy）

AidFlow 是地方政府災害應變使用的災情通報與處理平台，會處理民眾的通報內容與選填的聯絡資料。
我們歡迎並感謝負責任的弱點回報。系統的安全設計、資料保護方式與已知限制，請見
[SECURITY_AND_LIMITATIONS.md](./SECURITY_AND_LIMITATIONS.md)。

## 支援的版本

| 版本 | 是否提供安全性修補 |
| --- | --- |
| `main` 分支最新版（目前為 1.0.x） | 是 |
| 較舊的提交、分支與自行修改的衍生版本 | 否，請先更新到 `main` 最新版 |

修補一律發布在 `main`，不回補舊版本。

## 如何回報弱點

**請不要開公開的 issue、pull request 或在公開場合討論尚未修補的弱點。**

1. **原始碼的弱點**：本 repo 的 **Security** 分頁 → **Report a vulnerability**（私下回報，內容只有維護者看得到）。
2. **某個機關安裝的網站的問題**（設定、主機、帳號、資料）：請通知該網站的營運單位，聯絡方式在該網站的
   `/.well-known/security.txt`（由營運單位以 `SECURITY_CONTACT` 設定）。請同樣不要把細節寫在公開管道。

回報時請盡量提供：

- 受影響的位置（網址、API 路徑或原始碼檔案與行號）與版本（提交編號）。
- 可重現的步驟或概念驗證，以及您觀察到的結果。
- 您評估的影響（能讀到、改到或中斷什麼），以及建議的修補方向（如果有）。
- 請勿附上真實民眾的個人資料；必要時請遮蔽。

## 我們的處理方式

- 目標在 **5 個工作天內**回覆確認收到，並告知初步判斷。
- 確認為弱點後，會依嚴重程度排定修補；修補上線後通知回報者，並在回報者同意下於修補說明中致謝。
- 修補完成前請勿公開細節。若超過 90 天仍未修補，歡迎與我們討論公開時程。
- 本專案沒有弱點獎金計畫。

## 範圍

在範圍內：

- 本 repo 的原始碼與部署設定（`apps/api`、`apps/web`、Dockerfile、`docker-compose.yml` 等）。
- 線上展示 <https://aidflow.tw> 與 <https://api.aidflow.tw>。各機關自行安裝的網站由該機關決定範圍。

不在範圍內：

- 第三方服務本身的問題（代管平台、LINE、各政府開放資料 API、地圖圖磚服務）。請直接向該服務回報。
- 以大量流量造成的阻斷服務（DoS／DDoS）、社交工程、實體入侵。
- 需要先取得使用者裝置或帳號控制權才能成立的情境。
- 僅有自動化掃描工具的輸出、沒有說明實際影響的回報（歡迎補上重現步驟後再回報）。

## 測試時請遵守

本系統在災害期間是實際運作的通報管道，測試不當可能干擾救災。

- **不要在正式的災害平台送出假通報**，也不要觸發會通知承辦人員的動作；請使用示範平台
  （`/p/nantou-heavy-rain-demo`）或依 [README.md](./README.md) 在本機以 docker compose 啟動後測試。
- 不要存取、修改或刪除不屬於您的資料；若意外看到民眾個資，請立即停止並在回報中說明，不要保存或散布。
- 不要進行暴力猜測密碼、大量請求或其他會影響服務可用性的測試。
- 請遵守中華民國相關法規。本政策不代表授權對線上服務進行侵入性測試；需要較深入的測試時，請先經由上述管道聯絡並取得同意。

## English summary

Please report vulnerabilities in the source code privately through this repository's **Security** tab
(**Report a vulnerability**) rather than a public issue. For a problem with one particular installation,
contact the operator of that site (see its `/.well-known/security.txt`).
Only the latest `main` is supported. We aim to acknowledge reports within 5 working days.
In scope: this repository and the demonstration service at `aidflow.tw` / `api.aidflow.tw`.
Out of scope: third-party services, volumetric denial of service and social engineering.
This is a live disaster-reporting channel: never submit fake reports to a live platform, use the
demo platform or a local docker compose stack, and do not access other people's data.
