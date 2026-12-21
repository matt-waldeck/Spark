(function () {
  var el = document.querySelector('.grid-stack');
  var edit = el.dataset.edit === '1';
  var grid = GridStack.init({ cellHeight: 70, margin: 6, handle: '.whead', staticGrid: true,
    columnOpts: { breakpoints: [{ w: 700, c: 1 }] } }, el);
  if (!edit) return;
  var status = document.getElementById('dash-status');
  // Locked on every visit; editing is opt-in.
  var toggle = document.getElementById('dash-edit'), editing = false;
  function setEditing(on) {
    editing = on;
    grid.setStatic(!on);
    el.classList.toggle('editing', on);
    toggle.textContent = on ? 'Done editing' : 'Edit layout';
    toggle.setAttribute('aria-pressed', on);
    document.getElementById('dash-help').hidden = !on;
  }
  toggle.addEventListener('click', function () { setEditing(!editing); });
  // A phone shows one stacked column, which is never edited or saved.
  function fit() { var wide = grid.getColumn() === 12; toggle.hidden = !wide; if (!wide && editing) setEditing(false); }
  window.addEventListener('resize', function () { setTimeout(fit, 200); });
  fit();
  function save(items) {
    return fetch(el.dataset.save, { method: 'POST', redirect: 'manual',
      body: new URLSearchParams({ csrf_token: el.dataset.csrf, layout: JSON.stringify(items) }) })
      .then(function (r) { if (r.status !== 204) throw 0; status.textContent = 'Saved'; })
      .catch(function () { status.textContent = "Couldn't save. Reload the page and try again."; throw 0; });
  }
  // Only the full 12-column layout is saved, so a phone's stacked view never overwrites it.
  grid.on('change', function () {
    if (!editing || grid.getColumn() !== 12) return;
    save(grid.engine.nodes.map(function (n) { return { id: n.id, x: n.x, y: n.y, w: n.w, h: n.h }; }));
  });
  document.getElementById('dash-reset').addEventListener('click', function () {
    save([]).then(function () { location.reload(); });
  });
})();
