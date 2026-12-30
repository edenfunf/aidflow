"use client";

// Mobile-first citizen report form. Categories, roles and the map centre all
// come from the platform configuration (Module Registry), not from code.
// Personal data is optional: leaving an e-mail is only needed to receive the
// case's progress, and only offered when the installation can send e-mail.

import dynamic from "next/dynamic";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import PortalShell from "@/components/PortalShell";
import { Skeleton } from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import { getClientKey } from "@/lib/clientKey";
import { categoryHex } from "@/lib/labels";
import { CategoryIcon } from "@/lib/categoryIcons";
import { fmtAgo } from "@/lib/format";
import type { ReportCategory, NearbyReport, PublicPlatform, SubmitReportResponse } from "@/lib/types";
import { portalHref, routeSlug } from "@/lib/safeUrl";

import { Icon } from "@/components/portal/Civic";
import { groupChoices, nextCaption, receiptMessage, REVIEW_STEP, steps, validatePhotos } from "@/lib/citizenReport";
import { outsideCounty } from "@/lib/countyArea";
import { requestLocation } from "@/lib/reportLocation";

const PickerMap = dynamic(() => import("@/components/PickerMap"), { ssr: false, loading: () => <Skeleton className="h-full w-full" /> });

type GeoState = "idle" | "locating" | "ok" | "denied" | "manual" | "outside";

const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]{2,}$/;

/** The server takes a limited number of photos at a time and answers 503 to
 * the rest: wait about as long as it asks (10 s, spread out so that everybody
 * does not come back in the same second), at most twice. */
async function uploadWithPatience(reportId: string, file: File, uploadToken?: string | null): Promise<void> {
  for (let attempt = 1; ; attempt += 1) {
    try {
      await api.uploadReportPhoto(reportId, file, uploadToken);
      return;
    } catch (err) {
      if (attempt >= 3 || !(err instanceof ApiError) || err.status !== 503) throw err;
      await new Promise((r) => setTimeout(r, 8_000 + Math.random() * 6_000));
    }
  }
}

export default function ReportPage() {
  const slug = routeSlug(useParams<{ slug: string }>().slug);
  const [version, setVersion] = useState(0);
  return <ReportForm key={slug + version} slug={slug} restart={() => setVersion(v => v + 1)}/>;
}

function ReportForm({ slug, restart }: { slug: string; restart: () => void }) {
  const [platform, setPlatform] = useState<PublicPlatform | null>(null);
  const [category, setCategory] = useState("");
  const [point, setPoint] = useState<[number, number] | null>(null);
  const [geo, setGeo] = useState<GeoState>("idle");
  const [accuracy, setAccuracy] = useState<number | null>(null);
  // a position the phone gave that is not in the county: used only if the reporter says so
  const [away, setAway] = useState<{ point: [number, number]; accuracy: number } | null>(null);
  const [matches, setMatches] = useState<NearbyReport[]>([]);
  const [checking, setChecking] = useState(false);
  const [lookupFailed, setLookupFailed] = useState(false);
  const [confirmed, setConfirmed] = useState<string | null>(null);
  const cancelLocation = useRef<(() => void) | null>(null);
  useEffect(() => () => cancelLocation.current?.(), []);
  const sending = useRef(false);
  const [address, setAddress] = useState("");
  const [description, setDescription] = useState("");
  const [role, setRole] = useState("citizen");
  const [files, setFiles] = useState<File[]>([]);
  const [subscribe, setSubscribe] = useState(false);
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [email, setEmail] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<SubmitReportResponse | null>(null);
  const [photoNote, setPhotoNote] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement | null>(null);

  const previews = useMemo(() => files.map((f) => ({ name: f.name, url: URL.createObjectURL(f) })), [files]);
  useEffect(() => () => previews.forEach((p) => URL.revokeObjectURL(p.url)), [previews]);

  useEffect(() => {
    setConfirmed(null);
    setMatches([]);
    setLookupFailed(false);
    setReviewedNear(false);
    setChecking(Boolean(point && category));
    if (!point || !category) return;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      api.nearbyReports(slug, { lat: +point[0].toFixed(3), lon: +point[1].toFixed(3), category })
        .then((r) => { if (!cancelled) setMatches(r.items); })
        .catch(() => { if (!cancelled) setLookupFailed(true); })
        .finally(() => { if (!cancelled) { window.clearTimeout(timeout); setChecking(false); } });
    }, 250);
    // A slow lookup must never prevent a report.
    const timeout = window.setTimeout(() => {
      if (!cancelled) { cancelled = true; setChecking(false); setLookupFailed(true); }
    }, 4000);
    return () => { cancelled = true; window.clearTimeout(timer); window.clearTimeout(timeout); };
  }, [slug, point, category]);

  function clearPoint() {
    cancelLocation.current?.();
    setAway(null);
    setGeo("idle");
    setPoint(null);
    setAccuracy(null);
    setConfirmed(null);
    setMatches([]);
  }

  function locate() {
    cancelLocation.current?.();
    setAway(null);
    setGeo("locating");
    cancelLocation.current = requestLocation(navigator.geolocation, (coords) => {
      if (!coords) {
        setGeo("denied");
        return;
      }
      setMapOpen(true);
      const here: [number, number] = [coords.latitude, coords.longitude];
      if (outsideCounty(platform?.county_boundary, here[0], here[1])) {
        // reporting for somewhere else, or testing from the office: do not pin the wrong place
        setAway({ point: here, accuracy: Math.round(coords.accuracy) });
        setGeo("outside");
        return;
      }
      setPoint(here);
      setAccuracy(Math.round(coords.accuracy));
      setGeo("ok");
    });
  }

  // the map opening below must not push the explanation off a phone screen
  const awayNotice = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (geo !== "outside") return;
    const timer = window.setTimeout(() => awayNotice.current?.scrollIntoView({ block: "start" }), 60);
    return () => window.clearTimeout(timer);
  }, [geo]);

  function acceptAway() {
    if (!away) return;
    setPoint(away.point);
    setAccuracy(away.accuracy);
    setGeo("ok");
    setAway(null);
  }

  // no mail server: the e-mail field and the subscription are not shown, and nothing of them is sent
  const emailOn = platform?.email_notifications === true;
  const subscribed = emailOn && subscribe;
  const emailError = emailOn && email.trim() !== "" && !EMAIL_RE.test(email.trim());
  const emailOk = !emailError && (!subscribed || email.trim() !== "");

  async function submit() {
    if (step < 2 || !canMove || sending.current) return;
    sending.current = true;
    setSubmitting(true);
    setError(null);
    try {
      const res = await api.submitReport(slug, {
        category,
        confirmed_cluster_id: confirmed,
        description: description.trim() || null,
        lat: point?.[0] ?? null,
        lon: point?.[1] ?? null,
        address: address.trim() || null,
        reporter_role: role,
        reporter_name: name.trim() || null,
        reporter_contact: phone.trim() || null,
        reporter_email: (emailOn && email.trim()) || null,
        notify_opt_in: subscribed && Boolean(email.trim()),
        client_key: getClientKey(),
      });
      setResult(res);
      if (files.length) {
        let ok = 0;
        let refused: string | null = null;
        for (const f of files.slice(0, 5)) {
          try {
            await uploadWithPatience(res.report_id, f, res.upload_token);
            ok += 1;
          } catch (err) {
            // keep going with the other photos; say why this one is missing
            refused = refused ?? (err as Error).message;
          }
        }
        setPhotoNote(
          ok === files.length
            ? `已上傳 ${ok} 張照片`
            : `已上傳 ${ok}/${files.length} 張照片${refused ? `；未上傳的原因：${refused.replace(/[。；]+$/, "")}` : ""}`
        );
      }
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) { setConfirmed(null); setMatches([]); }
      setError((e as Error).message);
    } finally {
      sending.current = false;
      setSubmitting(false);
    }
  }

  const countyName = platform?.county ?? "本縣";
  const pointOutside = Boolean(point && outsideCounty(platform?.county_boundary, point[0], point[1]));
  const categoryName = platform?.report_categories.find((c) => c.key === category)?.label;

  const center = point ?? platform?.map.center ?? [23.91, 120.69];

  const [step, setStep] = useState(0);
  const [expanded, setExpanded] = useState(false);
  const [mapOpen, setMapOpen] = useState(false);
  const [contactOpen, setContactOpen] = useState(false);
  const [editField, setEditField] = useState("");
  const [reviewedNear, setReviewedNear] = useState(false);
  const extraOptions = useRef<HTMLDivElement>(null);
  const editingContact = step === 2 && editField === "聯絡方式";
  const picker = useRef<HTMLDivElement>(null);
  const nearby = useRef<HTMLDivElement>(null);
  const [fileError, setFileError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    api.publicPlatform(slug).then(p => {
      if (!active) return;
      setPlatform(p);
      if (p.reporter_roles.length && !p.reporter_roles.some(r => r.key === "citizen")) setRole(p.reporter_roles[0].key);
    }).catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [slug, retry]);

  useEffect(() => {
    if (error) document.getElementById("send-error")?.scrollIntoView({ block: "center" });
  }, [error]);
  const heading = useRef<HTMLHeadingElement>(null);
  const exitDialog = useRef<HTMLDialogElement>(null);
  const camera = useRef<HTMLInputElement>(null);
  const router = useRouter();
  const session = useRef("");
  const dirty = Boolean(category || point || address || name || description || files.length || email || phone);
  const hasPlace = Boolean(point || address.trim());
  const extras = Boolean(files.length || description.trim() || name.trim() || phone.trim() || email.trim());
  const selected = matches.find(m => m.cluster_id === confirmed);
  const choices = groupChoices(platform?.report_categories ?? []);
  const canMove = Boolean(platform && category && !checking && geo !== "locating" && !submitting && (step < 2 || emailOk));

  // History contains only a step number and a per-mount identifier. Never save form data.
  useEffect(() => {
    session.current = Date.now().toString(36);
    const previousRestoration = window.history.scrollRestoration;
    window.history.scrollRestoration = "manual";
    window.history.replaceState({ wizard: session.current, step: 0, entry: true }, "", window.location.pathname);
    function onBack(e: PopStateEvent) {
      if (e.state?.wizard !== session.current || sending.current) return;
      if (e.state.entry && exitDialog.current) {
        // A selection has created a guard entry. Keep the form mounted until the
        // person explicitly leaves or decides to continue.
        window.history.pushState({ wizard: session.current, step: 0 }, "", window.location.pathname);
        if (!exitDialog.current.open) exitDialog.current.showModal();
        return;
      }
      if (Number.isInteger(e.state.step) && e.state.step >= 0 && e.state.step <= REVIEW_STEP) {
        if (e.state.step === 3 || e.state.step === 0) setEditField("");
        setStep(e.state.step);
        setError(null);
      }
    }
    window.addEventListener("popstate", onBack);
    return () => {
      window.removeEventListener("popstate", onBack);
      window.history.scrollRestoration = previousRestoration;
    };
  }, []);
  useEffect(() => {
    if (platform || result) {
      heading.current?.focus({ preventScroll: true });
      window.scrollTo({ top: 0, behavior: "instant" });
    }
  }, [step, result, platform, editField]);
  useEffect(() => {
    if (step === 1 && mapOpen && !result) picker.current?.scrollIntoView({ block: "center" });
  }, [step, mapOpen, result, Boolean(point)]);
  useEffect(() => {
    if (expanded) extraOptions.current?.scrollIntoView({ block: "start" });
  }, [expanded]);
  useEffect(() => {
    if (result ? !submitting : !dirty) return;
    const confirmExit = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = true; };
    window.addEventListener("beforeunload", confirmExit);
    return () => window.removeEventListener("beforeunload", confirmExit);
  }, [dirty, result, submitting]);

  function go(target: number) {
    if (sending.current) return;
    setError(null);
    if (target < step && window.history.state?.wizard === session.current && window.history.state.step === step) {
      window.history.go(target - step);
      return;
    }
    window.history.pushState({ wizard: session.current, step: target }, "", window.location.pathname);
    setStep(target);
  }

  const checkNearby = step === 1 && matches.length > 0 && !confirmed && !reviewedNear;
  function proceed() {
    if (step === REVIEW_STEP || (step === 2 && !editField)) { void submit(); return; }
    if (checkNearby) {
      setReviewedNear(true);
      nearby.current?.focus({ preventScroll: true });
      nearby.current?.scrollIntoView({ block: "start" });
      return;
    }
    if (editField && step > 0 && window.history.state?.wizard === session.current) {
      window.history.go(3 - step);
    } else go(step + 1);
  }

  function addPictures(input: HTMLInputElement) {
    const chosen = Array.from(input.files ?? []);
    input.value = "";
    const problem = validatePhotos(chosen, 5 - files.length);
    setFileError(problem);
    if (!problem) setFiles([...files, ...chosen]);
  }

  function choose(c: ReportCategory) {
    const on = category === c.key;
    function select() {
      if (window.history.state?.entry && window.history.state.wizard === session.current) {
        window.history.pushState({ wizard: session.current, step: 0 }, "", window.location.pathname);
      }
      setCategory(c.key);
    }
    return <button type="button" key={c.key} aria-pressed={on} className="c-choice" onClick={select}>
      <span className="c-symbol" style={{ color: categoryHex(c.key) }}><CategoryIcon category={c.key} size={32}/></span>
      <strong>{c.key === "other" ? "其他或不確定" : c.label}</strong>
      {on && <span className="c-picked"><Icon name="check" size={18}/></span>}
    </button>;
  }

  function viewRow(label: string, value: ReactNode, index: number) {
    return <div className="c-review-row">
      <div><span>{label}</span><strong>{value}</strong></div>
      <button type="button" className="c-edit" aria-label={"修改" + label} onClick={() => {
        if (label === "聯絡方式") setContactOpen(true);
        setEditField(index === 0 ? "" : label);
        go(index);
      }} disabled={submitting}>
        <Icon name="pencil" size={19}/>修改</button>
    </div>;
  }

  if (result) {
    const caseHref = result.case_id ? portalHref(slug, "cases", result.case_id) : null;
    return <PortalShell platform={platform} slug={slug}>
      <section className="c-sheet c-receipt">
        <span className="c-success"><Icon name="check" size={48}/></span>
        <h1 ref={heading} tabIndex={-1}>通報已送出</h1>
        <p>{receiptMessage(result.message, address, Boolean(point))}</p>
        <div className="c-ticket">
          <strong>{categoryName}</strong>
          {address.trim() && <p>填寫的地點　{address.trim()}</p>}
          {!caseHref && <small>目前還沒有案件編號，不用重複通報。</small>}
          {result.case_number && <p>案件編號 <bdi>{result.case_number}</bdi></p>}
          {result.case_number && <small>可以將這個畫面截圖，留著查進度。</small>}
          <p role="status">{submitting && files.length ? "照片上傳中，請先不要關閉畫面。" : photoNote}</p>
          {result.notify_opt_in && <p>進度更新時會寄信到 {email}。可從信中取消通知。</p>}
        </div>
        {!submitting && <div className="c-stack">
          {caseHref && <Link className="c-action c-green" href={caseHref}>查看這件的進度 <Icon name="right"/></Link>}
          <Link className={caseHref ? "c-action" : "c-action c-green"} href={portalHref(slug)}>回到災情地圖</Link>
          <button type="button" className="c-link" onClick={restart}>再通報一筆</button>
        </div>}
      </section>
    </PortalShell>;
  }

  const contactFields = <>
    <p className="c-hint">您的聯絡資料不會公開。只供承辦人員查證災情{emailOn ? "及寄送您選擇接收的通知" : ""}。您可要求查詢、更正或刪除。</p>
    <label className="c-field">稱呼（選填）<input value={name} onChange={e=>setName(e.target.value)} maxLength={100} autoComplete="name"/></label>
    <label className="c-field">電話（選填）<input type="tel" value={phone} onChange={e=>setPhone(e.target.value)} maxLength={100} autoComplete="tel"/></label>
    {emailOn && <>
      <label className="c-opt"><input type="checkbox" checked={subscribe} onChange={e=>setSubscribe(e.target.checked)}/>我想用電子郵件收到進度通知</label>
      <label className="c-field">電子信箱{subscribe ? "（接收通知必填）" : "（選填）"}
        <input type="email" autoComplete="email" placeholder="name@example.com" maxLength={254} value={email} onChange={e=>setEmail(e.target.value)} aria-invalid={emailError} required={subscribe}/>
      </label>
      {!emailOk && <div role="alert" className="c-notice">{emailError ? "信箱格式不正確，請確認信箱，例如 name@example.com。" : "要收到通知，請填寫電子信箱，或取消勾選。"}</div>}
    </>}
  </>;

  return <PortalShell platform={platform} slug={slug} onExit={() => {
    if (dirty || submitting) exitDialog.current?.showModal();
    else router.push(platform ? portalHref(slug) : "/");
  }}>
    <dialog className="c-dialog" ref={exitDialog} aria-labelledby="exit-title">
      <h2 id="exit-title">{submitting ? "正在送出，請稍候" : "要離開通報嗎？"}</h2>
      {!submitting && <p>離開後，剛才填的內容會清空。</p>}
      <div className="c-stack">
        <button className="c-action c-green" type="button" onClick={() => exitDialog.current?.close()}>{submitting ? "知道了" : "繼續填寫"}</button>
        {!submitting && <button className="c-action" type="button" onClick={() => router.replace(portalHref(slug))}>離開，回地圖</button>}
      </div>
    </dialog>
    {!platform ? error ? <div className="c-sheet" role="alert"><p>目前無法開啟這個事件。請重新載入，或回首頁選擇事件。</p>
      <button className="c-action" type="button" onClick={() => { setError(null); setRetry(v => v+1); }}>重新載入</button></div> : <Skeleton className="h-60"/> :
      <>
        <div className="c-journey">
          <div className="c-event-line"><span>{platform.name}</span><b>{step === REVIEW_STEP ? "送出前確認" : `第 ${step+1} 步，共 ${steps.length} 步`}</b></div>
          <ol aria-label="通報步驟">{steps.map((s,i)=><li key={s} aria-current={i === step ? "step" : undefined} className={i <= step ? "is-past" : ""}>
            {i < step && <Icon name="check" size={18}/>}{i === 2 && editingContact ? "留資料" : s}
          </li>)}</ol>
        </div>
        <section className={step === 0 ? "c-sheet c-choices" : "c-sheet"} aria-labelledby="question">
          <h1 id="question" ref={heading} tabIndex={-1}>{["發生什麼事？","災情在哪裡？",editingContact ? "怎麼聯絡您？" : "有現場照片嗎？","送出前，請看一遍"][step]}{step < 3 && <span className={step === 0 ? "c-need is-required" : "c-need"}>{step === 0 ? "必填" : "選填"}</span>}</h1>
          {step === 0 && <>
            <p className="c-lead">這一步一定要選，選錯可以重選。其他步驟都是選填。</p>
            <div className="c-options" role="group" aria-label="災情類別">
              {choices.main.map(choose)}
              {choices.other && choose(choices.other)}
              {choices.more.length > 0 && <button type="button" className="c-choice c-more" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
                <Icon name={expanded ? "down" : "plus"} size={26}/>{expanded ? "收起類別" : "看更多類別"}
              </button>}
            </div>
            {expanded && <div ref={extraOptions} className="c-other-options">
              <h2>更多災情類別</h2>
              <div className="c-options mt-3">{choices.more.map(choose)}</div>
            </div>}
            {!expanded && choices.more.length > 0 && <p className="c-hint">更多類別包含 {choices.more.slice(0,3).map(c => c.label).join("、")}等。</p>}
          </>}
          {step === 1 && <>
            <p className="c-lead">建議提供地點，承辦人員才找得到。人在現場可以用定位，也可以只寫地標或路口。</p>
            <button type="button" className="c-action c-green c-wide" disabled={geo === "locating"} onClick={locate}>
              <Icon name="target"/>{geo === "locating" ? "正在定位…" : point ? "重新用手機定位" : "用我現在的位置"}
            </button>
            <div aria-live="polite">
              {geo === "locating" && <div className="c-notice">手機若詢問能否使用位置，請按「允許」。<button type="button" className="c-link" onClick={clearPoint}>取消定位</button></div>}
              {geo === "denied" && <div className="c-notice">{point ? "沒能重新定位，已保留原位置。" : "手機無法定位。請直接在下方寫地點，或從地圖選擇。"}</div>}
              {geo === "outside" && <div ref={awayNotice} className="c-notice scroll-mt-24" role="alert">
                <strong>您現在的位置不在{countyName}。</strong>
                <p>請在下方地圖點災情發生的地方，或直接寫地點。{point ? "已保留您先前標的位置。" : ""}</p>
                <button type="button" className="c-link" onClick={acceptAway}>災情就在我現在的位置</button>
              </div>}
              {pointOutside && geo === "manual" && <div className="c-notice">標出的位置不在{countyName}，請確認有沒有點錯。確定沒錯可以繼續通報。</div>}
              {point && <div className="c-point"><span>{geo === "ok" ? `已定位，誤差約 ${accuracy ?? "?"} 公尺` : "已在地圖上標出地點"}</span><button type="button" className="c-link" onClick={clearPoint}>清除圖釘</button></div>}
            </div>
            <label className="c-field">地點或附近地標（選填）
              <input value={address} onChange={e => setAddress(e.target.value)} maxLength={300} placeholder="例如：埔里國小正門前"/>
            </label>
            <button type="button" className="c-link" aria-expanded={mapOpen} onClick={() => setMapOpen(!mapOpen)}>
              <Icon name="map"/>{mapOpen ? "收起地圖" : "打開地圖選位置"}<Icon name="down" size={20}/>
            </button>
            {mapOpen && <>
              <p className="c-hint">點一下災害發生處。點錯可以再點一次，或拖動圖釘。</p>
              <div ref={picker} className="c-picker">
                <PickerMap label={categoryName} center={center} zoom={point ? 15 : platform.map.zoom ?? 11} point={point}
                  accuracy={geo === "ok" ? accuracy : null} color={categoryHex(category)} onPick={(lat,lon) => {
                    cancelLocation.current?.();
                    setAway(null);
                    setPoint([lat,lon]);
                    setGeo("manual");
                  }}/>
              </div>
            </>}
            <p className="c-hint">公開地圖只顯示大致位置。</p>
            <div role="status">{checking ? "正在比對附近災情…" : lookupFailed ? "暫時無法比對附近災情，仍可繼續。" : point && !matches.length ? "附近沒有相似通報。" : ""}</div>
            {matches.length > 0 && <div ref={nearby} className="c-matches" tabIndex={-1}>
              <h2>附近有人通報，和您看到的一樣嗎？</h2>
              <p>同一件事可以選下方通報來補充。不確定就按「繼續通報」。</p>
              {matches.map(m => <button type="button" key={m.cluster_id} aria-pressed={m.cluster_id === confirmed} onClick={() => { setReviewedNear(true); setConfirmed(m.cluster_id === confirmed ? null : m.cluster_id); }}>
                <strong>{m.town} {m.category_label} · {m.status_label}</strong>
                <small>{fmtAgo(m.last_reported_at)}</small>
                <span className="c-images">{m.photos.map(path =>
                  // eslint-disable-next-line @next/next/no-img-element
                  <img key={path} src={api.mediaUrl(path)} alt={m.category_label + "現場照片"}/>
                )}</span>
                {m.photos.length === 0 && <small>尚無現場照片</small>}
                <b>{confirmed === m.cluster_id ? "✓ 已選同一災點，點此取消" : "這是同一災點"}</b>
              </button>)}
            </div>}
          </>}
          {step === 2 && <>
            {!editingContact && <>
            <p className="c-lead">沒照片也可以。請留在安全的地方。</p>
            {files.length < 5 && <div className="c-photo-actions">
              <input hidden ref={camera} type="file" accept="image/jpeg,image/png,image/webp" capture="environment" onChange={e => addPictures(e.target)}/>
              <input hidden ref={fileInput} type="file" accept="image/jpeg,image/png,image/webp" multiple onChange={e => addPictures(e.target)}/>
              <button type="button" className="c-action" onClick={()=>camera.current?.click()}><Icon name="camera" size={32}/>拍攝現場照片</button>
              <button type="button" className="c-action" onClick={()=>fileInput.current?.click()}><Icon name="photo" size={32}/>選擇照片</button>
            </div>}
            {fileError && <div role="alert" className="c-notice">{fileError}</div>}
            {previews.length > 0 && <div className="c-images">{previews.map((p,i) => <div key={p.url}>
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src={p.url} alt={`照片 ${i+1}`}/>
              <button className="c-link" type="button" aria-label={`移除第 ${i+1} 張照片`} onClick={()=>{ setFiles(files.filter((_,j)=>j!==i)); setFileError(""); }}><Icon name="close" size={19}/>移除</button>
            </div>)}</div>}
            <p className="c-hint">最多 5 張，每張 8 MB 以內。<b>照片和說明會公開</b>，請避開人臉、車牌、門牌和聯絡資料。</p>
            <label className="c-field">想補充什麼？（選填）
              <textarea rows={2} maxLength={2000} placeholder="例如：積水到膝蓋，車子過不去" value={description} onChange={e=>setDescription(e.target.value)}/>
            </label>
            </>}
            {editingContact ? contactFields : <details className="c-extra" open={contactOpen || !emailOk} onToggle={e => setContactOpen(e.currentTarget.open)}>
              <summary>留下聯絡方式{emailOn ? "或接收進度通知" : ""}（選填）<Icon name="down"/></summary>
              {contactFields}
            </details>}
            {platform.reporter_roles.length > 1 && <label className="c-field">通報身分<select value={role} onChange={e=>setRole(e.target.value)}>
              {platform.reporter_roles.map(r => <option key={r.key} value={r.key}>{r.label}</option>)}
            </select></label>}
          </>}
          {step === 3 && <>
            <p className="c-lead">往下看完，再按「{confirmed ? "確認送出補充資料" : "確認送出"}」。</p>
            {viewRow("災情類別",categoryName,0)}
            {viewRow("發生地點",<>{point && (geo === "ok" ? "已用手機定位" : "已在地圖上標記")}{pointOutside && `（不在${countyName}）`}{point && address.trim() ? " · " : ""}{address.trim() || (!point ? "尚未提供" : "")}</>,1)}
            {!hasPlace && <div className="c-notice">沒填地點，承辦人員可能找不到現場。可以按「修改」補上地標，或直接送出。</div>}
            {selected && <p className="c-point">補充同一災點　{selected.town} {selected.category_label} · {fmtAgo(selected.last_reported_at)}</p>}
            {viewRow("照片和說明",<>{files.length ? `${files.length} 張照片` : "沒有照片"}{description.trim() && <span className="block whitespace-pre-wrap">{description.trim()}</span>}</>,2)}
            {previews.length > 0 && <div className="c-images">{previews.map((p,i)=>
              // eslint-disable-next-line @next/next/no-img-element
              <img key={p.url} src={p.url} alt={`即將公開的照片 ${i+1}`}/>
            )}</div>}
            {viewRow("聯絡方式",[name.trim(),phone.trim(),email.trim()].filter(Boolean).join(" · ") || "未留下資料",2)}
            {!emailOk && <p className="c-notice" role="alert">請按「修改」確認電子信箱，或取消勾選通知。</p>}
            {emailOn && <p>電子郵件通知　{subscribed ? "已勾選" : "不寄送"}</p>}
            {role !== "citizen" && <p>通報身分　{platform.reporter_roles.find(r=>r.key===role)?.label}</p>}
          </>}
          {step === 2 && !hasPlace && !editField && <div className="c-notice">您還沒填地點，承辦人員可能找不到現場。可以按「上一步」補上地標，也可以直接送出。</div>}
          {step >= 2 && error && <div id="send-error" role="alert" className="c-notice">{error}</div>}
          {step === 2 && !editField && <button type="button" className="c-action c-wide mt-5" disabled={!canMove} onClick={() => go(REVIEW_STEP)}>送出前先看一遍（可略過）</button>}
        </section>
        <div className={step === 3 ? "c-dock c-final" : "c-dock"}>
          <div className="c-dock-inner">
            {step === 0 && <div className="c-picked-label" role="status">{categoryName ? `已選擇「${categoryName}」` : "請先選一種災情"}</div>}
            {step > 0 && <button type="button" className="c-action c-previous" disabled={submitting} onClick={()=>{ setEditField(""); go(step-1); }}><Icon name="back" size={20}/>上一步</button>}
            <button type="button" disabled={!canMove}
              className={`c-action c-proceed ${step === REVIEW_STEP || (step === 2 && !editField) ? "c-primary" : "c-green"}`}
              onClick={e => { if (e.detail === 1 || e.detail === 0) proceed(); }}>
              {submitting ? "送出中…" : checking ? "比對附近災情中…" : geo === "locating" ? "定位中…" : step >= 2 && !emailOk ? "請確認信箱" : checkNearby ? `先看附近 ${matches.length} 筆通報`
                : step === 1 && reviewedNear && !confirmed && matches.length ? "繼續通報"
                : editField && step < 3 ? "回到確認頁" : nextCaption(step, hasPlace, extras, Boolean(confirmed))}
              {(step < 2 || (step === 2 && editField)) && <Icon name="right" size={22}/>}
            </button>
          </div>
        </div>
      </>}
  </PortalShell>;
}
