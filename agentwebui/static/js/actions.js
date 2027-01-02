// Everything the screens do: load, send, stream, stop, answer, retry, switch, and move between screens.
import { recentTask } from './tasks.js';
import { api, readEvents, store, local, drafts, navigate, toast, ApiError, readBase64, saveFile } from './lib.js';
import { logoUrl } from './brand.js';
import { confirm } from './ui.js';

export async function loadConfig() {
  const config = await api('/api/config');
  store.set({ config });
  followChecks(config);
  return config;
}

// Where each provider runs is checked in the background (#16): read the config again until no provider is checking.
let following = 0;
export function followChecks(config, tries = 0) {
  clearTimeout(following);
  if (tries >= 20 || !config?.providers?.some((p) => p.checking)) return;
  following = setTimeout(async () => {
    try {
      const next = await api('/api/config');
      store.set({ config: next });
      followChecks(next, tries + 1);
    } catch { /* the next loadConfig() tries again */ }
  }, 1000);
}

// A reply counts as read once its chat is on screen in a tab you can see.
const onScreen = () => (!document.hidden && store.get().route.name === 'chat' ? store.get().route.id : null);
function read(chat) {
  if (!chat?.unread) return;
  chat.unread = false;
  api(`/api/chats/${chat.id}`, { method: 'PATCH', body: { unread: false } }).catch(() => { /* the next look tries again */ });
}

// While another server answers in the chat on screen you can't send there: look more often than the 15 seconds for its end.
let looking = 0;
function lookAgain() {
  clearTimeout(looking);
  looking = setTimeout(() => { if (store.get().chat?.elsewhere) loadChats(); }, 2000);
}

export async function loadChats() {
  try {
    const chats = await api('/api/chats');
    read(chats.find((c) => c.id === onScreen()));
    const chat = store.get().chat;
    const fresh = chat && chats.find((c) => c.id === chat.id);
    const patch = fresh && (fresh.title !== chat.title || fresh.pinned !== chat.pinned || fresh.archived !== chat.archived || fresh.project_id !== chat.project_id)
      ? { chats, chat: { ...chat, title: fresh.title, pinned: fresh.pinned, archived: fresh.archived, project_id: fresh.project_id } } : { chats };
    const before = store.get().chats;
    if (patch.chat || fresh) patch.chat = { ...(patch.chat || chat), tasks: fresh.tasks, tags: fresh.tags };
    store.set(patch);
    const known = new Set(store.get().tags.map((t) => t.id));
    if (chats.some((c) => c.tags.some((t) => !known.has(t)))) loadTags(); // made in another browser
    watchTasks(before, chats, chat);
    // Another server on the same DATA_DIR started, finished or added a reply in the chat on screen: show it.
    if (fresh && !chat.loading && !store.get().live[chat.id]?.running
      && (fresh.elsewhere !== !!chat.elsewhere || (fresh.moved && fresh.updated_at !== chat.updated_at))) openChat(chat.id);
    else if (fresh?.elsewhere) lookAgain();
  }
  catch (e) { if (e.status !== 401) store.set({ offline: e.status === 0 }); }
}

export async function loadProjects() {
  try { store.set({ projects: await api('/api/projects') }); }
  catch { /* the sidebar shows none */ }
}

// --- tags ---
export async function loadTags() {
  try { store.set({ tags: await api('/api/tags') }); }
  catch { /* the chats show none */ }
}

export async function saveTag(id, fields) {
  try {
    const tag = await api(`/api/tags${id ? `/${id}` : ''}`, { method: id ? 'PATCH' : 'POST', body: fields });
    await loadTags();
    return tag;
  } catch (e) { toast(e.message); return null; }
}

export async function deleteTag(id) {
  try { await api(`/api/tags/${id}`, { method: 'DELETE' }); }
  catch (e) { toast(e.message); }
  await Promise.all([loadTags(), loadProjects(), loadChats()]);
}

// Shown at once and saved in the order you click, one after the other.
let tagging = Promise.resolve(), toSave = 0;
export function setTags(id, tags, { undo = false } = {}) {
  const before = store.get().chats.find((c) => c.id === id)?.tags || [];
  store.set((s) => ({ chats: s.chats.map((c) => (c.id === id ? { ...c, tags } : c)), chat: s.chat?.id === id ? { ...s.chat, tags } : s.chat }));
  toSave += 1;
  tagging = tagging.then(async () => {
    try { await api(`/api/chats/${id}`, { method: 'PATCH', body: { tags } }); }
    catch (e) { toast(e.message); }
    toSave -= 1;
    if (!toSave) await loadChats();
  });
  if (undo) toast(`Removed ${before.length === 1 ? 'the tag' : `${before.length} tags`}.`, { action: 'Undo', onAction: () => setTags(id, before) });
  return tagging;
}

// The tags a new chat will get: the ones you picked for it (`draftTags`), or else its project's.
const projectTags = (id, projects = store.get().projects) => projects.find((p) => p.id === id)?.tags || [];
export const newChatTags = ({ draftTags, draftProject, projects }) => draftTags || projectTags(draftProject, projects);

// Put the new chat in a project, or in none. Tags you picked yourself stay; those of the project change along.
export function draftInProject(id) {
  const { draftTags, draftProject } = store.get();
  const before = projectTags(draftProject);
  store.set({ draftProject: id, draftTags: draftTags && [...new Set([...draftTags.filter((t) => !before.includes(t)), ...projectTags(id)])] });
}

// The tags the chat list is filtered by, without deleted ones.
export const tagFilter = ({ tagFilter: ids, tags } = store.get()) => ids.filter((id) => tags.some((t) => t.id === id));

export function targets(config = store.get().config) {
  if (!config) return [];
  const hidden = store.get().chatPrefs?.hiddenModels || {};
  return [
    ...config.agents.map((a) => ({ value: `agent:${a.id}`, kind: 'agent', name: a.name, agent: a })),
    ...config.models.filter((m) => !hidden[`model:${m.id}`]).map((m) => ({ value: `model:${m.id}`, kind: 'model', name: m.model, model: m })),
  ];
}

export function describeTarget(value, config = store.get().config) {
  if (!value || !config) return null;
  const [kind, rest] = [value.slice(0, value.indexOf(':')), value.slice(value.indexOf(':') + 1)];
  if (kind === 'agent') {
    const agent = config.agents.find((a) => a.id === rest);
    return { kind, value, name: agent ? agent.name : rest, agent, missing: !agent };
  }
  const model = config.models.find((m) => m.id === rest);
  const name = model ? model.model : rest.slice(rest.indexOf('/') + 1);
  return { kind, value, name, model, provider: model?.provider_name, missing: !model };
}

export const chatTarget = (chat) => (chat && chat.kind ? `${chat.kind}:${chat.target}` : null);

export function defaultTarget() {
  const all = targets();
  const saved = local.get('defaultTarget', null);
  if (saved && all.some((t) => t.value === saved)) return saved;
  return (all.find((t) => t.kind === 'model') || all[0])?.value || null;
}

// --- routing ---
export function parseRoute(hash = location.hash) {
  const path = hash.replace(/^#\/?/, '');
  const [head, query = ''] = path.split('?');
  const [first, second] = head.split('/');
  const params = new URLSearchParams(query);
  if (first === 'c' && second) return { name: 'chat', id: second };
  if (first === 'settings') return { name: 'settings', section: second || 'appearance' };
  if (first === 'files') return { name: 'files', path: params.get('path') || '', file: params.get('file') || '' };
  if (!first) return { name: 'home' };
  return { name: 'missing' };
}

export async function onRoute() {
  const route = parseRoute();
  const previous = store.get().chat;
  store.set({ route, drawer: false });
  // A temporary chat disappears once you leave it.
  if (previous?.temporary && !(route.name === 'chat' && route.id === previous.id)) forgetTemporary(previous.id);
  if (route.name === 'chat') await openChat(route.id);
  else store.set({ chat: null });
}

function forgetTemporary(id) {
  if (store.get().live[id]?.running) return;
  api(`/api/chats/${id}`, { method: 'DELETE' }).catch(() => {});
}

// A new chat starts with the tags the sidebar is filtered by, so it shows up there.
export function newChat(target, { temporary = false, project = null } = {}) {
  const filter = tagFilter();
  const patch = { draftTemporary: temporary, draftTags: filter.length ? [...new Set([...filter, ...projectTags(project)])] : null };
  if (target) patch.draftTarget = target;
  if (project !== undefined) patch.draftProject = project;
  store.set(patch);
  navigate('#/');
  requestAnimationFrame(() => document.getElementById('composer')?.focus());
}

const oldestLoaded = (chat) => chat?.messages?.find((m) => typeof m.id === 'number')?.id;

// Read the messages before the ones on screen: the next few, or all of them.
export async function loadEarlier(id, all = false) {
  const { chat, chatPrefs } = store.get();
  if (chat?.id !== id || !chat.earlier || chat.readingEarlier) return;
  const first = oldestLoaded(chat);
  const show = (change) => {
    const now = store.get().chat;
    if (now?.id === id) store.set({ chat: { ...now, readingEarlier: false, ...(oldestLoaded(now) === first ? change(now) : {}) } });
  };
  store.set({ chat: { ...chat, readingEarlier: true, earlierFailed: false } });
  try {
    const { messages, earlier } = await api(`/api/chats/${id}/messages?before=${first}${all ? '' : `&limit=${chatPrefs?.openWith || 50}`}`);
    show((now) => ({ messages: [...messages, ...now.messages], earlier }));
  } catch { show(() => ({ earlierFailed: true })); }
}

export async function openChat(id) {
  if (store.get().chat?.id !== id) store.set({ chat: { id, loading: true, messages: [] } });
  try {
    const limit = store.get().chatPrefs?.openWith ?? 50;
    const first = oldestLoaded(store.get().chat); // a chat that is read again keeps the older messages you loaded
    const chat = await api(`/api/chats/${id}${limit ? `?limit=${limit}${first ? `&from=${first}` : ''}` : ''}`);
    if (store.get().route.id !== id) return;
    if (chat.unread && onScreen() === id) {
      read(chat);
      store.set((s) => ({ chats: s.chats.map((c) => (c.id === id ? { ...c, unread: false } : c)) }));
    }
    store.set({ chat });
    if (chat.elsewhere) lookAgain();
    if (chat.running && !store.get().live[id]?.following) {
      setLive(id, { running: true, parts: [], following: true });
      const response = await api(`/api/chats/${id}/events`, { raw: true });
      follow(id, response);
    }
  } catch (e) {
    if (e.status === 404) store.set({ chat: { id, missing: true, messages: [] } });
    else if (e.status !== 401) store.set({ chat: { id, error: e.message, messages: [] } });
  }
}

// --- live replies ---
function setLive(id, patch) {
  store.set((s) => ({ live: { ...s.live, [id]: { ...(s.live[id] || { parts: [] }), ...patch } } }));
}

function rememberQuota(agentId, quota, stale = false) {
  const config = store.get().config;
  if (!agentId || !config?.agents?.some((agent) => agent.id === agentId)) return;
  store.set({ config: { ...config, agents: config.agents.map((agent) => (
    agent.id === agentId ? { ...agent, quota, quotaStale: stale } : agent)) } });
}

function upsert(parts, part) {
  const i = parts.findIndex((p) => p.type === part.type && p.id === part.id);
  if (i < 0) return [...parts, part];
  const next = parts.slice();
  next[i] = part;
  return next;
}

function fold(live, event) {
  const parts = live.parts || [];
  switch (event.type) {
    case 'delta':
    case 'thought': {
      const kind = event.type === 'delta' ? 'text' : 'thought';
      const last = parts[parts.length - 1];
      if (last && last.type === kind) return { ...live, parts: [...parts.slice(0, -1), { ...last, text: last.text + event.text }] };
      return { ...live, parts: [...parts, { type: kind, text: event.text, started: Date.now() }] };
    }
    case 'plan': case 'tool': case 'part':
      return { ...live, parts: upsert(parts, event.part) };
    case 'permission':
      return { ...live, parts: upsert(parts, event.part), waiting: true };
    case 'permission_answered': {
      const next = upsert(parts, event.part);
      return { ...live, parts: next, waiting: next.some((p) => p.type === 'permission' && p.state === 'waiting') };
    }
    case 'notice':
      return { ...live, parts: [...parts, { type: 'notice', text: event.text }] };
    case 'modes':
      return { ...live, modes: event.modes };
    case 'config':
      return { ...live, config: event.config, modes: event.modes || live.modes };
    case 'commands':
      return { ...live, commands: event.commands };
    case 'quota':
      return { ...live, quota: event.quota, quotaStale: false };
    case 'steers':
      return { ...live, steers: true };
    case 'error':
      return { ...live, error: event.message };
    default:
      return live;
  }
}

// What the agent reported during the turn becomes part of the chat's agent state when the turn ends.
function agentState(chat, live) {
  if (chat.kind !== 'agent') return chat.agent;
  const next = { ...(chat.agent || {}), connected: true, suggestion: '' }; // the last one was for the message before
  if (live.modes) next.modes = live.modes;
  if (live.config) next.config = live.config;
  if (live.commands) next.commands = live.commands;
  if (live.quota !== undefined) { next.quota = live.quota; next.quotaStale = false; }
  return next;
}

// An agent can suggest your next message. It comes a moment after the reply, when its events have ended.
async function loadSuggestion(id) {
  try {
    const { suggestion } = await api(`/api/chats/${id}/suggestion`);
    const { chat, live } = store.get();
    if (suggestion && chat?.id === id && chat.agent && !live[id]?.running) store.set({ chat: { ...chat, agent: { ...chat.agent, suggestion } } });
  } catch { /* none, then */ }
}

async function follow(id, response) {
  let queue = [];
  let next = false; // a queued message was sent when this reply ended
  let scheduled = false;
  let titled = false; // the agent named the chat
  const known = store.get().chat?.id === id ? store.get().chat : store.get().chats.find((chat) => chat.id === id);
  const quotaAgentId = known?.kind === 'agent' ? known.target : null;
  const flush = () => {
    scheduled = false;
    const events = queue;
    queue = [];
    let live = store.get().live[id] || { parts: [] };
    for (const event of events) {
      if (event.type === 'user') {
        const chat = store.get().chat;
        if (chat?.id === id && !chat.messages.some((m) => m.id === event.message.id)) {
          store.set({ chat: { ...chat, messages: [...chat.messages, event.message] } });
        }
      } else if (event.type === 'tasks') {
        showTasks(id, event.tasks);
      } else if (event.type === 'message') {
        const chat = store.get().chat;
        if (chat?.id === id) store.set({ chat: { ...chat, messages: [...chat.messages, event.message], agent: agentState(chat, live) } });
        live = { ...live, parts: [], error: null, done: true, lastReply: event.message };
      } else if (event.type === 'queue') {
        showQueue(id, event.queued);
      } else if (event.type === 'end') {
        next = !!event.next;
        live = { ...live, running: next, waiting: false, following: next };
      } else {
        live = fold(live, event);
        if (event.type === 'quota' && quotaAgentId) rememberQuota(quotaAgentId, event.quota);
      }
    }
    setLive(id, live);
    if (events.some((e) => e.type === 'title')) { titled = true; loadChats(); }
    if (events.some((e) => e.type === 'end')) {
      loadChats();
      // An agent can name the chat a moment after a short reply.
      if (!titled && store.get().chats.some((c) => c.id === id && c.kind === 'agent')) setTimeout(loadChats, 5000);
      notifyDone(id, live);
      if (store.get().chat?.id === id && store.get().chat.kind === 'agent') loadSuggestion(id);
    }
    if (events.some((e) => e.type === 'permission')) notifyWaiting(id);
    if (events.some((e) => e.type === 'permission_answered')) loadChats();
  };
  try {
    await readEvents(response, (event) => {
      queue.push(event);
      if (scheduled) return;
      scheduled = true;
      // A background tab gets no animation frames, but still has to notice a question or the end.
      const run = () => { if (scheduled) flush(); };
      requestAnimationFrame(run);
      setTimeout(run, 500);
    });
  } catch {
    // The connection dropped; the reply keeps running on the server and the chat picks it up again on open.
  }
  if (queue.length) flush();
  if (next) { await resume(id); return; }
  const live = store.get().live[id];
  if (live?.running) {
    setLive(id, { running: false, following: false });
    if (store.get().chat?.id === id) setTimeout(() => openChat(id), 800);
  }
}

function showQueue(id, queued) {
  const chat = store.get().chat;
  if (chat?.id === id) store.set({ chat: { ...chat, queued } });
}

// Follow the reply to a queued message, which the server started itself.
async function resume(id) {
  setLive(id, { running: true, parts: [], error: null, following: true, sentAt: Date.now() });
  try {
    await follow(id, await api(`/api/chats/${id}/events`, { raw: true }));
  } catch {
    setLive(id, { running: false, following: false });
    if (store.get().chat?.id === id) openChat(id);
  }
}

// Send a message while a reply is running: it waits on the server, which sends it when that reply ends.
export async function enqueue(id, text, files = []) {
  try {
    const response = await api(`/api/chats/${id}/messages`, { method: 'POST', body: { text, files: files.map((f) => f.id), queue: true }, raw: true });
    if (response.headers.get('Content-Type')?.includes('json')) showQueue(id, (await response.json()).queued);
    else { // the reply ended just before, so this is the next one already
      setLive(id, { running: true, parts: [], error: null, following: true, sentAt: Date.now() });
      follow(id, response);
    }
    return true;
  } catch (e) { toast(e.message); return false; }
}

// Take a waiting message back; null when it was sent already.
export async function unqueue(id, itemId) {
  try {
    const item = await api(`/api/chats/${id}/queue/${itemId}`, { method: 'DELETE' });
    const chat = store.get().chat;
    if (chat?.id === id) store.set({ chat: { ...chat, queued: (chat.queued || []).filter((i) => i.id !== itemId) } });
    return item;
  } catch (e) { toast(e.message); return null; }
}

// Give a waiting message to the agent while it works. The reply's events then show it there.
export async function sendNow(id, itemId) {
  try { await api(`/api/chats/${id}/queue/${itemId}/send`, { method: 'POST' }); } catch (e) { toast(e.message); }
}

// Stop the reply and send a waiting message instead.
export async function interruptWith(id, itemId) {
  try { await api(`/api/chats/${id}/queue/${itemId}/interrupt`, { method: 'POST' }); } catch (e) { toast(e.message); }
}

// Send a message. A new chat is created first from the home screen's choices (target, folder, the agent's
// model and options, project, temporary) and the tags picked there. `edit` sends a new version of an earlier message.
export async function send(text, { target, cwd, files = [], config, project, temporary, edit } = {}) {
  const state = store.get();
  let chat = state.chat;
  try {
    if (!chat || state.route.name !== 'chat') {
      const prefs = state.chatPrefs || {};
      const isModel = target?.startsWith('model:');
      const modelConfig = isModel ? {
        ...(prefs.instructions ? { instructions: prefs.instructions } : {}),
        ...(prefs.temperature != null ? { temperature: prefs.temperature } : {}),
        ...(prefs.maxTokens ? { max_tokens: prefs.maxTokens } : {}),
      } : config;
      chat = await api('/api/chats', { method: 'POST', body: { target, cwd, config: modelConfig, project_id: project || undefined, temporary: !!temporary,
        tags: temporary || !state.draftTags ? undefined : state.draftTags.filter((id) => state.tags.some((t) => t.id === id)) } });
      const title = (text || files[0]?.name || '').split('\n')[0].slice(0, 60);
      chat = { ...chat, title };
      store.set({ chat: { ...chat, messages: [], running: true }, draftTarget: null, draftTemporary: false, draftTags: null });
      if (!chat.temporary) store.set((s) => ({ chats: [{ ...chat, running: true }, ...s.chats] }));
      history.pushState(null, '', `#/c/${chat.id}`);
      store.set({ route: { name: 'chat', id: chat.id } });
    }
    if (edit != null) {
      const at = chat.messages.findIndex((m) => m.id === edit);
      if (at >= 0) store.set({ chat: { ...chat, messages: chat.messages.slice(0, at) } });
    }
    setLive(chat.id, { running: true, parts: [], error: null, following: true, sentAt: Date.now(), voice: state.voice?.active });
    const response = await api(`/api/chats/${chat.id}/messages`, { method: 'POST', body: { text, files: files.map((f) => f.id), edit: edit ?? undefined }, raw: true });
    if (!chat.temporary) loadChats();
    await follow(chat.id, response);
    return true;
  } catch (e) {
    if (chat?.id) setLive(chat.id, { running: false, following: false });
    toast(e instanceof ApiError ? e.message : 'Couldn’t send the message.');
    if (edit != null && chat?.id) openChat(chat.id);
    return false;
  }
}

export async function upload(file) {
  const limit = (store.get().config?.upload_mb || 25) * 1024 * 1024;
  if (file.size > limit) throw new ApiError(413, `${file.name} is larger than ${store.get().config?.upload_mb || 25} MB.`);
  const data = await readBase64(file);
  return api('/api/files', { method: 'POST', body: { name: file.name || 'pasted image.png', type: file.type || '', data } });
}

export async function retry(chatId) {
  const chat = store.get().chat;
  if (chat?.id === chatId) {
    const messages = chat.messages.slice();
    if (messages.length && messages[messages.length - 1].role === 'assistant') messages.pop();
    store.set({ chat: { ...chat, messages } });
  }
  setLive(chatId, { running: true, parts: [], error: null, following: true, sentAt: Date.now() });
  try {
    const response = await api(`/api/chats/${chatId}/retry`, { method: 'POST', raw: true });
    await follow(chatId, response);
  } catch (e) {
    setLive(chatId, { running: false, following: false });
    toast(e.message);
    openChat(chatId);
  }
}

export async function showVersion(chatId, messageId) {
  try {
    const { messages } = await api(`/api/chats/${chatId}/version`, { method: 'POST', body: { message: messageId } });
    const chat = store.get().chat;
    if (chat?.id === chatId) store.set({ chat: { ...chat, messages, earlier: 0 } });
  } catch (e) { toast(e.message); }
}

export async function stop(chatId) {
  try { await api(`/api/chats/${chatId}/cancel`, { method: 'POST' }); }
  catch (e) { toast(e.message); }
}

export async function answer(chatId, questionId, option) {
  try { await api(`/api/chats/${chatId}/permissions/${questionId}`, { method: 'POST', body: { option } }); }
  catch (e) { toast(e.status === 404 ? 'That question was already answered or has expired.' : e.message); }
}

export async function setMode(chatId, mode) {
  try {
    const { modes } = await api(`/api/chats/${chatId}/mode`, { method: 'POST', body: { mode } });
    const chat = store.get().chat;
    if (chat?.id === chatId) store.set({ chat: { ...chat, agent: { ...(chat.agent || {}), modes } } });
    setLive(chatId, { modes });
  } catch (e) { toast(e.message); }
}

// --- the agent's model, effort and toggles ---
export const optionChoices = (option) => (option.options || []).flatMap((o) => (o.options ? o.options : [o]));
export const choiceName = (option) => optionChoices(option).find((c) => c.value === option.currentValue)?.name || String(option.currentValue);

export async function setConfig(chatId, option, value) {
  const chat = store.get().chat;
  if (!chat || chat.id !== chatId) return;
  const before = chat.agent;
  const optimistic = (before?.config || []).map((o) => (o.id === option.id ? { ...o, currentValue: value } : o));
  store.set({ chat: { ...chat, agent: { ...(before || {}), config: optimistic } } });
  setLive(chatId, { config: undefined });
  try {
    const { config } = await api(`/api/chats/${chatId}/config`, { method: 'POST', body: { id: option.id, value } });
    const current = store.get().chat;
    if (current?.id !== chatId) return;
    const mode = config.find((o) => o.category === 'mode' && o.type === 'select');
    const agent = { ...(current.agent || {}), config };
    if (mode && agent.modes) agent.modes = { ...agent.modes, current: mode.currentValue };
    const note = option.type === 'boolean' ? `${option.name} ${value ? 'on' : 'off'}` : `Switched to ${choiceName({ ...option, currentValue: value })}`;
    const marker = { id: `note-${Date.now()}`, role: 'note', content: note };
    store.set({ chat: { ...current, agent, messages: [...current.messages, marker] } });
    if (option.category === 'model' || option.id === 'model') local.set(`agentConfig:${chat.target}`, { ...local.get(`agentConfig:${chat.target}`, {}), [option.id]: value });
  } catch (e) {
    const current = store.get().chat;
    if (current?.id === chatId) store.set({ chat: { ...current, agent: before } });
    toast(e.message);
  }
}

// The options an agent offers, before any chat with it exists (the server starts it once and remembers).
export async function loadAgentOptions(agentId, refresh = false) {
  const { options, quota, quotaStale } = await api(`/api/agents/${agentId}/options${refresh ? '?refresh=1' : ''}`);
  const config = store.get().config;
  store.set({ config: { ...config, agents: config.agents.map((a) => (
    a.id === agentId ? { ...a, options, quota, quotaStale: !!quotaStale } : a)) } });
  return options;
}

export async function switchAgentProvider(agentId, providerId) {
  const result = await api(`/api/agents/${agentId}/provider`, { method: 'POST', body: { provider: providerId } });
  local.set(`agentConfig:${agentId}`, null);
  await loadConfig();
  try { await loadAgentOptions(agentId, true); } catch { /* the model menu retries when opened */ }
  const { chat } = store.get();
  if (chat?.kind === 'agent' && chat.target === agentId) {
    const cwd = chat.cwd;
    if (cwd) store.set({ draftCwd: cwd });
    newChat(`agent:${agentId}`, { temporary: !!chat.temporary, project: chat.project_id || null });
    toast('Provider switched. A new chat is ready.');
  } else {
    const name = result?.provider?.providers?.find((p) => p.id === providerId)?.name || providerId;
    toast(`Provider switched to ${name}.`);
  }
  return result;
}

export async function refreshAgentQuota(agentId) {
  try {
    const { quota, quotaStale } = await api(`/api/agents/${agentId}/quota?refresh=1`);
    rememberQuota(agentId, quota, !!quotaStale);
  } catch {
    const known = store.get().config?.agents?.find((agent) => agent.id === agentId)?.quota;
    if (known) rememberQuota(agentId, known, true);
  }
}

export async function switchModel(chatId, target) {
  try {
    const updated = await api(`/api/chats/${chatId}`, { method: 'PATCH', body: { target } });
    const chat = store.get().chat;
    if (chat?.id === chatId) store.set({ chat: { ...chat, ...updated } });
    loadChats();
  } catch (e) { toast(e.message); }
}

// --- background tasks ---
function showTasks(id, tasks) {
  store.set((s) => ({
    chat: s.chat?.id === id ? { ...s.chat, tasks } : s.chat, chats: s.chats.map((c) => (c.id === id ? { ...c, tasks } : c)),
  }));
}
// Between replies nothing streams, so the list of chats tells how a task ended and that the agent went on.
function watchTasks(before, chats, open) {
  for (const chat of chats) {
    const old = before.find((c) => c.id === chat.id);
    if (!recentTask(old?.tasks) && !recentTask(chat.tasks)) continue;
    if (store.get().live[chat.id]?.running) continue; // followed already
    const shown = open?.id === chat.id && !open.loading;
    if (chat.running) {
      if (shown) openChat(chat.id);
      else followOther(chat.id);
      continue;
    }
    if (shown && chat.updated_at !== open.updated_at) openChat(chat.id);
    for (const task of chat.tasks) {
      if (task.state !== 'running' && old?.tasks?.some((t) => t.id === task.id && t.state === 'running')) notifyTask(chat.id, task);
    }
  }
}
async function followOther(id) {
  setLive(id, { running: true, parts: [], following: true });
  try { follow(id, await api(`/api/chats/${id}/events`, { raw: true })); }
  catch { setLive(id, { running: false, following: false }); }
}
// Called often: asks the server only while a task runs, or just ended.
export function pollTasks() {
  const { chat, chats, live } = store.get();
  if (chat?.temporary && !chat.loading && recentTask(chat.tasks) && !live[chat.id]?.running) openChat(chat.id);
  if (chats.some((c) => recentTask(c.tasks))) loadChats();
}
function notifyTask(id, task) {
  const prefs = store.get().chatPrefs || {};
  const failed = task.state === 'failed' || task.state === 'lost';
  if (task.state === 'stopped' || (failed ? !prefs.notifyFail : !prefs.notifyFinish)) return;
  const ended = { completed: 'finished', failed: 'failed', lost: 'was interrupted' }[task.state];
  notify(`A background task ${ended}`, `${task.name} · ${chatTitle(id)}`, id);
  if (prefs.inApp && !document.hidden && elsewhere(id)) toast(`A background task in ${chatTitle(id)} ${ended}.`, { action: 'Open', onAction: () => navigate(`#/c/${id}`) });
}

export async function updateChat(id, patch, done) {
  try {
    const updated = await api(`/api/chats/${id}`, { method: 'PATCH', body: patch });
    const chat = store.get().chat;
    if (chat?.id === id) store.set({ chat: { ...chat, ...updated } });
    await loadChats();
    if (done) toast(done);
    return updated;
  } catch (e) { toast(e.message); return null; }
}

export const renameChat = (id, title) => updateChat(id, { title });
export const pinChat = (id, pinned) => updateChat(id, { pinned }, pinned ? 'Pinned.' : 'Unpinned.');
export const archiveChat = (id, archived) => updateChat(id, { archived }, archived ? 'Archived. Find it under Archived in the sidebar.' : 'Moved back to your chats.');
export const moveToProject = (id, projectId) => updateChat(id, { project_id: projectId || '' }, projectId ? 'Moved to the project.' : 'Removed from the project.');

// A copy of the chat with another agent, which gets the messages as a record with the first one sent there.
export function continueWith(chat) {
  openPicker({ value: chatTarget(chat), chat: { kind: 'agent' }, onPick: (target) => {
    const name = describeTarget(target)?.name || 'this agent';
    confirm({ title: `Continue with ${name}?`, action: 'Continue',
      body: `This opens a copy of the chat. Your first message there also sends ${name} the text of this conversation, which goes to the company or server that runs its model. Attached files and tool output aren’t sent. This chat stays as it is.`,
      onConfirm: async () => {
        try {
          const copy = await api(`/api/chats/${chat.id}/clone`, { method: 'POST', body: { target } });
          await loadChats();
          navigate(`#/c/${copy.id}`);
        } catch (e) { toast(e.message); }
      } });
  } });
}

// A new chat with the agent or model you pick, and this text in the message box. It isn’t sent: you read it first.
export function startWith(text, chat) {
  openPicker({ value: chatTarget(chat), onPick: (target) => {
    const { draftText } = store.get();
    store.set({ draftText: draftText?.trim() ? `${draftText.trimEnd()}\n\n${text}` : text });
    newChat(target);
  } });
}

export async function cloneChat(id) {
  try {
    const copy = await api(`/api/chats/${id}/clone`, { method: 'POST' });
    await loadChats();
    navigate(`#/c/${copy.id}`);
    toast('Cloned. The copy starts a new agent session when you send.');
  } catch (e) { toast(e.message); }
}

export async function deleteChat(id) {
  try {
    await api(`/api/chats/${id}`, { method: 'DELETE' });
    drafts.set(id, '');
    if (store.get().route.id === id) navigate('#/');
    await loadChats();
    toast('Chat deleted.');
  } catch (e) { toast(e.message); }
}

// Markdown or JSON of the thread on screen, downloaded by the browser.
export async function exportChat(id, format) {
  try {
    const open = store.get().chat;
    const chat = open?.id === id && !open.loading && !open.earlier ? open : await api(`/api/chats/${id}`); // all of it
    const name = (chat.title || 'chat').replace(/[^\w\- ]+/g, '').trim().slice(0, 60) || 'chat';
    if (format === 'json') {
      saveFile(`${name}.json`, JSON.stringify({ title: chat.title, kind: chat.kind, target: chat.target, cwd: chat.cwd, created_at: chat.created_at,
        messages: chat.messages.filter((m) => m.role !== 'note').map(({ role, content, parts, meta, created_at }) => ({ role, content, parts, meta, created_at })) }, null, 2), 'application/json');
      return;
    }
    const who = describeTarget(chatTarget(chat))?.name || chat.target;
    const lines = [`# ${chat.title || 'Chat'}`, '', `_${who} · ${new Date(chat.created_at * 1000).toLocaleString()}_`, ''];
    for (const m of chat.messages) {
      if (m.role === 'note') continue;
      lines.push(m.role === 'user' ? '## You' : `## ${m.meta?.agent || who}`, '');
      for (const f of m.meta?.files || []) lines.push(`- Attached: ${f.name}`);
      lines.push(m.content || '', '');
      for (const p of (m.parts || []).filter((x) => x.type === 'user')) {
        lines.push(`**You, while it worked:** ${[p.text, ...p.files.map((f) => `(attached: ${f.name})`)].filter(Boolean).join(' ')}`, '');
      }
    }
    saveFile(`${name}.md`, lines.join('\n'), 'text/markdown');
  } catch (e) { toast(e.message); }
}

// --- side questions ---
const setAside = (id, aside) => store.set((s) => ({ asides: { ...s.asides, [id]: aside } }));
export const closeAside = (id) => setAside(id, null);

// Ask about the chat without adding to it. The answer shows above the message box until you close it.
export async function askAside(id, question) {
  const aside = { question };
  setAside(id, aside);
  const show = (result) => { if (store.get().asides[id] === aside) setAside(id, { ...aside, ...result }); };
  try { show({ answer: (await api(`/api/chats/${id}/aside`, { method: 'POST', body: { text: question } })).answer || 'No answer.' }); }
  catch (e) { show({ error: e.message }); }
}

// --- projects ---
export async function saveProject(id, fields) {
  try {
    const project = await api(id ? `/api/projects/${id}` : '/api/projects', { method: id ? 'PATCH' : 'POST', body: fields });
    await loadProjects();
    toast(id ? 'Project saved.' : `Created ${project.name}.`);
    return project;
  } catch (e) { toast(e.message); return null; }
}

export async function deleteProject(id) {
  try {
    await api(`/api/projects/${id}`, { method: 'DELETE' });
    await Promise.all([loadProjects(), loadChats()]);
    toast('Project deleted. Its chats are kept.');
  } catch (e) { toast(e.message); }
}

// --- overlays and layout ---
export const openPalette = () => store.set({ overlay: { type: 'palette' } });
export const openPicker = (options = {}) => store.set({ overlay: { type: 'picker', ...options } });
export function toggleSidebar() {
  if (innerWidth <= 1024) { store.set((s) => ({ drawer: !s.drawer })); return; }
  const next = store.get().sidebar === 'open' ? 'rail' : 'open';
  local.set('sidebar', next);
  store.set({ sidebar: next });
}
export function toggleInspector(tab) {
  store.set((s) => ({ inspector: s.inspector === tab ? null : tab }));
}

// --- telling you when a reply needs you, finishes or fails while you look elsewhere ---
function notify(title, body, id) {
  if (!document.hidden || !('Notification' in window) || Notification.permission !== 'granted') return;
  try {
    const n = new Notification(title, { body, tag: id, icon: logoUrl(store.get().prefs) });
    n.onclick = () => { window.focus(); navigate(`#/c/${id}`); n.close(); };
  } catch { /* not shown */ }
}
function chatTitle(id) { return store.get().chats.find((c) => c.id === id)?.title || 'A chat'; }
function elsewhere(id) { return document.hidden || store.get().chat?.id !== id; }
function notifyWaiting(id) {
  const prefs = store.get().chatPrefs || {};
  if (!prefs.notifyWaiting) return;
  notify('Waiting for you', `${chatTitle(id)} needs your answer.`, id);
  if (prefs.inApp && !document.hidden && store.get().chat?.id !== id) toast(`${chatTitle(id)} is waiting for you.`, { flag: 'wait', action: 'Open', onAction: () => navigate(`#/c/${id}`) });
}
function notifyDone(id, live) {
  // The saved reply has the error: by now it is gone from live, so that the page doesn't show it twice.
  live = { ...live, error: live.error || live.lastReply?.meta?.error };
  const prefs = store.get().chatPrefs || {};
  const failed = !!live.error;
  if (!failed && !live.running && live.lastReply?.meta?.asks) {
    if (!prefs.notifyWaiting) return;
    notify('Waiting for you', `${chatTitle(id)} asked you a question.`, id);
    if (prefs.inApp && !document.hidden && elsewhere(id)) toast(`${chatTitle(id)} asked you a question.`, { flag: 'question', action: 'Open', onAction: () => navigate(`#/c/${id}`) });
    return;
  }
  if (failed ? !prefs.notifyFail : !prefs.notifyFinish) return;
  notify(failed ? 'A reply failed' : 'Reply finished', chatTitle(id), id);
  if (prefs.inApp && !document.hidden && elsewhere(id)) toast(failed ? `The reply in ${chatTitle(id)} failed.` : `${chatTitle(id)} has a reply.`, { action: 'Open', onAction: () => navigate(`#/c/${id}`) });
}
