// Tags: the marks in the chat list, the names in the chat's header, and the list that sets them in a chat's menu.
import { html, useState, useEffect, useLayoutEffect, useRef, store, useStore, cx, navigate } from './lib.js';
import { Icon } from './icons.js';
import { Menu, MenuItem, MenuSep } from './ui.js';
import { saveTag, setTags } from './actions.js';

// As TAG_COLORS in store.py. Each is a --tag-* color in tokens.css.
export const TAG_COLORS = ['blue', 'green', 'orange', 'purple', 'red', 'teal', 'yellow', 'pink', 'gray'];
export const tagColor = (color) => `--c: var(--tag-${color})`;
export const nextColor = (tags) => {
  const used = (color) => tags.filter((t) => t.color === color).length;
  return TAG_COLORS.reduce((best, color) => (used(color) < used(best) ? color : best));
};
// The tags with these ids, by name.
export const tagsOf = (ids, tags = store.get().tags) => tags.filter((t) => ids?.includes(t.id));
export const tagNames = (ids) => tagsOf(ids).map((t) => t.name).join(', ');

export const TagMark = ({ color }) => html`<span class="tag-mark" style=${tagColor(color)} aria-hidden="true"></span>`;
export const TagPill = ({ tag }) => html`<span class="tag" style=${tagColor(tag.color)} title=${tag.name}><${TagMark} color=${tag.color} /><span class="t">${tag.name}</span></span>`;

// Small marks, for a row in a list. Their names are in the row's tooltip, and here for screen readers.
export function TagMarks({ ids }) {
  const tags = tagsOf(ids, useStore((s) => s.tags));
  if (!tags.length) return null;
  return html`<span class="tag-marks"><span class="sr">(tags: ${tags.map((t) => t.name).join(', ')})</span>
    ${tags.slice(0, 3).map((t) => html`<${TagMark} key=${t.id} color=${t.color} />`)}${tags.length > 3 && html`<span aria-hidden="true">+${tags.length - 3}</span>`}</span>`;
}

export function TagPills({ ids }) {
  const tags = tagsOf(ids, useStore((s) => s.tags));
  if (!tags.length) return null;
  const more = tags.slice(3).map((t) => t.name).join(', ');
  return html`<span class="tag-pills" role="group" aria-label="Tags">${tags.slice(0, 3).map((t) => html`<${TagPill} key=${t.id} tag=${t} />`)}
    ${more && html`<span class="meta" title=${more}>+${tags.length - 3}<span class="sr"> (${more})</span></span>`}</span>`;
}

// Find, tick or create tags. It stays open, so you can pick several. Enter takes the first match, or creates the tag.
export function TagPicker({ value, onChange, typing = true }) {
  const tags = useStore((s) => s.tags);
  const [text, setText] = useState('');
  const input = useRef(null);
  const picked = useRef(value);
  const creating = useRef(false);
  picked.current = value;
  useEffect(() => { if (typing) input.current?.focus({ preventScroll: true }); }, [typing]);
  const name = text.trim().replace(/\s+/g, ' ');
  const shown = tags.filter((t) => t.name.toLowerCase().includes(name.toLowerCase()));
  const isNew = name && !tags.some((t) => t.name.toLowerCase() === name.toLowerCase());
  const change = (id, on) => onChange([...tagsOf(picked.current).map((t) => t.id).filter((t) => t !== id), ...(on ? [id] : [])]);
  const toggle = (id) => change(id, !picked.current.includes(id));
  const create = async () => {
    if (creating.current) return;
    creating.current = true;
    const tag = await saveTag(null, { name });
    creating.current = false;
    if (!tag) return;
    setText('');
    change(tag.id, true);
    input.current?.focus();
  };
  const enter = (e) => {
    if (e.key !== 'Enter' || e.isComposing || !name) return;
    e.preventDefault();
    if (!shown.length) { create(); return; }
    toggle(shown[0].id);
    setText('');
  };
  return html`<div class="menu-find"><${Icon} name="search" size=${14} /><label class="sr" for="tag-find">Find or create a tag</label>
      <input id="tag-find" ref=${input} class="bare" autocomplete="off" maxlength="40" placeholder=${tags.length ? 'Find or create a tag…' : 'Name your first tag…'} value=${text}
        onInput=${(e) => setText(e.target.value)} onKeyDown=${enter} /></div>
    <div class="tag-list">${shown.map((t, i) => { const on = value.includes(t.id); return html`<button key=${t.id} class=${cx('mi', name && i === 0 && 'hot')}
      role="menuitemcheckbox" aria-checked=${String(on)} onClick=${() => toggle(t.id)}><span class=${cx('cb', on && 'on')}>${on && html`<${Icon} name="check" />`}</span>
      <${TagMark} color=${t.color} /><span class="t">${t.name}</span></button>`; })}</div>
    ${isNew && html`<button class=${cx('mi', !shown.length && 'hot')} role="menuitem" onClick=${create}><${Icon} name="plus" /><span class="t">Create “${name}”</span><${TagMark} color=${nextColor(tags)} /></button>`}`;
}

// The list for one chat, with the ways to clear it and to change the tags themselves.
function ChatTags({ chat, typing, onBack }) {
  const any = useStore((s) => s.tags).some((t) => chat.tags?.includes(t.id));
  const back = useRef(null);
  useEffect(() => { back.current?.focus({ preventScroll: true }); }, []);
  return html`${onBack && html`<button ref=${back} class="mi tag-back" role="menuitem" onClick=${onBack}><${Icon} name="chevron-left" />Tags</button>`}
    <${TagPicker} value=${chat.tags || []} typing=${typing} onChange=${(tags) => setTags(chat.id, tags)} />
    <${MenuSep} />
    ${any && html`<${MenuItem} icon="close" onClick=${() => setTags(chat.id, [], { undo: true })}>Remove all tags<//>`}
    <${MenuItem} icon="settings" onClick=${() => { store.set({ drawer: false }); navigate('#/settings/tags'); }}>Manage tags…<//>`;
}

// The Tags item of a chat's menu, and the list it opens beside the menu: on a click, with →, or when you rest on it.
function TagsItem({ chat, onPage }) {
  const [open, setOpen] = useState(''); // 'hover', or 'click': then you can type in it at once
  const item = useRef(null), timer = useRef(0);
  const later = (fn, ms) => { clearTimeout(timer.current); timer.current = setTimeout(fn, ms); };
  const narrow = () => matchMedia('(max-width: 760px)').matches;
  const count = tagsOf(chat.tags, useStore((s) => s.tags)).length;
  useEffect(() => () => clearTimeout(timer.current), []);
  useLayoutEffect(() => {
    if (!open) return undefined;
    // Resting on another item closes the list, unless you are using it. A short wait lets the pointer cut the corner.
    const menu = item.current.closest('.menu');
    const over = (e) => {
      const list = menu.querySelector('.menu'), at = e.target.closest('.mi');
      if (!at) return;
      if (at === item.current || list?.contains(at) || list?.contains(document.activeElement)) clearTimeout(timer.current);
      else later(() => setOpen(''), 250);
    };
    menu.addEventListener('pointerover', over);
    return () => menu.removeEventListener('pointerover', over);
  }, [open]);
  const show = () => { clearTimeout(timer.current); if (narrow()) onPage(); else setOpen('click'); };
  const close = () => { setOpen(''); item.current?.focus({ preventScroll: true }); };
  return html`<button ref=${item} class=${cx('mi', open && 'hot')} role="menuitem" aria-haspopup="menu" aria-expanded=${!!open} onClick=${show}
      onPointerEnter=${(e) => e.pointerType === 'mouse' && !open && !narrow() && later(() => setOpen('hover'), 120)} onPointerLeave=${() => !open && clearTimeout(timer.current)}
      onKeyDown=${(e) => { if (e.key === 'ArrowRight') { e.preventDefault(); show(); } }}>
      <${Icon} name="tag" /><span style="flex: 1">Tags</span>${count > 0 && html`<span class="k">${count}</span>`}<${Icon} name="chevron-right" size=${14} /></button>
    ${open && html`<${Menu} anchor=${item} side onClose=${close} label="Tags" width=${230}><${ChatTags} chat=${chat} typing=${open === 'click'} /><//>`}`;
}

// A chat's menu. `items` gets the Tags item to put among its own. On a phone there is no room beside the menu, so the
// list takes its place.
export function ChatMenu({ chat, items, ...menu }) {
  const [page, setPage] = useState(false);
  return html`<${Menu} ...${menu}>${page ? html`<${ChatTags} chat=${chat} typing=${false} onBack=${() => setPage(false)} />`
    : items(html`<${TagsItem} chat=${chat} onPage=${() => setPage(true)} />`)}<//>`;
}
