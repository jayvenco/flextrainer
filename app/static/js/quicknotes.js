(function () {
  'use strict';
  const { $, api, toast, h } = ft;
  const root = $('#quicknotes');
  if (!root) return;
  const exam = root.dataset.exam, draftKey = 'ft-note-draft-' + exam;
  const text = h('textarea', { rows: '4', maxlength: '5000', placeholder: 'Write a note for this exam… (Ctrl+Enter saves)', 'aria-label': 'New note' });
  const list = h('ul', { class: 'plain qn-list' });
  const count = h('span', { class: 'count' }, '0');
  const panel = h('div', { class: 'qn-panel card', id: 'qn-panel', hidden: true, role: 'dialog', 'aria-label': 'My notes' },
    h('div', { class: 'row between' }, h('b', {}, 'My notes'), h('button', { class: 'btn ghost sm', type: 'button', onclick: () => toggle(false) }, 'Close')),
    text, h('button', { class: 'btn sm', type: 'button', onclick: save }, 'Save note'), list);
  const fab = h('button', { class: 'btn qn-fab', type: 'button', 'aria-expanded': 'false', onclick: () => toggle(panel.hidden) }, '✎ Notes ', count);
  root.append(panel, fab);
  text.value = localStorage.getItem(draftKey) || '';
  text.addEventListener('input', () => localStorage.setItem(draftKey, text.value));

  // what is on screen: the chapter being read or the question being practised
  const context = () => {
    const chapter = document.querySelector('.chapter:not([hidden])');
    const el = chapter ? chapter.dataset.title : ($('#qtext') && $('#qtext').textContent);
    return (el || '').slice(0, 300);
  };
  function toggle(open) {
    panel.hidden = !open; fab.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) text.focus(); else fab.focus();
  }
  function item(n) {
    const li = h('li', {}, h('div', { class: 'qn-text' }, n.text), h('div', { class: 'small muted' }, n.date + (n.context ? ' · ' + n.context : '')),
      h('button', { class: 'linklike small', type: 'button', onclick: async () => {
        if (!confirm('Delete this note?')) return;
        try { await api('DELETE', '/ui/quicknotes/' + n.id); li.remove(); count.textContent = list.children.length; } catch (e) { toast(e.message, true); }
      } }, 'Delete'));
    return li;
  }
  async function save() {
    if (!text.value.trim()) return toast('Write something first.', true);
    try {
      const n = await api('POST', `/ui/exams/${exam}/quicknotes`, { text: text.value, context: context() });
      list.prepend(item(n)); count.textContent = list.children.length; text.value = ''; localStorage.removeItem(draftKey); toast('Note saved.');
    } catch (e) { toast(e.message, true); }
  }
  panel.addEventListener('keydown', (e) => {
    e.stopPropagation(); // keys typed here must not answer the question underneath
    if (e.key === 'Escape') toggle(false);
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); save(); }
  });
  fab.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') e.stopPropagation(); });
  api('GET', `/ui/exams/${exam}/quicknotes`).then((r) => { list.replaceChildren(...r.notes.map(item)); count.textContent = r.notes.length; }).catch(() => {});
})();
