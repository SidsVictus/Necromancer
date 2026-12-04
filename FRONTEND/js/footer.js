/* ==========================================================================
   Footer: the name sunk into the ground.
   Grows a few leaves out of chosen letters (placed from the real glyph
   positions, so they follow the font), then raises the word a little and
   grows the leaves once, when the footer comes into view.
   Two drawings of the word exist (one line; two lines on phones); only the
   visible one is planted, and it is planted again when the layout switches.
   Runs after core.js (classic deferred script).
   ========================================================================== */
(function () {
  'use strict';

  var Necro = window.Necro;
  var foot = document.querySelector('.foot');
  if (!foot || !Necro || typeof Necro.vine !== 'function') return;

  var dig = foot.querySelector('.foot__dig');
  if (!dig) return;

  var NS = 'http://www.w3.org/2000/svg';

  /* Per drawing: which line (nth .foot__stone), which letter, where across its box (0..1), the plant.
     scale enlarges the whole plant (the two-line drawing is shown much smaller per unit).
     One line:  N0 E1 C2 R3 O4 M5 A6 N7 C8 E9 R10
     Two lines: N0 E1 C2 R3 O4 / M0 A1 N2 C3 E4 R5 (only the top line has room above it) */
  var PLANTS = {
    line: [
      { line: 0, i: 1, at: .3, opts: { height: 64, side: 'left', seed: 'foot-e', leaves: 3, lean: -6, stroke: 1.6, tendrils: 0 } },
      { line: 0, i: 6, at: .5, opts: { height: 40, side: 'right', seed: 'foot-a', leaves: 2, lean: 4, stroke: 1.4, tendrils: 0 } },
      { line: 0, i: 10, at: .36, opts: { height: 74, side: 'right', seed: 'foot-r', leaves: 4, lean: 12, stroke: 1.8, tendrils: 1 } }
    ],
    stack: [
      { line: 0, i: 1, at: .3, scale: 2.6, opts: { height: 56, side: 'left', seed: 'foot-e', leaves: 3, lean: -6, stroke: 1.5, tendrils: 0 } },
      { line: 0, i: 4, at: .62, scale: 2.6, opts: { height: 70, side: 'right', seed: 'foot-r', leaves: 4, lean: 10, stroke: 1.6, tendrils: 1 } }
    ]
  };

  var grown = false;

  function plant(svg, plants) {
    var growth = svg.querySelector('.foot__growth');
    var lines = svg.querySelectorAll('.foot__stone');
    if (!growth) return;
    growth.textContent = '';
    if (!svg.getBoundingClientRect().width) return;   /* hidden at this width */
    plants.forEach(function (p) {
      var text = lines[p.line];
      if (!text || typeof text.getExtentOfChar !== 'function') return;
      var box;
      try { box = text.getExtentOfChar(p.i); } catch (e) { return; }
      /* Cap line: the glyph box includes the ascent, so work from the baseline and font size. */
      var size = parseFloat(window.getComputedStyle(text).fontSize) || 116;
      var capTop = (+text.getAttribute('y') || 0) - size * .7;

      var holder = document.createElementNS(NS, 'g');
      holder.innerHTML = Necro.vine(p.opts);
      var vine = holder.firstElementChild;
      if (!vine) return;
      var vb = vine.viewBox.baseVal;
      var H = p.opts.height;
      var k = p.scale || 1;
      var bx = box.x + box.width * p.at;
      var by = capTop + size * .025;                 /* rooted just inside the top of the letter */
      /* The vine's base is (0, H) in its own units; put that point at (bx, by). */
      vine.setAttribute('x', (bx + vb.x * k).toFixed(1));
      vine.setAttribute('y', (by + (vb.y - H) * k).toFixed(1));
      vine.setAttribute('width', (vb.width * k).toFixed(1));
      vine.setAttribute('height', (vb.height * k).toFixed(1));
      if (grown) vine.classList.add('is-grown');
      growth.appendChild(vine);
    });
  }

  function plantAll() {
    var line = dig.querySelector('.foot__word--line');
    var stack = dig.querySelector('.foot__word--stack');
    if (line) plant(line, PLANTS.line);
    if (stack) plant(stack, PLANTS.stack);
  }

  function grow() {
    grown = true;
    Array.prototype.forEach.call(dig.querySelectorAll('.foot__growth .vine'), function (v) { v.classList.add('is-grown'); });
  }

  plantAll();
  /* Glyph positions shift once the real font arrives, and the drawing swaps at the phone breakpoint. */
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(plantAll);
  var phone = window.matchMedia ? window.matchMedia('(max-width: 600px)') : null;
  if (phone) {
    if (phone.addEventListener) phone.addEventListener('change', plantAll);
    else if (phone.addListener) phone.addListener(plantAll);
  }

  function rise() {
    foot.classList.add('is-risen');
    if (Necro.reduced) grow();
    else window.setTimeout(grow, 900);
  }

  if (Necro.reduced) rise();
  else Necro.observe(dig, rise, { once: true, threshold: .6 });
})();
