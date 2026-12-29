// Background tasks: commands an agent left running. A line for each above the message box, and its latest output.
import { html, useState, useEffect, api, cx, copyText, secs, store } from './lib.js';
import { Icon } from './icons.js';
import { Dialog } from './ui.js';

const LABELS = { completed: 'Finished', failed: 'Failed', stopped: 'Stopped', lost: 'Interrupted' };
const LOST = 'The agent or this page restarted while it ran, so its result may be lost.';

// A task that just ended often makes the agent go on, so its chat stays worth watching for a moment.
export const recentTask = (tasks) => (tasks || []).some((t) => t.state === 'running' || Date.now() / 1000 - t.ended_at < 20);

function Elapsed({ task }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (task.state !== 'running') return undefined;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [task.state]);
  const seconds = Math.max((task.ended_at || now / 1000) - task.started_at, 0);
  return html`<span class="meta">${seconds < 60 ? `${Math.floor(seconds)} s` : seconds < 3600 ? secs(Math.floor(seconds)) : `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m`}</span>`;
}

function State({ task }) {
  if (task.state === 'running') return html`<span class="st run" role="img" aria-label="Running"></span>`;
  return html`<span class=${cx('task-state', task.state)}>${LABELS[task.state]}</span>`;
}

export function TaskStrip({ chat }) {
  const [open, setOpen] = useState(null);
  const tasks = chat.tasks || [];
  if (!tasks.length) return null;
  const shown = tasks.find((t) => t.id === open);
  return html`<div class="tasks" role="list" aria-label="Background tasks">
    ${tasks.map((t) => html`<div class="task" role="listitem" key=${t.id}>
      <${State} task=${t} />
      <span class="task-name" title=${t.name}>${t.name}</span>
      <${Elapsed} task=${t} />
      <button class="btn btn-g btn-sm" aria-label=${`Output of ${t.name}`} onClick=${() => setOpen(t.id)}>Output</button>
      ${t.state === 'lost' && html`<span class="task-note">${LOST}</span>`}
    </div>`)}
    ${shown && html`<${TaskOutput} chat=${chat} task=${shown} onClose=${() => setOpen(null)} />`}
  </div>`;
}

function TaskOutput({ chat, task, onClose }) {
  const [output, setOutput] = useState(undefined);
  const [problem, setProblem] = useState('');
  useEffect(() => {
    let gone = false;
    let timer;
    const load = async () => {
      try {
        const body = await api(`/api/chats/${chat.id}/tasks/${encodeURIComponent(task.id)}/output`);
        if (gone) return;
        setOutput(body.output);
        setProblem('');
      } catch (e) { if (!gone) setProblem(e.message); }
      if (!gone && task.state === 'running') timer = setTimeout(load, 2000);
    };
    load();
    return () => { gone = true; clearTimeout(timer); };
  }, [task.id, task.state]);
  const agent = (store.get().config?.agents || []).find((a) => a.id === chat.target)?.name || 'The agent';
  const none = task.state === 'running' ? `No output yet, or ${agent} keeps it where this page can’t read it.` : `There is no output that this page can read.`;
  return html`<${Dialog} onClose=${onClose} label=${`Output of ${task.name}`} width=${860} class="lightbox">
    <div class="lb-head"><${State} task=${task} /><span class="g">${task.name}</span><${Elapsed} task=${task} />
      ${output && html`<button class="btn btn-g btn-sm" onClick=${() => copyText(output)}><${Icon} name="copy" size=${14} />Copy</button>`}
      <button class="ib" aria-label="Close" onClick=${onClose} data-autofocus><${Icon} name="close" /></button></div>
    <div class="task-output" tabindex="0">${problem ? html`<p>${problem}</p>` : output === undefined ? html`<p>Loading…</p>` : output ? html`<pre>${output}</pre>` : html`<p>${none}</p>`}</div>
  <//>`;
}
