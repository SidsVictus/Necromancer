(function () {
  var el = document.getElementById('ldr');
  if (!el) return;
  var done = false;
  function leave() {
    if (done) return;
    done = true;
    el.classList.add('is-out');
    setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 1000);
  }
  function ready() {
    var wait = Math.max(0, 950 - performance.now());
    setTimeout(leave, wait);
  }
  el.classList.add('glow');
  if (document.readyState === 'complete') ready();
  else window.addEventListener('load', ready);
  setTimeout(leave, Math.max(0, 4000 - performance.now()));
})();
