(function () {
  'use strict';
  const { $, api, toast } = ft;
  const reload = () => location.reload();

  const form = $('#material-form');
  if (form) {
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const files = $('#mat-files').files;
      if (!files.length) return toast('Choose at least one file.', true);
      const fd = new FormData();
      for (const f of files) fd.append('files', f);
      const exam = $('#mat-exam') ? $('#mat-exam').value : form.dataset.exam;
      if (exam) fd.append('exam_id', exam);
      const btn = form.querySelector('button[type=submit]');
      btn.disabled = true; btn.textContent = 'Uploading…';
      try {
        const { results } = await api('POST', '/ui/materials', fd);
        const failed = results.filter((r) => r.error);
        if (!failed.length) return reload();
        failed.forEach((r) => toast(`${r.name}: ${r.error}`, true));
        if (failed.length < results.length) setTimeout(reload, 4000);
      } catch (err) { toast(err.message, true); }
      btn.disabled = false; btn.textContent = form.dataset.exam ? 'Upload material' : 'Upload';
    });
  }

  document.querySelectorAll('[data-make]').forEach((b) => b.addEventListener('click', async () => {
    b.disabled = true;
    try {
      await api('POST', `/ui/materials/${b.dataset.mat}/make`, { what: b.dataset.make });
      toast('Started. ChatGPT works in the background; follow it under Imports.');
      if (ft.refreshImports) ft.refreshImports(); else if (ft.watchImports) ft.watchImports();
    } catch (err) { toast(err.message, true); }
    b.disabled = false;
  }));

  const dlg = $('#mat-dialog');
  let renaming = null;
  document.querySelectorAll('[data-ren-mat]').forEach((b) => b.addEventListener('click', () => {
    renaming = b.dataset.renMat; $('#mat-title').value = b.dataset.title; dlg.showModal();
  }));
  if (dlg) {
    $('#mat-cancel').addEventListener('click', () => dlg.close());
    $('#mat-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      try { await api('PATCH', '/ui/materials/' + renaming, { title: $('#mat-title').value }); reload(); } catch (err) { toast(err.message, true); }
    });
  }
  document.querySelectorAll('[data-del-mat]').forEach((b) => b.addEventListener('click', async () => {
    if (!confirm(`Delete "${b.dataset.title}"? This cannot be undone.`)) return;
    try { await api('DELETE', '/ui/materials/' + b.dataset.delMat); reload(); } catch (err) { toast(err.message, true); }
  }));
})();
