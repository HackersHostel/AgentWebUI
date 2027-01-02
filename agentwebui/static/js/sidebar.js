// Sidebar (Main, Home, Sidebar states and Organize chats boards), the 56px rail when collapsed, and the drawer on
// small screens.
import { html, useState, useRef, useEffect, useLayoutEffect, store, useStore, cx, dayGroup, navigate, mod, api, toast, local } from './lib.js';
import { Icon } from './icons.js';
import { Logo, targetLogo } from './logos.js';
import { BrandLogo } from './brand.js';
import { Menu, MenuItem, MenuSep, confirm, useToggle } from './ui.js';
import { renameChat, deleteChat, openPalette, openPicker, toggleSidebar, newChat, pinChat, archiveChat, cloneChat, continueWith, chatTarget, exportChat } from './actions.js';
import { startInProject } from './projects.js';
import { updateChat, tagFilter } from './actions.js';
import { ChatMenu, TagFilter, TagFilterBar, TagMarks, hasTags, tagNames } from './tags.js';

export function Sidebar({ drawer = false }) {
  const { chats, route, config, live, projects, filter } = useStore((s) => ({ chats: s.chats, route: s.route, config: s.config, live: s.live, projects: s.projects, filter: tagFilter(s).join() }));
  const [showArchived, setShowArchived] = useState(false);
  const [open, setOpen] = useState(() => local.get('openProjects', {}));
  const close = () => store.set({ drawer: false });
  const go = (hash) => { close(); navigate(hash); };
  // With a filter: the chats with all of its tags in one list, those in projects too. One that waits for you always shows.
  const wanted = filter && filter.split(',');
  const shown = wanted ? chats.filter((c) => hasTags(c, wanted) || c.waiting || live[c.id]?.waiting) : chats;
  const active = shown.filter((c) => !c.archived);
  const archived = shown.filter((c) => c.archived);
  const pinned = active.filter((c) => c.pinned);
  const projectIds = new Set(projects.map((p) => p.id));
  const loose = active.filter((c) => !c.pinned && (wanted || !projectIds.has(c.project_id)));
  const groups = [];
  for (const chat of loose) {
    const name = dayGroup(chat.updated_at);
    let group = groups.find((g) => g.name === name);
    if (!group) groups.push(group = { name, chats: [] });
    group.chats.push(chat);
  }
  const current = route.name === 'chat' ? route.id : null;
  const agents = config?.agents || [];
  const brand = config?.brand || {};
  const toggleProject = (id) => { const next = { ...open, [id]: !open[id] }; setOpen(next); local.set('openProjects', next); };
  const row = (chat) => html`<${ChatRow} key=${chat.id} chat=${chat} on=${chat.id === current} live=${live[chat.id]} go=${() => go(`#/c/${chat.id}`)} />`;
  return html`<aside class=${cx('side', drawer && 'drawer')} aria-label=${drawer ? 'Menu' : 'Sidebar'}>
    <div class="side-head">
      <${BrandLogo} size=${22} />
      <span class="brand">${brand.name || 'AgentWebUI'}</span>
      ${drawer
        ? html`<button class="ib" aria-label="Close menu" onClick=${close}><${Icon} name="close" /></button>`
        : html`<button class="ib" aria-label="Collapse sidebar" title=${`Collapse sidebar  ${mod}\\`} onClick=${toggleSidebar}><${Icon} name="panel" /></button>`}
    </div>
    <div class="side-group" style="margin-top: 6px">
      <button class=${cx('nav', route.name === 'home' && 'on')} style="color: var(--tx)" aria-current=${route.name === 'home' ? 'page' : undefined}
        onClick=${() => { close(); newChat(undefined, { project: null }); }}><${Icon} name="new-chat" /><span class="t">New chat</span><span class="kbd">${mod}N</span></button>
      <button class="nav" onClick=${() => { close(); openPalette(); }}><${Icon} name="search" /><span class="t">Search</span><span class="kbd">${mod}K</span></button>
    </div>
    <div class="side-group" style="margin-top: 10px">
      ${config?.roots?.length > 0 && html`<button class=${cx('nav', route.name === 'files' && 'on')} onClick=${() => go('#/files')}><${Icon} name="folder" /><span class="t">Files</span></button>`}
      <button class="nav" onClick=${() => { close(); openPicker({ tab: 'agents' }); }}><${Icon} name="agent" /><span class="t">Agents</span>${agents.length > 0 && html`<span class="count">${agents.length}</span>`}</button>
      <${TagFilter} chats=${chats.filter((c) => !!c.archived === showArchived)} />
      <button class="nav" onClick=${() => { close(); store.set({ overlay: { type: 'project' } }); }}><${Icon} name="layers" /><span class="t">New project</span></button>
    </div>
    <${TagFilterBar} />
    <div class="side-list">
      ${drawer && agents.length > 0 && html`<div class="lbl">Agents</div>
        ${agents.map((a) => html`<button class="nav" key=${a.id} onClick=${() => { close(); newChat(`agent:${a.id}`); }}>
          <span class="dot" style=${`animation: none; background: ${a.running ? 'var(--ok)' : 'var(--tx-3)'}`}></span>
          <span class="t">${a.name}</span><span class="count">${a.running ? 'running' : 'idle'}</span></button>`)}`}
      ${showArchived ? html`
        <div class="lbl" style="display: flex; align-items: center"><span style="flex: 1">Archived</span>
          <button class="btn btn-g btn-sm" style="height: 22px; padding: 0 6px" onClick=${() => setShowArchived(false)}>Done</button></div>
        ${archived.length === 0 && html`<div class="side-empty"><${Icon} name="archive" size=${18} />${wanted ? 'Nothing archived has these tags.' : 'Nothing archived.'}</div>`}
        ${archived.map(row)}` : html`
        ${!wanted && projects.length > 0 && html`<div class="lbl">Projects</div>
          ${projects.map((p) => {
            const inside = active.filter((c) => c.project_id === p.id && !c.pinned);
            return html`<div key=${p.id}>
              <${ProjectRow} project=${p} open=${!!open[p.id]} count=${inside.length} onToggle=${() => toggleProject(p.id)} onNew=${() => { close(); startInProject(p); }} />
              ${open[p.id] && html`<div class="side-nest">${inside.map(row)}${!inside.length && html`<div class="side-empty" style="padding: 6px 10px; align-items: flex-start">No chats yet.</div>`}</div>`}
            </div>`;
          })}`}
        ${pinned.length > 0 && html`<div class="lbl">Pinned</div>${pinned.map(row)}`}
        ${active.length === 0 && html`<div class="side-empty"><${Icon} name="chat" size=${18} />${wanted ? 'No chat has all of these tags.' : 'Your chats will show up here.'}</div>`}
        ${groups.map((g) => html`<div key=${g.name}><div class="lbl">${g.name}</div>${g.chats.map(row)}</div>`)}
        ${archived.length > 0 && html`<button class="nav" style="margin-top: 8px; color: var(--tx-3)" onClick=${() => setShowArchived(true)}><${Icon} name="archive" /><span class="t">Archived</span><span class="count">${archived.length}</span></button>`}`}
    </div>
    <${Account} />
  </aside>`;
}

function ProjectRow({ project, open, count, onToggle, onNew }) {
  const menu = useToggle();
  return html`<div class=${cx('row-wrap', menu.open && 'menu-open')}>
    <button class="nav" aria-expanded=${open} onClick=${onToggle} title=${[project.folder || project.name, tagNames(project.tags)].filter(Boolean).join('\n')}>
      <${Icon} name="chevron-right" size=${14} class="chev" style=${open ? 'transform: rotate(90deg)' : ''} />
      <${Icon} name="layers" size=${15} /><span class="t">${project.name}</span><${TagMarks} ids=${project.tags} />${count > 0 && html`<span class="count">${count}</span>`}</button>
    <button class="row-more" ref=${menu.ref} aria-label=${`Actions for ${project.name}`} aria-haspopup="menu" onClick=${menu.toggle}><${Icon} name="more" size=${14} /></button>
    ${menu.open && html`<${Menu} anchor=${menu.ref} onClose=${menu.close} label="Project actions" width=${210}>
      <${MenuItem} icon="new-chat" onClick=${onNew}>New chat in project<//>
      ${project.folder && store.get().config?.roots?.length > 0 && html`<${MenuItem} icon="folder-open" onClick=${() => navigate(`#/files?path=${encodeURIComponent(project.folder)}`)}>Open its folder<//>`}
      <${MenuItem} icon="edit" onClick=${() => store.set({ overlay: { type: 'project', project } })}>Edit project…<//>
    <//>`}
  </div>`;
}

function ChatRow({ chat, on, live, go }) {
  const menu = useToggle();
  const [at, setAt] = useState(null); // where you right-clicked; the menu opens there instead of at its button
  const [renaming, setRenaming] = useState(false);
  const [draft, setDraft] = useState(''); // kept here, so a redraw or a new title doesn't replace what you type
  const input = useRef(null);
  useEffect(() => { if (renaming) { input.current?.focus(); input.current?.select(); } }, [renaming]);
  const running = chat.running || chat.elsewhere || live?.running;
  const waiting = chat.waiting || live?.waiting;
  const unread = chat.unread && !running;
  const finish = async (save) => {
    const title = input.current?.value.trim();
    setRenaming(false);
    if (save && title && title !== chat.title) await renameChat(chat.id, title);
  };
  if (renaming) {
    return html`<div class="rename">
      <label class="sr" for=${`rn-${chat.id}`}>Chat title</label>
      <input id=${`rn-${chat.id}`} ref=${input} class="bare" value=${draft} onInput=${(e) => setDraft(e.target.value)}
        onKeyDown=${(e) => { if (e.key === 'Enter') finish(true); if (e.key === 'Escape') { e.stopPropagation(); finish(false); } }}
        onBlur=${() => finish(true)} />
    </div>`;
  }
  const rightClick = (e) => {
    if (e.target.closest('.menu')) return;
    e.preventDefault();
    setAt({ x: e.clientX, y: e.clientY });
    menu.setOpen(true);
  };
  const point = at && { current: { contains: () => false, getBoundingClientRect: () => ({ left: at.x, right: at.x, top: at.y - 4, bottom: at.y - 4 }) } };
  const title = chat.title || 'New chat';
  const names = tagNames(chat.tags);
  const agent = chat.kind === 'agent' && store.get().config?.agents.find((a) => a.id === chat.target);
  return html`<div class=${cx('row-wrap', menu.open && 'menu-open')} onContextMenu=${rightClick}>
    <a class=${cx('nav', on && 'on')} href=${`#/c/${chat.id}`} aria-current=${on ? 'page' : undefined}
      onClick=${(e) => { e.preventDefault(); go(); }} title=${[title, agent?.name, names].filter(Boolean).join(' · ')}>
      <span class="row-mark"><${Logo} name=${targetLogo(`${chat.kind}:${chat.target}`, store.get().config)} size=${14} icon=${chat.kind === 'agent' ? 'agent' : 'chat'} /></span>
      <span class=${cx('t', unread && 'unread')}>${chat.title || 'New chat'}${unread && html`<span class="sr"> (new reply)</span>`}</span>
      <${TagMarks} ids=${chat.tags} />
      ${waiting
        ? html`<span class="flag wait" role="img" aria-label="Needs your approval" title="Needs your approval">!</span>`
        : running ? html`<span class="dot" title="Replying" style="background: var(--ac-tx)"></span>`
        : chat.asks && html`<span class="flag question" role="img" aria-label="Asked you a question" title="Asked you a question">?</span>`}
    </a>
    <button class="row-more" ref=${menu.ref} aria-label=${`Actions for ${chat.title || 'New chat'}`} aria-haspopup="menu"
      aria-expanded=${menu.open} onClick=${() => { setAt(null); menu.toggle(); }}><${Icon} name="more" size=${14} /></button>
    ${menu.open && html`<${ChatMenu} chat=${chat} anchor=${point || menu.ref} onClose=${menu.close} label="Chat actions" width=${250} items=${(tags) => html`
      <${MenuItem} icon="edit" onClick=${() => { setDraft(chat.title || ''); setRenaming(true); }}>Rename<//>
      ${chat.asks && !running && html`<${MenuItem} icon="check" onClick=${() => updateChat(chat.id, { asks: false })}>Clear question<//>`}
      <${MenuItem} icon="pin" onClick=${() => pinChat(chat.id, !chat.pinned)}>${chat.pinned ? 'Unpin' : 'Pin'}<//>
      <${MenuItem} icon="layers" onClick=${() => store.set({ overlay: { type: 'move', chat } })}>Move to project…<//>
      ${tags}
      <${MenuItem} icon="clone" onClick=${() => cloneChat(chat.id)}>Clone<//>
      ${store.get().config?.agents.some((a) => `agent:${a.id}` !== chatTarget(chat)) && html`<${MenuItem} icon="agent" onClick=${() => continueWith(chat)}>Continue with another agent…<//>`}
      <${MenuItem} icon="export" onClick=${() => exportChat(chat.id, 'md')}>Export as Markdown<//>
      <${MenuItem} icon="archive" onClick=${() => archiveChat(chat.id, !chat.archived)}>${chat.archived ? 'Unarchive' : 'Archive'}<//>
      <${MenuSep} />
      <${MenuItem} icon="delete" danger onClick=${() => confirm({
        title: 'Delete this chat?', danger: true, action: 'Delete chat',
        body: `“${chat.title || 'New chat'}” and its messages are removed for good.`,
        onConfirm: () => deleteChat(chat.id),
      })}>Delete…<//>`} />`}
  </div>`;
}

function Account() {
  const { config, passwordRequired } = useStore((s) => ({ config: s.config, passwordRequired: s.passwordRequired }));
  const menu = useToggle();
  const name = config?.user_name || 'You';
  const signOut = async () => {
    await api('/api/logout', { method: 'POST' }).catch(() => {});
    store.set({ signedIn: false });
    toast('Signed out.');
  };
  const to = (hash) => { store.set({ drawer: false }); navigate(hash); };
  return html`<div class="side-foot">
    <button class="account" ref=${menu.ref} aria-haspopup="menu" aria-expanded=${menu.open} onClick=${menu.toggle}>
      <span class="avatar">${name.slice(0, 1).toUpperCase()}</span>
      <span class="who"><span class="n">${name}</span><span class="r">${passwordRequired ? 'Signed in' : 'On this computer'}</span></span>
      <${Icon} name="chevrons-v" style="color: var(--tx-3)" />
    </button>
    ${menu.open && html`<${Menu} anchor=${menu.ref} onClose=${menu.close} label="Account" width=${240} up=${true}>
      <${MenuItem} icon="settings" onClick=${() => to('#/settings/chat')}>Settings<//>
      <${MenuItem} icon="palette" onClick=${() => to('#/settings/appearance')}>Appearance<//>
      <${MenuItem} icon="tag" onClick=${() => to('#/settings/tags')}>Tags<//>
      <${MenuItem} icon="plug" onClick=${() => to('#/settings/providers')}>Providers and agents<//>
      ${config?.roots?.length > 0 && html`<${MenuItem} icon="folder" onClick=${() => to('#/files')}>Files<//>`}
      <${MenuItem} icon="key" keys="?" onClick=${() => store.set({ overlay: { type: 'shortcuts' } })}>Keyboard shortcuts<//>
      ${passwordRequired && html`<${MenuSep} /><${MenuItem} icon="signout" onClick=${signOut}>Sign out<//>`}
    <//>`}
  </div>`;
}

// The edge between the sidebar and the page: drag it or use the arrow keys, double-click for the normal width. The
// width is kept on this browser. It's set on the page directly, so that dragging doesn't draw the open chat again.
const SIDE = { min: 200, normal: 264, max: 480 };
export function SideGrip() {
  const [width, setWidth] = useState(() => Number(local.get('sideWidth', 0)) || SIDE.normal);
  const grip = useRef(null), drag = useRef(null);
  const zoom = () => Number(getComputedStyle(document.documentElement).getPropertyValue('--zoom')) || 1;
  const clamp = (w) => Math.round(Math.max(SIDE.min, Math.min(w, SIDE.max, innerWidth * 0.4 / zoom()))); // as in app.css
  const keep = (w) => { setWidth(w); local.set('sideWidth', w); };
  useLayoutEffect(() => { grip.current.parentElement.style.setProperty('--side', `${width}px`); }, [width]);
  // Without preventDefault on mousedown, the browser starts dragging the chat link that comes under the pointer.
  const down = (e) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { x: e.clientX, from: clamp(width), zoom: zoom() };
  };
  const move = (e) => { const d = drag.current; if (d && e.clientX !== d.x) { d.to = clamp(d.from + (e.clientX - d.x) / d.zoom); setWidth(d.to); } };
  const up = () => { const d = drag.current; drag.current = null; if (d?.to) keep(d.to); };
  const key = (e) => {
    const next = { ArrowLeft: clamp(width) - 16, ArrowRight: clamp(width) + 16, Home: SIDE.min, End: SIDE.max }[e.key];
    if (next === undefined || e.ctrlKey || e.metaKey || e.altKey) return;
    e.preventDefault();
    keep(clamp(next));
  };
  return html`<div ref=${grip} class="side-grip" role="separator" aria-orientation="vertical" aria-label="Sidebar width" tabindex="0"
    aria-valuemin=${SIDE.min} aria-valuemax=${SIDE.max} aria-valuenow=${width} title="Drag to resize, double-click to reset"
    onMouseDown=${(e) => e.preventDefault()} onPointerDown=${down} onPointerMove=${move} onPointerUp=${up} onPointerCancel=${up} onDblClick=${() => keep(SIDE.normal)} onKeyDown=${key}></div>`;
}

export function Rail() {
  const { route, config } = useStore((s) => ({ route: s.route, config: s.config }));
  return html`<nav class="rail" aria-label="Sidebar (collapsed)">
    <${BrandLogo} size=${22} alt=${config?.brand?.name || 'AgentWebUI'} style="margin: 9px 0 10px" />
    <button class="ib" aria-label="Expand sidebar" title=${`Expand sidebar  ${mod}\\`} onClick=${toggleSidebar}><${Icon} name="panel" /></button>
    <button class=${cx('ib', route.name === 'home' && 'on')} aria-label="New chat" title=${`New chat  ${mod}N`} onClick=${() => newChat()}><${Icon} name="new-chat" /></button>
    <button class="ib" aria-label="Search" title=${`Search  ${mod}K`} onClick=${openPalette}><${Icon} name="search" /></button>
    ${config?.roots?.length > 0 && html`<button class=${cx('ib', route.name === 'files' && 'on')} aria-label="Files" title="Files" onClick=${() => navigate('#/files')}><${Icon} name="folder" /></button>`}
    <button class="ib" aria-label="Agents" title="Agents" onClick=${() => openPicker({ tab: 'agents' })}><${Icon} name="agent" /></button>
    <span style="flex: 1"></span>
    <button class="ib" aria-label="Settings" title="Settings" onClick=${() => navigate('#/settings/chat')}><${Icon} name="settings" /></button>
  </nav>`;
}
