// Clean geometric dark-panel placeholder SVGs replacing vendor design/official/jpg/page*_bg.jpg
// in the public website preview. Zero vendor artwork; pixel-aligned to design/neos/status.js & neos_*.html.

const STATUS_BAR_SVG = `
  <g stroke="#363942" stroke-width="1" fill="#131419">
    <line x1="166" y1="20" x2="166" y2="62" stroke="#2c2f38"/>
    <rect x="184" y="20" width="30" height="24" rx="12"/>
    <rect x="226" y="20" width="80" height="24" rx="12"/>
    <line x1="324" y1="20" x2="324" y2="62" stroke="#2c2f38"/>
    <rect x="339" y="20" width="30" height="24" rx="12"/>
    <rect x="374" y="20" width="30" height="24" rx="12"/>
    <rect x="414" y="20" width="44" height="24" rx="12"/>
  </g>
  <g fill="#c9cdd6" font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif" font-size="11.5" text-anchor="middle">
    <text x="199" y="36">B</text>
    <text x="266" y="36">Battery</text>
    <text x="354" y="36" font-size="10.5">BT</text>
    <text x="389" y="36" font-size="10">USB</text>
    <text x="436" y="36" font-size="10.5">2.4G</text>
  </g>
  <line x1="20" y1="74" x2="460" y2="74" stroke="#1e2128" stroke-width="1"/>
`;

const CHROME_DEFS = `
  <defs>
    <linearGradient id="chr" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#f2f4f8"/>
      <stop offset="38%" stop-color="#9aa2ae"/>
      <stop offset="68%" stop-color="#4e545f"/>
      <stop offset="100%" stop-color="#dfe4ec"/>
    </linearGradient>
    <radialGradient id="panelGlow" cx="50%" cy="0%" r="85%">
      <stop offset="0%" stop-color="#15171e"/>
      <stop offset="100%" stop-color="#07080b"/>
    </radialGradient>
  </defs>
`;

/** @type {Record<string, string>} */
export const PLACEHOLDER_ART = {
  "page5_bg.svg": `<svg xmlns="http://www.w3.org/2000/svg" width="82" height="321" viewBox="0 0 82 321">
  ${CHROME_DEFS}
  <rect x="0.5" y="0.5" width="81" height="320" rx="14" fill="#0d0e12" stroke="#282b33"/>
  <circle cx="41" cy="148" r="24" fill="none" stroke="url(#chr)" stroke-width="5.5" opacity="0.82"/>
  <circle cx="41" cy="148" r="14" fill="none" stroke="#3c404a" stroke-width="1"/>
  <circle cx="41" cy="124" r="2.2" fill="#f4f7fb"/>
  <line x1="16" y1="268" x2="66" y2="268" stroke="#22252d" stroke-width="1"/>
  <text x="41" y="294" text-anchor="middle" font-family="Georgia, serif" font-size="14" letter-spacing="2" fill="#cfd4dc">NÉOS</text>
  <text x="41" y="309" text-anchor="middle" font-family="-apple-system, sans-serif" font-size="7" letter-spacing="1.6" fill="#676d79">NEOS75</text>
</svg>`,

  "page6_bg.svg": `<svg xmlns="http://www.w3.org/2000/svg" width="480" height="360" viewBox="0 0 480 360">
  ${CHROME_DEFS}
  <rect width="480" height="360" fill="url(#panelGlow)"/>
  ${STATUS_BAR_SVG}
  <rect x="14" y="88" width="452" height="256" rx="14" fill="#0d0f14" stroke="#22252e"/>
  <line x1="240" y1="102" x2="240" y2="236" stroke="#1b1e26" stroke-width="1"/>
  <line x1="24" y1="242" x2="456" y2="242" stroke="#1b1e26" stroke-width="1"/>
</svg>`,

  "page2_bg.svg": `<svg xmlns="http://www.w3.org/2000/svg" width="480" height="360" viewBox="0 0 480 360">
  <defs>
    <linearGradient id="capRim" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="rgba(220,232,255,0.48)"/>
      <stop offset="45%" stop-color="rgba(120,136,166,0.16)"/>
      <stop offset="100%" stop-color="rgba(210,224,250,0.34)"/>
    </linearGradient>
    <radialGradient id="capFill" cx="50%" cy="35%" r="70%">
      <stop offset="0%" stop-color="#191e2c"/>
      <stop offset="70%" stop-color="#0b0d14"/>
      <stop offset="100%" stop-color="#06070a"/>
    </radialGradient>
    <radialGradient id="panelGlow" cx="65%" cy="48%" r="72%">
      <stop offset="0%" stop-color="#121622"/>
      <stop offset="100%" stop-color="#06070a"/>
    </radialGradient>
  </defs>
  <rect width="480" height="360" fill="url(#panelGlow)"/>
  ${STATUS_BAR_SVG}
  <rect x="176" y="88" width="274" height="184" rx="92" fill="url(#capFill)" stroke="url(#capRim)" stroke-width="1.6"/>
  <rect x="182" y="94" width="262" height="172" rx="86" fill="none" stroke="rgba(255,255,255,0.07)" stroke-width="1"/>
  <text x="20" y="336" font-family="Georgia, serif" font-size="22" letter-spacing="2" fill="#cfd4de" opacity="0.88">NÉOS</text>
  <text x="458" y="334" text-anchor="end" font-family="-apple-system, sans-serif" font-size="10" letter-spacing="2.4" fill="#646a76">NEO-RENAISSANCE</text>
</svg>`,

  "page1_bg.svg": `<svg xmlns="http://www.w3.org/2000/svg" width="480" height="360" viewBox="0 0 480 360">
  ${CHROME_DEFS}
  <rect width="480" height="360" fill="url(#panelGlow)"/>
  ${STATUS_BAR_SVG}
  <rect x="18" y="88" width="142" height="252" rx="14" fill="#0d0f14" stroke="#22252e"/>
  <circle cx="89" cy="166" r="40" fill="none" stroke="url(#chr)" stroke-width="8" opacity="0.85"/>
  <circle cx="89" cy="166" r="24" fill="none" stroke="#353944" stroke-width="1"/>
  <circle cx="89" cy="126" r="3" fill="#ffffff"/>
  <text x="89" y="266" text-anchor="middle" font-family="Georgia, serif" font-size="20" letter-spacing="2" fill="#e2e6ee">NÉOS</text>
  <line x1="40" y1="282" x2="138" y2="282" stroke="#262933" stroke-width="1"/>
  <text x="89" y="302" text-anchor="middle" font-family="-apple-system, sans-serif" font-size="8.5" letter-spacing="1.6" fill="#7c8391">NEO-RENAISSANCE</text>
  <text x="89" y="320" text-anchor="middle" font-family="-apple-system, sans-serif" font-size="8" letter-spacing="1.4" fill="#5b616d">TELEMETRY</text>
</svg>`,

  "page3_bg.svg": `<svg xmlns="http://www.w3.org/2000/svg" width="480" height="360" viewBox="0 0 480 360">
  ${CHROME_DEFS}
  <rect width="480" height="360" fill="url(#panelGlow)"/>
  ${STATUS_BAR_SVG}
  <rect x="20" y="88" width="440" height="74" rx="12" fill="#101218" stroke="#242730"/>
  <circle cx="58" cy="125" r="21" fill="none" stroke="url(#chr)" stroke-width="4.5" opacity="0.85"/>
  <circle cx="58" cy="104" r="2" fill="#fff"/>
  <rect x="20" y="176" width="440" height="162" rx="12" fill="#0d0f14" stroke="#242730"/>
</svg>`,

  "page4_bg.svg": `<svg xmlns="http://www.w3.org/2000/svg" width="480" height="360" viewBox="0 0 480 360">
  ${CHROME_DEFS}
  <rect width="480" height="360" fill="url(#panelGlow)"/>
  ${STATUS_BAR_SVG}
  <rect x="10" y="82" width="460" height="268" rx="14" fill="#0d0f14" stroke="#22252e"/>
  <circle cx="78" cy="186" r="40" fill="none" stroke="url(#chr)" stroke-width="7.5" opacity="0.85"/>
  <circle cx="78" cy="186" r="22" fill="none" stroke="#353944" stroke-width="1"/>
  <circle cx="78" cy="186" r="6" fill="#232730" stroke="#7c8391" stroke-width="1"/>
  <text x="53" y="336" text-anchor="middle" font-family="Georgia, serif" font-size="16" letter-spacing="2" fill="#cfd4dc" opacity="0.82">NÉOS</text>
</svg>`,
};
