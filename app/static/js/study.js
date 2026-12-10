(function () {
  'use strict';
  const { $, api, toast } = ft;
  const root = $('#study-card'); if (!root) return;
  const id = root.dataset.exam;
  const on = (sel, ev, fn) => document.querySelectorAll(sel).forEach((el) => el.addEventListener(ev, async (e) => {
    if (ev === 'submit') e.preventDefault();
    try { await fn(el, e); } catch (err) { toast(err.message, true); }
  }));

  async function start(body) {
    const r = await api('POST', `/ui/exams/${id}/sessions`, body);
    location.href = ft.BASE + '/practice/' + r.id;
  }
  on('[data-start]', 'click', (el) => {
    const mode = el.dataset.start;
    const count = mode === 'exam' ? $('input[name=sim-count]:checked').value : '';
    return start({ mode, count: count ? Number(count) : null, shuffle: true });
  });
  on('[data-from]', 'click', (el) => start({ mode: 'all', count: null, start_id: Number(el.dataset.from) }));

  on('#learn-form', 'submit', async (_el, e) => {
    e.preventDefault();
    await api('POST', `/ui/exams/${id}/parts`, { parts: $('#parts').value });
    await api('POST', `/ui/exams/${id}/learn`, { url: $('#learn-url').value, chapters: $('#learn-chapters').checked, questions: $('#learn-questions').checked });
    $('#learn-url').value = '';
    toast('Download started. Follow it above.');
    if (ft.refreshImports) ft.refreshImports();
  });

  on('#parts-form', 'submit', async () => {
    await api('POST', `/ui/exams/${id}/parts`, { parts: $('#parts').value });
    toast('Exam parts saved.');
  });

  // cheat sheet
  on('#print', 'click', () => window.print());
  on('[data-save-note]', 'click', async (el) => {
    await api('POST', `/ui/questions/${el.dataset.saveNote}/mark`, { note: $('#note-' + el.dataset.saveNote).value });
    toast('Note saved.');
  });
  on('[data-unmark]', 'click', async (el) => {
    await api('POST', `/ui/questions/${el.dataset.unmark}/mark`, { bookmarked: false });
    el.closest('article').remove();
  });

  // study notes
  on('#make-notes', 'click', async (el) => {
    if (el.dataset.replace === '1' && !confirm('Rewrite the study notes? The current notes are replaced.')) return;
    if ($('#parts')) await api('POST', `/ui/exams/${id}/parts`, { parts: $('#parts').value });
    await api('POST', `/ui/exams/${id}/notes`);
    toast('Writing study notes. This can take a few minutes.');
    if (ft.refreshImports) ft.refreshImports();
  });
  on('[data-done]', 'change', (el) => api('POST', `/ui/notes/${el.dataset.done}/done`, { done: el.checked }));
  on('[data-add-questions]', 'click', async (el) => {
    const r = await api('POST', `/ui/notes/${el.dataset.addQuestions}/add-questions`);
    toast(`${r.added} question(s) added` + (r.duplicates ? `, ${r.duplicates} already there.` : '.'));
  });
})();
