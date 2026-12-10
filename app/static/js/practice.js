(function () {
  'use strict';
  const { $, api, toast, h } = ft;
  const root = $('#practice'); const sid = root.dataset.session; const examId = root.dataset.exam;
  const stage = $('#stage'); const L = 'ABCDEFGH';
  let lastFb = null, answered = 0, reviewing = false, state = null, cur = null, selected = new Set(), phase = 'answer', busy = false, gpt = false;

  const pics = (q) => (q.images || []).length
    ? h('div', { class: 'qimgs' }, q.images.map((id) => h('a', { href: `${ft.BASE}/ui/images/${id}`, target: '_blank', rel: 'noopener' },
      h('img', { class: 'qimg', src: `${ft.BASE}/ui/images/${id}`, alt: 'Picture that belongs to the question', loading: 'lazy' }))))
    : document.createDocumentFragment();

  // Stopwatch: the owner starts and pauses it; the elapsed time is saved with the session (also when leaving).
  const timer = { init: false, seconds: 0, startedAt: 0, running: false, tick: null, saved: -1 };
  const elapsed = () => timer.seconds + (timer.running ? Math.floor((Date.now() - timer.startedAt) / 1000) : 0);
  const fmt = (s) => { const m = Math.floor(s / 60) % 60, hr = Math.floor(s / 3600), sec = String(s % 60).padStart(2, '0'); return hr ? `${hr}:${String(m).padStart(2, '0')}:${sec}` : `${m}:${sec}`; };
  function paintTimer() {
    $('#timer-out').textContent = fmt(elapsed());
    const b = $('#timer-btn'); b.textContent = timer.running ? 'Pause (T)' : (timer.seconds ? 'Resume (T)' : 'Start (T)');
    b.setAttribute('aria-pressed', timer.running ? 'true' : 'false');
  }
  function saveTimer(beacon) {
    const s = elapsed(); if (s === timer.saved) return; timer.saved = s;
    const url = `${ft.BASE}/ui/sessions/${sid}/timer`, body = JSON.stringify({ seconds: s });
    if (beacon && navigator.sendBeacon) navigator.sendBeacon(url, new Blob([body], { type: 'application/json' }));
    else api('POST', `/ui/sessions/${sid}/timer`, { seconds: s }).catch(() => {});
  }
  function startTimer() {
    if (timer.running) return; timer.running = true; timer.startedAt = Date.now();
    timer.tick = setInterval(() => { paintTimer(); if (elapsed() % 15 === 0) saveTimer(false); }, 1000); paintTimer();
  }
  function stopTimer() {
    if (!timer.running) return;
    timer.seconds = elapsed(); timer.running = false; clearInterval(timer.tick); paintTimer(); saveTimer(false);
  }
  const toggleTimer = () => (timer.running ? stopTimer() : startTimer());
  $('#timer-btn').addEventListener('click', toggleTimer);
  window.addEventListener('pagehide', () => saveTimer(true));
  document.addEventListener('visibilitychange', () => { if (document.hidden) saveTimer(true); });

  // Bookmark and language. Elements with data-tr can be swapped for their Dutch translation.
  let lang = localStorage.getItem('ft-lang') === 'nl' && $('[data-lang]') ? 'nl' : 'orig';
  const translations = new Map();
  const tr = (name, text, extra) => h('span', { 'data-tr': name, ...extra }, text);
  function paintTools() {
    const m = $('#mark-btn'); const marked = !!(cur && cur.bookmarked);
    m.setAttribute('aria-pressed', marked ? 'true' : 'false'); m.textContent = marked ? '🔖 Bookmarked (M)' : '🔖 Bookmark (M)';
    document.querySelectorAll('[data-lang]').forEach((b) => b.setAttribute('aria-pressed', b.dataset.lang === lang ? 'true' : 'false'));
  }
  async function toggleMark() {
    if (!cur) return;
    const q = cur;
    try { q.bookmarked = (await api('POST', `/ui/questions/${q.id}/mark`, { bookmarked: !q.bookmarked })).bookmarked; paintTools(); }
    catch (e) { toast(e.message, true); }
  }
  async function applyLang() {
    paintTools();
    const els = () => stage.querySelectorAll('[data-tr]');
    if (lang !== 'nl') { els().forEach((el) => { if (el.dataset.orig !== undefined) el.textContent = el.dataset.orig; }); return; }
    if (!cur) return;
    const qid = cur.id, answered_ = phase !== 'answer';
    const key = `${qid}:${answered_}`;
    try {
      if (!translations.has(key)) translations.set(key, api('POST', `/ui/questions/${qid}/translate`, { session_id: answered_ ? Number(sid) : null }));
      const t = await translations.get(key);
      if (!cur || cur.id !== qid || lang !== 'nl') return;
      els().forEach((el) => {
        const name = el.dataset.tr;
        const value = name === 'option' ? (t.options || [])[el.dataset.i] : name === 'wrong' ? (t.wrong || {})[el.dataset.letter] : t[name];
        if (!value) return;
        if (el.dataset.orig === undefined) el.dataset.orig = el.textContent;
        el.textContent = value;
      });
    } catch (e) { translations.delete(key); lang = 'orig'; paintTools(); toast(e.message, true); }
  }
  function setLang(value) { lang = value; localStorage.setItem('ft-lang', value); applyLang(); }
  document.querySelectorAll('[data-lang]').forEach((b) => b.addEventListener('click', () => setLang(b.dataset.lang)));
  $('#mark-btn').addEventListener('click', toggleMark);

  const setProgress = (done, total) => {
    const pct = total ? Math.round(100 * done / total) : 0;
    $('#pbar i').style.width = pct + '%'; $('#pbar').setAttribute('aria-valuenow', pct);
    $('#pcount').textContent = `${done} / ${total} answered`; answered = done;
  };

  async function load() {
    state = await api('GET', '/ui/sessions/' + sid); gpt = state.gpt;
    if (!timer.init) {
      timer.init = true; timer.seconds = state.timer_seconds; timer.saved = state.timer_seconds; paintTimer();
      if (state.mode === 'exam' && !state.finished) startTimer(); // a simulation runs against the clock
    }
    setProgress(state.answered, state.total);
    const q = await api('GET', `/ui/sessions/${sid}/question`);
    if (q.done) return showSummary();
    cur = q.question; selected = new Set(); phase = 'answer'; reviewing = false; lastFb = null;
    render(q.index, q.total);
  }

  function render(index, total) {
    stage.replaceChildren();
    stage.append(h('p', { class: 'small muted' }, `Question ${index} of ${total}`),
      h('p', { class: 'qtext', id: 'qtext' }, tr('text', cur.text)), pics(cur));
    if (cur.qtype === 'mc') {
      if (cur.multi) stage.append(h('p', { class: 'hint' }, 'Select all that apply.'));
      const list = h('ul', { class: 'optlist', role: 'group', 'aria-labelledby': 'qtext' });
      cur.options.forEach((o, i) => {
        list.append(h('li', {}, h('button', { class: 'opt', type: 'button', 'aria-pressed': 'false', 'data-i': i, onclick: () => toggle(i) },
          h('span', { class: 'k' }, L[i]), tr('option', o, { 'data-i': i }), h('span', { class: 'mark' }))));
      });
      stage.append(list);
      stage.append(h('div', { class: 'row', id: 'actions' },
        h('button', { class: 'btn', id: 'submit', type: 'button', disabled: true, onclick: submit }, 'Submit'),
        h('button', { class: 'btn ghost', type: 'button', onclick: skip }, 'Skip'), stopBtn(), prevBtn()));
    } else {
      stage.append(h('div', { class: 'row', id: 'actions' },
        h('button', { class: 'btn', id: 'reveal', type: 'button', onclick: reveal }, 'Reveal answer (R)'),
        h('button', { class: 'btn ghost', type: 'button', onclick: skip }, 'Skip'), stopBtn(), prevBtn()));
    }
    stage.append(h('div', { id: 'feedback', class: 'feedback', 'aria-live': 'polite' }));
    const first = stage.querySelector('.opt, #reveal'); if (first) first.focus({ preventScroll: true });
    applyLang();
  }

  const stopBtn = () => h('a', { class: 'btn ghost', href: ft.BASE + '/exams/' + examId, title: 'Leave the session; you can resume it later' }, 'Stop');

  // Previous question: a read-only look at what was already answered (progress is not changed).
  // While the feedback of the just-answered question is showing, that one is the last history item.
  const histPos = () => (phase === 'answer' ? answered : answered - 1) - 1;
  function prevBtn() {
    const pos = histPos();
    return pos >= 0 ? h('button', { class: 'btn ghost', id: 'prev', type: 'button', onclick: () => review(pos) }, '← Previous (P)') : document.createDocumentFragment();
  }

  async function review(n) {
    if (busy) return;
    busy = true;
    try {
      const d = await api('GET', `/ui/sessions/${sid}/history/${n}`);
      const q = d.question, f = d.feedback; reviewing = true; phase = 'review'; cur = q; cur.reviewIndex = n;
      stage.replaceChildren(h('p', { class: 'small muted' }, `Reviewing question ${d.index} of ${d.count} answered`),
        h('p', { class: 'qtext', id: 'qtext' }, tr('text', q.text)), pics(q));
      if (q.qtype === 'mc') {
        const list = h('ul', { class: 'optlist', role: 'group', 'aria-labelledby': 'qtext' });
        q.options.forEach((o, i) => {
          const right = f.correct_indexes.includes(i), picked = f.chosen.includes(i);
          const b = h('button', { class: 'opt' + (right ? ' is-right' : '') + (f.correct !== null && picked && !right ? ' is-wrong' : ''), type: 'button', disabled: true },
            h('span', { class: 'k' }, L[i]), tr('option', o, { 'data-i': i }), h('span', { class: 'mark' }, right ? '✔' : (picked && f.correct !== null ? '✘' : (picked ? '•' : ''))));
          list.append(h('li', {}, b));
        });
        stage.append(list);
      } else if (f.answer) stage.append(h('div', { class: 'open-answer' }, f.answer));
      const fb = h('div', { id: 'feedback', class: 'feedback' });
      fb.append(d.skipped ? h('div', { class: 'verdict neutral', role: 'status' }, 'Skipped') : verdict(f));
      if (f.explanation) fb.append(h('p', {}, h('b', {}, 'Explanation: '), tr('explanation', f.explanation)));
      fb.append(h('div', { id: 'ai' })); if (f.own_note) fb.append(h('p', {}, h('b', {}, 'My note: '), f.own_note));
      stage.append(fb); renderAi(f.ai, f.disputed);
      stage.append(h('div', { class: 'row', id: 'actions' },
        n > 0 ? h('button', { class: 'btn ghost', id: 'prev', type: 'button', onclick: () => review(n - 1) }, '← Previous (P)') : null,
        h('button', { class: 'btn', id: 'next', type: 'button', onclick: reviewNext },
          n + 1 < d.count ? 'Next (Enter)' : 'Continue (Enter)')));
      $('#next').focus(); applyLang();
    } catch (e) { toast(e.message, true); } finally { busy = false; }
  }
  function reviewNext() {
    const n = cur.reviewIndex + 1;
    // the question whose feedback was open before reviewing is the last history item: go back to it via load()
    if (n < answered) review(n); else load().catch((e) => toast(e.message, true));
  }

  function toggle(i) {
    if (phase !== 'answer') return;
    if (cur.multi) { selected.has(i) ? selected.delete(i) : selected.add(i); }
    else { selected = new Set([i]); }
    document.querySelectorAll('.opt').forEach((b) => b.setAttribute('aria-pressed', selected.has(Number(b.dataset.i)) ? 'true' : 'false'));
    $('#submit').disabled = selected.size === 0;
  }

  const wrap = async (fn) => { if (busy) return; busy = true; try { await fn(); } catch (e) { toast(e.message, true); } finally { busy = false; } };

  function submit() {
    if (!selected.size) return;
    wrap(async () => {
      const btn = $('#submit'); btn.disabled = true; if (!cur.has_key && gpt) btn.textContent = 'Asking ChatGPT…';
      const r = await api('POST', `/ui/sessions/${sid}/answer`, { question_id: cur.id, chosen: [...selected].sort() });
      phase = 'feedback'; setProgress(r.progress.answered, r.progress.total); showFeedback(r);
      if (r.needs_check && gpt) check();
    });
  }

  function verdict(r) {
    if (r.correct === true) return h('div', { class: 'verdict ok', role: 'status' }, '✔ Correct');
    if (r.correct === false) return h('div', { class: 'verdict bad', role: 'status' }, '✘ Wrong');
    return h('div', { class: 'verdict neutral', role: 'status' }, 'No answer key for this question' + (gpt ? ' (ChatGPT could not provide one).' : '. Add a ChatGPT key in Settings to get one.'));
  }

  function showFeedback(r) {
    lastFb = r;
    document.querySelectorAll('.opt').forEach((b) => {
      const i = Number(b.dataset.i); b.disabled = true;
      const right = r.correct_indexes.includes(i), picked = r.chosen.includes(i);
      b.classList.toggle('is-right', right); b.classList.toggle('is-wrong', r.correct !== null && picked && !right);
      b.querySelector('.mark').textContent = right ? '✔' : (picked && r.correct !== null ? '✘' : (picked ? '•' : ''));
    });
    const fb = $('#feedback'); fb.replaceChildren(verdict(r));
    if (r.key_source === 'chatgpt') fb.append(h('p', { class: 'src' }, 'The answer key comes from ChatGPT (your source had none).'));
    if (r.explanation) fb.append(h('p', {}, h('b', {}, 'Explanation: '), tr('explanation', r.explanation)));
    fb.append(h('div', { id: 'ai' }));
    renderAi(r.ai, r.disputed);
    if (r.own_note) fb.append(h('p', {}, h('b', {}, 'My note: '), r.own_note));
    const act = $('#actions'); act.replaceChildren(h('button', { class: 'btn', id: 'next', type: 'button', onclick: next }, 'Next (Enter)'), prevBtn());
    $('#next').focus(); applyLang();
  }

  // The owner settles a disagreement right here: take ChatGPT's answer, keep the key, or pick the options themselves.
  async function settle(call, ok) {
    try {
      const q = await call();
      toast(ok);
      if (phase === 'review') { const n = cur.reviewIndex; await review(n); return; }
      if (lastFb) {
        const key = q.correct.length ? q.correct : (q.ai_correct || []);
        const picked = lastFb.chosen || [];
        const correct = cur.qtype === 'mc' && key.length ? JSON.stringify([...picked].sort()) === JSON.stringify([...key].sort()) : lastFb.correct;
        lastFb = { ...lastFb, correct, correct_indexes: key, disputed: q.verify_status === 'disputed', key_source: 'file', ai: { ...lastFb.ai, status: q.verify_status } };
        showFeedback(lastFb);
      }
    } catch (e) { toast(e.message, true); }
  }
  function settleControls(box, ai) {
    const qid = cur.id, mc = cur.qtype === 'mc', picks = new Set();
    const row = h('div', { class: 'row settle' });
    if (!mc || ai.correct.length) {
      row.append(h('button', { class: 'btn sm', type: 'button', onclick: () => settle(() => api('POST', `/ui/questions/${qid}/accept-ai`), mc ? 'Answer key updated to ChatGPT’s answer.' : 'Reference answer updated.') },
        mc ? 'Use ChatGPT’s answer (' + ai.correct.map((i) => L[i]).join(', ') + ')' : 'Use ChatGPT’s answer'));
    }
    row.append(h('button', { class: 'btn ghost sm', type: 'button', onclick: () => settle(() => api('POST', `/ui/questions/${qid}/resolve`, {}), 'Kept your answer key.') }, 'Keep my key'));
    box.append(row);
    if (mc) {
      const sel = h('div', { class: 'row settle' }, h('span', { class: 'small muted' }, 'Or set the correct option(s):'));
      cur.options.forEach((_, i) => sel.append(h('button', { class: 'btn ghost sm', type: 'button', 'aria-pressed': 'false', onclick: (e) => {
        picks.has(i) ? picks.delete(i) : picks.add(i); e.currentTarget.setAttribute('aria-pressed', picks.has(i) ? 'true' : 'false');
      } }, L[i])));
      sel.append(h('button', { class: 'btn sm', type: 'button', onclick: () => {
        if (!picks.size) return toast('Pick at least one option.', true);
        settle(() => api('POST', `/ui/questions/${qid}/resolve`, { correct: [...picks].sort() }), 'Answer key saved.');
      } }, 'Save as correct'));
      box.append(sel);
    }
  }

  function renderAi(ai, disputed) {
    const box = $('#ai'); if (!box) return; box.replaceChildren();
    if (ai.status === 'unchecked' || ai.status === 'error') return;
    if (disputed) {
      box.append(h('p', { class: 'verdict neutral' }, '⚠ ChatGPT disagrees with your answer key' + (ai.correct.length ? ': it answers ' + ai.correct.map((i) => L[i]).join(', ') + '.' : '.')));
      settleControls(box, ai);
    }
    else if (ai.status === 'confirmed') box.append(h('p', { class: 'src' }, '✔ Confirmed by ChatGPT'));
    if (ai.note) box.append(h('p', {}, h('b', {}, 'ChatGPT: '), tr('note', ai.note)));
    const why = ai.why || {}, wrong = Object.entries(why.wrong || {});
    if (wrong.length) box.append(h('div', { class: 'why' }, h('b', {}, 'Why the others are wrong'),
      h('ul', { class: 'plain' }, wrong.map(([letter, text]) => h('li', {}, h('b', {}, letter + '. '), tr('wrong', text, { 'data-letter': letter }))))));
    if (why.signal) box.append(h('p', {}, h('b', {}, 'Signal in the question: '), tr('signal', why.signal)));
    if (ai.link) box.append(h('p', { class: 'src' }, 'Suggested reference (verify before relying on it): ', h('a', { href: ai.link, target: '_blank', rel: 'noopener noreferrer nofollow' }, ai.link)));
  }

  async function check() {
    const qid = cur.id; const box = $('#ai'); if (box) box.textContent = 'ChatGPT is checking this question…';
    try {
      const q = await api('POST', `/ui/questions/${qid}/verify`);
      if (cur && cur.id === qid) {
        const ai = { status: q.verify_status, note: q.verify_note, link: q.verify_link, correct: q.ai_correct, why: q.why };
        if (lastFb) lastFb.ai = { ...lastFb.ai, ...ai };
        renderAi(ai, q.verify_status === 'disputed'); translations.delete(`${qid}:true`); applyLang();
      }
    } catch (e) { const b = $('#ai'); if (b) b.textContent = 'ChatGPT check failed: ' + e.message; }
  }

  function skip() {
    wrap(async () => { await api('POST', `/ui/sessions/${sid}/answer`, { question_id: cur.id, skip: true }); await load(); });
  }
  function next() { wrap(load); }

  function reveal() {
    wrap(async () => {
      const btn = $('#reveal'); btn.disabled = true; btn.textContent = 'Loading…';
      const r = await api('POST', `/ui/questions/${cur.id}/reveal`);
      phase = 'self';
      const fb = $('#feedback'); fb.replaceChildren(
        h('div', { class: 'open-answer' }, r.answer || 'No reference answer available.'));
      if (r.explanation) fb.append(h('p', {}, h('b', {}, 'Explanation: '), tr('explanation', r.explanation)));
      fb.append(h('div', { id: 'ai' })); renderAi(r.ai, r.disputed);
      fb.append(h('p', {}, 'Was your answer right?'));
      applyLang();
      $('#actions').replaceChildren(
        h('button', { class: 'btn', type: 'button', onclick: () => self(true) }, 'I was right (Y)'),
        h('button', { class: 'btn ghost', type: 'button', onclick: () => self(false) }, 'I was wrong (N)'));
    });
  }
  function self(ok) {
    if (phase !== 'self') return;
    wrap(async () => {
      const r = await api('POST', `/ui/sessions/${sid}/answer`, { question_id: cur.id, self_correct: ok });
      phase = 'feedback'; setProgress(r.progress.answered, r.progress.total);
      $('#actions').replaceChildren(h('button', { class: 'btn', id: 'next', type: 'button', onclick: next }, 'Next (Enter)'), prevBtn());
      $('#next').focus();
    });
  }

  async function showSummary() {
    stopTimer(); cur = null; $('#timer-row').classList.add('hidden'); $('#tools-row').classList.add('hidden');
    const s = await api('GET', `/ui/sessions/${sid}/summary`);
    s.timer_seconds = Math.max(s.timer_seconds, timer.seconds);
    setProgress(s.total, s.total); stage.classList.add('hidden');
    const box = $('#summary'); box.classList.remove('hidden'); box.replaceChildren(
      h('h1', {}, s.mode === 'exam' ? 'Simulation complete' : 'Session complete'),
      h('p', { class: 'score' }, s.mode === 'exam' ? s.score + '%' : (s.accuracy === null ? '–' : s.accuracy + '%')),
      s.mode === 'exam' ? h('p', { class: 'verdict ' + (s.score >= s.pass_mark ? 'ok' : 'bad') }, (s.score >= s.pass_mark ? '✔ Passed' : '✘ Not passed') + ` (pass mark ${s.pass_mark}%)`) : null,
      h('p', { class: 'muted' }, `${s.correct} correct · ${s.wrong} wrong · ${s.skipped} skipped`),
      s.timer_seconds ? h('p', { class: 'muted' }, `Time: ${fmt(s.timer_seconds)}` + (s.answered ? ` · about ${Math.round(s.timer_seconds / s.answered)} s per question` : '')) : null);
    if (s.wrong_items.length) {
      box.append(h('h2', {}, 'To review'), h('ul', { class: 'plain' }, s.wrong_items.map((w) => h('li', {}, w.text))));
    }
    box.append(h('div', { class: 'row' },
      h('a', { class: 'btn', href: ft.BASE + '/exams/' + examId }, 'Back to exam'),
      s.wrong_items.length ? h('button', { class: 'btn ghost', type: 'button', onclick: again }, 'Practise wrong answers') : null,
      h('a', { class: 'btn ghost', href: ft.BASE + '/' }, 'All exams')));
  }
  async function again() {
    try { const r = await api('POST', `/ui/exams/${examId}/sessions`, { mode: 'wrong', count: null, shuffle: true }); location.href = ft.BASE + '/practice/' + r.id; }
    catch (e) { toast(e.message, true); }
  }

  // keyboard shortcuts
  const keys = $('#keys-dialog');
  $('#show-keys').addEventListener('click', () => keys.showModal());
  $('#keys-close').addEventListener('click', () => keys.close());
  document.addEventListener('keydown', (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || ft.typing(e) || keys.open || !cur) return;
    const k = e.key.toLowerCase();
    if (k === '?') { keys.showModal(); return; }
    if (k === 't') { toggleTimer(); return; }
    if (k === 'm') { toggleMark(); return; }
    if (k === 'l' && $('[data-lang]')) { setLang(lang === 'nl' ? 'orig' : 'nl'); return; }
    if (phase === 'review') {
      if (e.key === 'Enter' || e.key === 'ArrowRight') { e.preventDefault(); reviewNext(); }
      else if ((k === 'p' || e.key === 'ArrowLeft') && cur.reviewIndex > 0) review(cur.reviewIndex - 1);
      return;
    }
    if ((k === 'p' || e.key === 'ArrowLeft') && histPos() >= 0 && phase !== 'self') { review(histPos()); return; }
    if (phase === 'answer' && cur.qtype === 'mc') {
      const n = /^[1-8]$/.test(k) ? Number(k) - 1 : L.toLowerCase().indexOf(k);
      if (k.length === 1 && n >= 0 && n < cur.options.length) { toggle(n); e.preventDefault(); return; }
      if (e.key === 'Enter' && selected.size) { e.preventDefault(); submit(); return; }
    }
    if (phase === 'feedback' && e.key === 'Enter') { e.preventDefault(); next(); return; }
    if (phase === 'answer' && cur.qtype === 'open' && k === 'r') { reveal(); return; }
    if (phase === 'self' && (k === 'y' || k === 'n')) { self(k === 'y'); return; }
    if (phase !== 'feedback' && k === 's') skip();
  });

  load().catch((e) => { stage.replaceChildren(h('p', { class: 'alert bad' }, e.message)); });
})();
