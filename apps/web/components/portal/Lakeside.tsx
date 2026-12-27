// An original, lightweight panorama. No map tiles or location permission on the front page.
export default function Lakeside() {
  return <svg viewBox="0 0 760 420" fill="none" aria-hidden="true" className="c-lake" preserveAspectRatio="xMaxYMax meet">
    <defs>
      <linearGradient id="hillSky" x1="0" x2="0" y1="0" y2="1">
        <stop stopColor="#c8e8e3"/><stop offset=".57" stopColor="#fff3d5"/>
      </linearGradient>
      <linearGradient id="hillWater" x1="0" x2=".2" y1="0" y2="1"><stop stopColor="#96d8ce"/><stop offset="1" stopColor="#49a6ad"/></linearGradient>
      <g id="fir"><path d="M0 0v-54" stroke="currentColor" strokeWidth="3"/><path fill="currentColor" d="M0-91-12-56h5l-12 22h8l-14 23h50L11-34h7L7-56h5z"/></g>
      <g id="home"><path d="M0 0v-28l17-14 16 14V0z" fill="#ffefcc"/><path d="M33-28h36V0H33z" fill="#dbbb8d"/><path fill="#bd5438" d="M-5-26 17-46h36l21 20H31L17-39 3-26z"/><path d="M12 0v-17h9V0m21-18h7v8h-7zm13 0h7v8h-7z" fill="#385b5c"/></g>
    </defs>
    <path fill="url(#hillSky)" d="M0 0h760v420H0z"/>
    <circle cx="476" cy="111" r="65" fill="#ffdda0" opacity=".5"/>
    <circle cx="476" cy="111" r="53" fill="#f9b45d"/>
    <g fill="#fffcf1">
      <path d="M210 104q4-11 35-13c12-33 48-39 68-13q24-10 40 14 31 1 39 12z"/>
      <path d="M527 82q5-9 22-9 18-35 47-8 31-51 68-11 35-1 46 28z"/>
    </g>
    <path stroke="#315b58" strokeWidth="3.3" strokeLinecap="round" d="M349 48q10-1 15 7 6-10 17-10m-64 14q6-1 11 5 5-7 12-7m43 21q6-1 11 5 5-7 12-7"/>
    <path d="M0 222 123 130l68 41 85-46 58 31 36-11 73 36 65-49 22 2 57-39 94 57 79-52v202H0z" fill="#9fcac2"/>
    <path d="m470 170 60-36 57-39-46 58-31 3-29 31zM234 158l42-33 58 31-53-16z" fill="#d6e2c9"/>
    <path d="M0 234 168 161l76 44 77-37 38 15 62-39 47 26 37 10 60 35 107-81 88 26v134H0z" fill="#609e9b"/>
    <path d="m295 243 126-99-21 40-46 28 27-6-50 44zm280-24 97-85-36 61z" fill="#43898a"/>
    <path d="M0 260q154-84 238-41l56 11q64-38 127 2l126-15 78-24 135 36v47H0z" fill="#3a797b"/>
    <path d="M0 248h760v172H0z" fill="url(#hillWater)"/>
    <path d="M300 263h202m-110 12h80m-119 40h208m-245 52h207m-50-12h135m-237 36h39" stroke="#d4f1dc" strokeWidth="3" strokeLinecap="round"/>
    <path d="M452 254h40m-69 14h60m-45 16h52m-77 16h60m-57 23h52m-76 24h67" stroke="#fff4bf" strokeWidth="5" strokeLinecap="round"/>
    <path d="M0 159q94 39 175 51t196 79H0z" fill="#236863"/>
    <path d="M760 110q-54 35-103 72t-97 37q-25 4-64 32h264z" fill="#206460"/>
    <g transform="translate(584 246) scale(.9)">
      <path d="M-12 0v-25h24V0zm3-27v-22H9v22zm2-23v-22H7v22zm4-24v-11h6v11z" fill="#ffe9bb"/>
      <path d="m-26-27 6 7h40l6-7-8 2-18-13-18 13zm3-23 5 7h36l5-7-7 2L0-61l-16 13zm4-22 5 6h28l5-6-6 2L0-83l-13 13z" fill="#a54832"/><path stroke="#5a4842" strokeWidth="2" d="M0-97v16M0-61v11M0-38v11M0-14V0"/>
    </g>
    <path d="M476 257q68-24 107-20t177-62v102H523z" fill="#72a469"/>
    <path d="M516 265q70-24 122-17t122-39v59H516z" fill="#377b57"/>
    <path d="M495 270h265v10H611z" fill="#f3deaa"/>
    <g color="#164f48">{[0,1,2,3,4,5,6].map(i=><use key={i} href="#fir" transform={`translate(${645+i*22} ${232-i*6}) scale(${.6+i%3*.25})`}/>)}</g>
    <g fill="#fffae7"><path d="M323 317h45l-8 8h-29zm20-4v-32l-16 32zm4 0h12l-12-21z"/><path d="M392 289h19l-3 4h-13z"/></g>
    <path d="M760 251q-70 7-148 51t-143 50q-51 2-92 68h383z" fill="#97bc67"/>
    <path d="M760 287q-66 0-110 34t-98 42q-50 9-85 57h293z" fill="#5c9b56"/>
    <path d="M534 420q17-33 93-56 40-11 0-24t15-40l15 2q-58 20-5 32t-8 38q-47 14-64 48z" fill="#ffe2ab"/>
    <use href="#home" transform="translate(528 333) scale(.94)"/>
    <use href="#home" transform="translate(608 305) scale(.7)"/>
    <use href="#home" transform="translate(576 355) scale(.78)"/>
    <g color="#256850"><use href="#fir" transform="translate(517 346) scale(.64)"/><use href="#fir" transform="translate(499 353) scale(.45)"/></g>
    <path d="M0 301q171-3 251 34t188 85H0z" fill="#4d915a"/>
    <path d="M0 333q152-2 285 87H0zm760-15q-38 21-83 39t-60 63h143z" fill="#175b4d"/>
    <g color="#124e44"><use href="#fir" transform="translate(690 398) scale(1.4)"/><use href="#fir" transform="translate(734 384) scale(2.15)"/><use href="#fir" transform="translate(656 420)"/><use href="#fir" transform="translate(246 388)"/></g>
    <path d="M0 420h390q-4-28-41-24-25-56-71-24-33-17-56 5Q125 338 0 343zm760 0H583q7-37 52-26 48-44 125-14z" fill="#104844"/>
  </svg>;
}
