(function () {
  'use strict';
  const { $, api, toast } = ft;
  const chapters = [...document.querySelectorAll('.chapter')];
  if (!chapters.length) return;
  const links = [...document.querySelectorAll('.index a')];

  function show() {
    const at = Math.max(0, chapters.findIndex((c) => '#' + c.id === location.hash));
    // without a chapter in the address, continue at the first one that is not done
    const open = location.hash ? at : Math.max(0, chapters.findIndex((c) => !document.querySelector(`[data-done="${c.id.slice(5)}"]`).checked));
    chapters.forEach((c, i) => { c.hidden = i !== open; });
    links.forEach((a) => a.setAttribute('aria-current', a.hash === '#' + chapters[open].id ? 'page' : 'false'));
    chapters[open].querySelector('[data-prev]').disabled = open === 0;
    return open;
  }
  const go = (i) => { if (chapters[i]) { location.hash = chapters[i].id; window.scrollTo(0, 0); } };

  chapters.forEach((c, i) => {
    c.querySelector('[data-prev]').addEventListener('click', () => go(i - 1));
    c.querySelector('[data-next]').addEventListener('click', async () => {
      const id = c.id.slice(5);
      try {
        await api('POST', `/ui/notes/${id}/done`, { done: true });
        document.querySelector(`[data-done="${id}"]`).checked = true;
        if (i + 1 < chapters.length) go(i + 1); else toast('That was the last chapter.');
      } catch (e) { toast(e.message, true); }
    });
  });
  $('#index-search').addEventListener('input', (e) => {
    const term = e.target.value.trim().toLowerCase();
    links.forEach((a) => { a.parentElement.hidden = !!term && !a.textContent.toLowerCase().includes(term); });
  });
  window.addEventListener('hashchange', show);
  show();
})();
