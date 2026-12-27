import Link from "next/link";
import type { ReactNode } from "react";

const paths = {
  report: "M3 9h4l13-5v16L7 15H3z M7 9v6l2 6h4l-2-5 M22 10v4",
  status: "M6 5H4v16h16V5h-2 M9 3h6v4H9z M8 14l3 3 5-6",
  map: "M2 5l7-3 6 3 7-3v17l-7 3-6-3-7 3z M9 2v17 M15 5v17",
  pin: "M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0z M15 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0z",
  right: "M4 12h16m-7-7 7 7-7 7", back: "M20 12H4m7-7-7 7 7 7",
  next: "m9 5 7 7-7 7", down: "m5 9 7 7 7-7",
  phone: "M4 3h4l2 5-3 2q2 5 7 7l2-3 5 2v4q0 2-3 2C10 21 3 14 2 6q0-3 2-3z",
  home: "M2 11 12 2l10 9 M5 9v12h5v-7h4v7h5V9",
  check: "m4 12 5 5L20 6", close:"M5 5l14 14M5 19 19 5",
  camera:"M3 6h4l2-3h6l2 3h4q1 0 1 2v11q0 1-1 1H3q-1 0-1-1V8q0-2 1-2z M16 13a4 4 0 1 1-8 0 4 4 0 1 1 8 0",
  photo:"M3 3h18v18H3z M3 18l6-6 4 4 3-3 5 5 M17 8a2 2 0 1 1-4 0 2 2 0 1 1 4 0",
  target:"M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0 M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M12 1v3m0 16v3M1 12h3m16 0h3",
  pencil:"m4 15 12-12 5 5-12 12-6 1z M13 6l5 5",
  help:"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M9 9a3 3 0 1 1 4 3q-1 .4-1 2m0 3v.2",
  plus:"M12 4v16M4 12h16", clock:"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M12 6v6l4 2",
  filter:"M2 6h4m4 0h12M2 18h12m4 0h4M6 4h4v4H6zM14 16h4v4h-4z",
  list:"M9 5h12M9 12h12M9 19h12M3 5h1M3 12h1M3 19h1",
};
export function Icon({ name, size = 24 }: { name: keyof typeof paths; size?: number }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" fill="none"><path d={paths[name]} /></svg>;
}

export function Seal() {
  return <svg viewBox="0 0 48 48" width="46" height="46" aria-hidden="true">
    <rect width="48" height="48" rx="15" fill="#075951" />
    <circle cx="32" cy="14" r="5.5" fill="#ffcb71" />
    <path d="m5 30 12-18 9 12 4-5 13 14-14-7-4 5-8-10z" fill="white"/>
    <path d="M9 33q6-4 15 0t15 0m-26 5q4-2 11 0t11 0" stroke="#92e2cb" strokeWidth="2.6" strokeLinecap="round" fill="none"/>
  </svg>;
}

export function Emergency() {
  return <a className="c-emergency" href="tel:119"><Icon name="phone" size={21} />危及生命，先打 <strong>119</strong></a>;
}

export function ServiceHeader({ title, children }: { title: string; children?: ReactNode }) {
  return <header className="c-header">
    <div className="c-wrap">
      <Link href="/" aria-label={title + "，回首頁"} className="c-name"><Seal /><span>{title}</span></Link>
      {children}
    </div>
  </header>;
}
