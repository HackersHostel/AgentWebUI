// The app's own logo (static/brand, from the Brand board) in the ink of the current theme: the accent's ink on the
// default themes, blue on Graphite and teal on Paper. Terminal and Custom draw the same mark on their own accent,
// mixed as the board mixes it; High contrast uses the bare light glyph. A BRAND_LOGO in .env replaces all of them
// (the server marks the page).
import { html, store, useStore } from './lib.js';
import { mix, customVars } from './prefs.js';

const OWN = document.documentElement.hasAttribute('data-own-logo');
const INKS = new Set(['violet', 'blue', 'teal']);
const asset = (file) => new URL(`../brand/${file}`, import.meta.url).href;

// An ink with its own files, 'hc', or the tile color to draw one on.
function ink(p) {
  if (p.theme === 'graphite') return 'blue';
  if (p.theme === 'paper') return 'teal';
  if (p.theme === 'terminal') return '#1a7d40';
  if (p.theme === 'hc') return 'hc';
  if (p.theme === 'custom') return customVars(p).vars['--ac'];
  return INKS.has(p.accent) ? p.accent : 'violet';
}

// The board's geometry; the back stroke is white at 55% over the tile (62% on the small version).
const FRONT = '12,51 22.5,51 37,13 26.5,13', BACK = '27.5,13 38,13 52,51 41.5,51';
function draw(tile, small) {
  const poly = (points, c) => `<polygon points="${points}" fill="${c}" stroke="${c}" stroke-width="1.6" stroke-linejoin="round"/>`;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="${small ? 13 : 14}" fill="${tile}"/>`
    + `${poly(BACK, mix(tile, '#ffffff', small ? 0.62 : 0.55))}${poly(FRONT, '#ffffff')}<rect x="22.5" y="34" width="18" height="7" rx="1" fill="#ffffff"/></svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

// small: the favicon version, drawn for 20 px and under.
export function logoUrl(p, small = false) {
  if (OWN) return '/brand/logo';
  const i = ink(p);
  if (i === 'hc') return asset('glyph-light.svg');
  return INKS.has(i) ? asset(`${small ? 'favicon' : 'mark'}-${i}.svg`) : draw(i, small);
}

// The tiles have their own corners; a BRAND_LOGO image is rounded here.
export function BrandLogo({ size, alt = '', style = '' }) {
  const prefs = useStore((s) => s.prefs);
  const round = OWN ? `border-radius: ${Math.round(size * 0.3)}px; ` : '';
  return html`<img src=${logoUrl(prefs, size <= 20)} alt=${alt} width=${size} height=${size} style=${round + style} />`;
}

// The tab and home-screen icons follow the theme too. A browser tab can be light or dark, so High contrast gets a
// black tile there; the home screen needs a PNG, which only the inks with files have.
function setIcons(p) {
  if (!p) return;
  const i = ink(p), tile = i === 'hc' ? '#000000' : i;
  tabIcon(OWN ? '/brand/logo' : INKS.has(tile) ? asset(`favicon-${tile}.svg`) : draw(tile, true));
  if (OWN) return;
  document.querySelector('link[rel="apple-touch-icon"]')?.setAttribute('href', asset(`apple-${INKS.has(tile) ? tile : 'violet'}.png`));
}

// While an agent waits for you in any chat, the tab icon has a badge, so you see it from another tab: "!" for an
// approval, "?" for a question.
let drawing = 0;
async function tabIcon(url) {
  const turn = ++drawing;
  const href = badge ? await withBadge(url) : url;
  if (turn === drawing) document.querySelector('link[rel="icon"]')?.setAttribute('href', href);
}
async function withBadge(url) {
  const kind = badge;
  const canvas = Object.assign(document.createElement('canvas'), { width: 64, height: 64 });
  const c = canvas.getContext('2d');
  const circle = (r) => { c.beginPath(); c.arc(43, 21, r, 0, 2 * Math.PI); c.fill(); };
  // The icon's tile has the accent color, so the dot is light and the symbol has the accent. Read while drawing:
  // a new theme isn't on the page yet when this starts.
  const accent = () => (shown.theme === 'hc' ? '#000000' : getComputedStyle(document.documentElement).getPropertyValue('--ac').trim());
  const mark = () => {
    c.fillStyle = '#f1f1f5';
    circle(21);
    c.fillStyle = accent();
    c.font = '800 38px system-ui, sans-serif';
    c.textAlign = 'center';
    c.fillText(kind === 'wait' ? '!' : '?', 43, 35);
  };
  try {
    const image = new Image(64, 64);
    // Not decode(): it can wait for a frame, and a background tab gets none.
    await new Promise((resolve, reject) => { Object.assign(image, { onload: resolve, onerror: reject, src: url }); });
    c.drawImage(image, 0, 0, 64, 64);
    c.globalCompositeOperation = 'destination-out'; // a gap around the badge, whatever the tab's color
    circle(25);
    c.globalCompositeOperation = 'source-over';
    mark();
    return canvas.toDataURL();
  } catch { // a BRAND_LOGO on another site can't be drawn on: show only the badge
    canvas.width = 64;
    mark();
    return canvas.toDataURL();
  }
}

let shown, badge = '';
store.subscribe((s) => {
  const next = anyWaiting(s) ? 'wait' : s.chats.some((c) => c.asks && !c.archived && !c.running && !s.live[c.id]?.running) ? 'ask' : '';
  if (s.prefs === shown && next === badge) return;
  badge = next;
  setIcons(shown = s.prefs);
});
// The chat list can be some seconds old, so a reply this page follows knows better.
function anyWaiting({ chats, live }) {
  return Object.values(live).some((l) => l.following && l.waiting) || chats.some((c) => c.waiting && !live[c.id]?.following);
}
