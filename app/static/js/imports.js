(function () {
  'use strict';
  const { $, api, toast, h } = ft;
  const box = $('#import-list');
  if (!box) return;
  const examId = box.dataset.exam;
  const limit = Number(box.dataset.limit || 50);
  const LABEL = { queued: 'waiting', running: 'running', done: 'done', failed: 'failed' };
  const wasActive = new Set();
  let timer = null, newQuestions = false;

  const duration = (s) => (s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`);

  function row(j) {
    const active = j.status === 'queued' || j.status === 'running';
    const title = h('b', {}, j.name);
    const head = h('div', { class: 'row between' },
      h('span', {}, title, examId ? null : h('span', { class: 'muted small' }, ' · ', h('a', { href: `${ft.BASE}/exams/${j.exam_id}` }, j.exam_title))),
      h('span', { class: `pill job-${j.status}` }, LABEL[j.status] || j.status));
    const parts = [head];
    if (active) {
      const known = j.steps > 0;
      const bar = h('div', { class: 'bar' + (known || j.status === 'queued' ? '' : ' busy'), role: 'progressbar', 'aria-label': `Import of ${j.name}` }, h('i', {}));
      if (known) bar.firstChild.style.width = Math.round(100 * j.step / j.steps) + '%';
      parts.push(bar, h('p', { class: 'small muted' }, `${j.stage}${known ? ` (${j.step} of ${j.steps})` : ''}` + (j.status === 'running' ? ` · ${duration(j.seconds)}` : '')));
    } else {
      const bits = [];
      if (j.status === 'done' && j.kind === 'notes') {
        bits.push(`${j.added} study note(s) written`, `took ${duration(j.seconds)}`);
        parts.push(h('p', {}, h('a', { href: `${ft.BASE}/exams/${j.exam_id}/notes` }, 'Read the notes')));
      } else if (j.status === 'done') {
        bits.push(`${j.added} question(s) added`);
        if (j.images) bits.push(`${j.images} picture(s)`);
        if (j.duplicates) bits.push(`${j.duplicates} duplicate(s) skipped`);
        bits.push(`took ${duration(j.seconds)}`);
      }
      if (bits.length) parts.push(h('p', { class: 'small muted' }, bits.join(' · ')));
      if (j.error) parts.push(h('p', { class: j.status === 'failed' ? 'small job-error' : 'small muted' }, j.error));
    }
    return h('li', { class: 'job' }, parts);
  }

  async function refresh() {
    clearTimeout(timer);
    try {
      const r = await api('GET', '/ui/imports' + (examId ? `?exam_id=${examId}` : ''));
      const jobs = r.jobs.slice(0, limit);
      let running = false;
      jobs.forEach((j) => {
        if (j.status === 'queued' || j.status === 'running') { running = true; wasActive.add(j.id); }
        else if (wasActive.delete(j.id)) {
          if (j.kind === 'notes') { if (document.getElementById('make-notes') && j.status === 'done') location.reload(); }
          else if (j.added) newQuestions = true;
        }
      });
      box.replaceChildren();
      if (!jobs.length) box.append(h('p', { class: 'muted small' }, 'No imports yet.'));
      else box.append(h('ul', { class: 'plain jobs' }, jobs.map(row)));
      if (examId && newQuestions && !running) {
        box.append(h('p', {}, h('button', { class: 'btn', type: 'button', onclick: () => location.reload() }, 'Show the new questions')));
      }
      ft.watchImports();
      if (running) timer = setTimeout(refresh, 1500);
    } catch (e) { timer = setTimeout(refresh, 5000); }
  }

  const clear = $('#clear-imports');
  if (clear) {
    clear.addEventListener('click', async () => {
      try { await api('DELETE', '/ui/imports/finished'); refresh(); } catch (e) { toast(e.message, true); }
    });
  }
  ft.refreshImports = refresh;
  window.addEventListener('beforeunload', () => clearTimeout(timer));
  refresh();
})();
