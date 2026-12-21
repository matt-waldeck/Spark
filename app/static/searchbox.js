// Close the preview on Escape or a click elsewhere.
document.querySelectorAll('.bigsearch').forEach(function (f) {
  var box = f.querySelector('.preview');
  document.addEventListener('click', function (e) { if (!f.contains(e.target)) box.hidden = true; });
  f.addEventListener('keydown', function (e) { if (e.key === 'Escape') box.hidden = true; });
  f.addEventListener('input', function () { box.hidden = false; });
  f.addEventListener('focusin', function () { box.hidden = false; });
});
