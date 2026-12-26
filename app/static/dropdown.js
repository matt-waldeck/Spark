// Themed replacements for the browser's own dropdown popups (<select> and <input list>).
// The real <select>/<input> stays in the form, so submitting, htmx and onchange work as before.
(function () {
  var open = null, uid = 0;

  function close() {
    if (!open) return;
    var o = open; open = null;
    if (o.list.matches(':popover-open')) o.list.hidePopover();
    o.anchor.setAttribute('aria-expanded', 'false');
    o.anchor.removeAttribute('aria-activedescendant');
  }

  function place(anchor, list) {
    var r = anchor.getBoundingClientRect();
    var below = innerHeight - r.bottom - 8, above = r.top - 8, up = below < 220 && above > below;
    list.style.minWidth = r.width + 'px';
    list.style.maxHeight = Math.min(320, up ? above : below) + 'px';
    list.style.left = Math.max(8, Math.min(r.left, innerWidth - list.offsetWidth - 8)) + 'px';
    list.style.top = (up ? r.top - list.offsetHeight - 4 : r.bottom + 4) + 'px';
  }

  function highlight(i) {
    var items = open.list.children;
    if (!items.length) return;
    i = Math.max(0, Math.min(items.length - 1, i));
    if (items[open.index]) items[open.index].classList.remove('active');
    open.index = i;
    items[i].classList.add('active');
    items[i].scrollIntoView({ block: 'nearest' });
    open.anchor.setAttribute('aria-activedescendant', items[i].id);
  }

  function show(anchor, list, labels, current, pick) {
    close();
    list.textContent = '';
    labels.forEach(function (text, i) {
      var li = document.createElement('li');
      li.id = list.id + '-' + i;
      li.setAttribute('role', 'option');
      li.setAttribute('aria-selected', i === current);
      li.textContent = text;
      li.addEventListener('pointermove', function () { if (open) highlight(i); });
      li.addEventListener('click', function () { close(); pick(i); });
      list.appendChild(li);
    });
    if (!labels.length) return;
    list.showPopover();
    open = { anchor: anchor, list: list, index: -1, pick: pick };
    anchor.setAttribute('aria-expanded', 'true');
    place(anchor, list);
    if (current >= 0) highlight(current);
  }

  function makeList(wrap) {
    var list = document.createElement('ul');
    list.className = 'dd-list';
    list.id = 'dd' + (++uid);
    list.setAttribute('popover', 'manual');
    list.setAttribute('role', 'listbox');
    // Keep focus where it is, and stop a surrounding <label> from re-clicking the control.
    list.addEventListener('mousedown', function (e) { e.preventDefault(); });
    list.addEventListener('click', function (e) { e.preventDefault(); });
    wrap.appendChild(list);
    return list;
  }

  // Keys shared by both kinds while the list is open. Returns true if handled.
  function navigate(e) {
    if (!open) return false;
    if (e.key === 'ArrowDown') highlight(open.index + 1);
    else if (e.key === 'ArrowUp') highlight(open.index - 1);
    else if (e.key === 'Escape') close();
    else if (e.key === 'Enter' && open.index >= 0) { var o = open; close(); o.pick(o.index); }
    else return false;
    e.preventDefault();  // also stops Escape from closing the surrounding dialog
    e.stopPropagation();
    return true;
  }

  function wrapAround(el) {
    var wrap = document.createElement('span');
    wrap.className = 'dd';
    el.parentNode.insertBefore(wrap, el);
    return wrap;
  }

  function enhanceSelect(sel) {
    if (sel.multiple || sel.size > 1) return;
    var label = sel.getAttribute('aria-label') ||
      (sel.closest('label') ? sel.closest('label').firstChild.textContent.trim() : '');
    var wrap = wrapAround(sel);
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'dd-button';
    btn.setAttribute('role', 'combobox');
    btn.setAttribute('aria-haspopup', 'listbox');
    btn.setAttribute('aria-expanded', 'false');
    wrap.appendChild(btn);
    wrap.appendChild(sel);
    sel.classList.add('dd-native');
    sel.tabIndex = -1;
    sel.setAttribute('aria-hidden', 'true');
    var list = makeList(wrap), typed = '', timer;

    function sync() {
      var o = sel.options[sel.selectedIndex];
      btn.textContent = o ? o.text.trim() : '';
      btn.setAttribute('aria-label', (label ? label + ': ' : '') + btn.textContent);
    }
    function pick(i) {
      if (i === sel.selectedIndex) return;
      sel.selectedIndex = i;
      sel.dispatchEvent(new Event('input', { bubbles: true }));
      sel.dispatchEvent(new Event('change', { bubbles: true }));
    }
    function toggle() {
      if (open && open.anchor === btn) return close();
      show(btn, list, Array.from(sel.options, function (o) { return o.text.trim(); }), sel.selectedIndex, pick);
    }
    btn.addEventListener('click', toggle);
    btn.addEventListener('blur', function () { if (open && open.anchor === btn) close(); });
    btn.addEventListener('keydown', function (e) {
      if (navigate(e)) return;
      if (!open && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) { e.preventDefault(); return toggle(); }
      if (e.key.length === 1 && e.key !== ' ' && !e.ctrlKey && !e.metaKey) {  // type to jump
        e.preventDefault();
        clearTimeout(timer);
        typed += e.key.toLowerCase();
        timer = setTimeout(function () { typed = ''; }, 600);
        var i = Array.from(sel.options).findIndex(function (o) { return o.text.trim().toLowerCase().indexOf(typed) === 0; });
        if (i < 0) return;
        if (!open) toggle();
        highlight(i);
      }
    });
    sel.addEventListener('change', sync);
    sync();
  }

  // Free-text fields with suggestions (language, location).
  function enhanceCombo(input) {
    var source = document.getElementById(input.getAttribute('list'));
    if (!source) return;
    var values = Array.from(source.querySelectorAll('option'), function (o) { return o.value; });
    input.removeAttribute('list');  // switches off the browser's popup
    input.autocomplete = 'off';
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-expanded', 'false');
    var wrap = wrapAround(input);
    wrap.classList.add('combo');
    wrap.appendChild(input);
    var list = makeList(wrap);

    function suggest(filter) {
      var q = filter ? input.value.trim().toLowerCase() : '';
      var found = values.filter(function (v) { return v.toLowerCase().indexOf(q) >= 0; });
      if (!found.length) return close();
      show(input, list, found, -1, function (i) { input.value = found[i]; });
    }
    input.addEventListener('click', function () { suggest(false); });
    input.addEventListener('input', function () { suggest(true); });
    input.addEventListener('blur', close);
    input.addEventListener('keydown', function (e) {
      if (navigate(e)) return;
      if (e.key === 'ArrowDown') { e.preventDefault(); suggest(false); }
      if (e.key === 'Tab') close();
    });
  }

  function enhance() {
    document.querySelectorAll('select:not(.dd-native)').forEach(enhanceSelect);
    document.querySelectorAll('input[list]').forEach(enhanceCombo);
  }

  document.addEventListener('pointerdown', function (e) {
    if (open && !open.anchor.contains(e.target) && !open.list.contains(e.target)) close();
  });
  document.addEventListener('scroll', function (e) { if (open && e.target !== open.list) close(); }, true);
  window.addEventListener('resize', close);
  if (!HTMLElement.prototype.showPopover) return;  // very old browser: keep the native controls
  new MutationObserver(function () {
    if (open && !open.anchor.isConnected) close();
    enhance();
  }).observe(document.body, { childList: true, subtree: true });
  enhance();
})();
