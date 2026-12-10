(function () {
  'use strict';
  const tabs = [...document.querySelectorAll('.ws-tab')];
  if (!tabs.length) return;
  const names = tabs.map((t) => t.dataset.tab);
  function show(name, push) {
    tabs.forEach((t) => t.setAttribute('aria-current', t.dataset.tab === name ? 'page' : 'false'));
    document.querySelectorAll('.ws-panel').forEach((p) => { p.hidden = p.dataset.panel !== name; });
    if (push) history.replaceState(null, '', '#' + name);
  }
  tabs.forEach((t) => t.addEventListener('click', () => show(t.dataset.tab, true)));
  // links such as #read or #note-3 open the tab that holds them
  function fromHash() {
    const hash = location.hash.slice(1);
    const target = hash && document.getElementById(hash);
    const panel = target && target.closest('.ws-panel');
    const fallback = document.querySelector('[data-panel=questions] .qcell') ? 'questions' : 'manage';
    show(names.includes(hash) ? hash : (panel ? panel.dataset.panel : fallback), false);
    if (panel) target.scrollIntoView();
  }
  window.addEventListener('hashchange', fromHash);
  fromHash();
})();
