/* ==========================================================================
   The Rite and The Ledger
   - The path: one stem drawn through the five step nodes, tied to scroll.
   - The Vows: a vine grows up the side of the stone.
   - The terminal: rebuilt from the sample data, then typed in on reveal.
   - The Ledger: figures count up; three stacked bars grow from the left.
   Everything shows its final state under prefers-reduced-motion.
   ========================================================================== */
(function () {
  'use strict';

  var N = window.Necro;
  if (!N) return;

  var doc = document;
  var SVGNS = 'http://www.w3.org/2000/svg';
  var slice = function (list) { return Array.prototype.slice.call(list || []); };
  var isNum = function (v) { return typeof v === 'number' && isFinite(v); };

  function repeat(ch, n) { return n > 0 ? new Array(n + 1).join(ch) : ''; }
  function padEnd(s, n) { s = String(s); return s + repeat(' ', n - s.length); }
  function padStart(s, n) { s = String(s); return repeat(' ', n - s.length) + s; }

  /* ------------------------------------------------------------------------
     The path
     ------------------------------------------------------------------------ */

  /* A leaf for the stem, base at the origin, pointing along +x (same plant as Necro.vine). */
  var LEAF_D = 'M2 0C4.4-4.6 10.6-5.6 15-1.4 11-.2 5.6 3.4 2 0Z';
  var LEAF_RIB = 'M2.6 0C6.2-.9 9.6-1.2 13-1.3';

  function initPath() {
    var wrap = doc.querySelector('[data-rite-path]');
    var svg = wrap && wrap.querySelector('.rite__stem');
    if (!wrap || !svg) return;
    var steps = slice(wrap.querySelectorAll('.rite__step'));
    var nodes = steps.map(function (s) { return s.querySelector('.rite__node'); });
    if (!nodes.length || nodes.some(function (n) { return !n; })) return;

    wrap.classList.add('is-ready');   // CSS hides undrawn glyphs only once this script owns them

    var track = doc.createElementNS(SVGNS, 'path');
    var stem = doc.createElementNS(SVGNS, 'path');
    var leafLayer = doc.createElementNS(SVGNS, 'g');
    track.setAttribute('class', 'rite__track');
    stem.setAttribute('class', 'rite__vine');
    leafLayer.setAttribute('class', 'rite__leaves');
    svg.appendChild(track);
    svg.appendChild(stem);
    svg.appendChild(leafLayer);

    var H = 0, total = 0, lut = [], nodeLen = [], leaves = [], drawn = -1, active = false;

    /* Path length at a container-local y, from a table sampled at layout time. */
    function lengthAtY(y) {
      if (!lut.length) return 0;
      if (y <= lut[0][0]) return 0;
      for (var i = 1; i < lut.length; i++) {
        if (lut[i][0] >= y) {
          var a = lut[i - 1], b = lut[i];
          var t = (y - a[0]) / ((b[0] - a[0]) || 1);
          return a[1] + (b[1] - a[1]) * t;
        }
      }
      return total;
    }

    function layout() {
      var box = wrap.getBoundingClientRect();
      var W = box.width;
      H = box.height;
      if (!W || !H) return false;

      var pts = nodes.map(function (n) {
        var r = n.getBoundingClientRect();
        return [r.left + r.width / 2 - box.left, r.top + r.height / 2 - box.top];
      });
      /* Mobile puts the stem at the left edge: a narrower sway. */
      var edge = pts[0][0] < W * .3;
      var sway = edge ? 9 : 26;
      var all = [[pts[0][0], 0]].concat(pts, [[pts[pts.length - 1][0], H]]);

      var d = 'M' + all[0][0].toFixed(1) + ' 0';
      for (var i = 0; i < all.length - 1; i++) {
        var P = all[i], Q = all[i + 1], dy = Q[1] - P[1];
        var s = sway * (i % 2 ? -1 : 1);
        d += 'C' + (P[0] + s).toFixed(1) + ' ' + (P[1] + dy * .4).toFixed(1) + ' ' +
          (Q[0] + s).toFixed(1) + ' ' + (Q[1] - dy * .4).toFixed(1) + ' ' +
          Q[0].toFixed(1) + ' ' + Q[1].toFixed(1);
      }

      svg.setAttribute('viewBox', '0 0 ' + W.toFixed(1) + ' ' + H.toFixed(1));
      svg.setAttribute('width', W.toFixed(1));
      svg.setAttribute('height', H.toFixed(1));
      track.setAttribute('d', d);
      stem.setAttribute('d', d);

      total = stem.getTotalLength();
      lut = [];
      var S = 240;
      for (var k = 0; k <= S; k++) {
        var L = total * k / S;
        lut.push([stem.getPointAtLength(L).y, L]);
      }
      stem.style.strokeDasharray = total.toFixed(1) + ' ' + (total + 2).toFixed(1);
      nodeLen = pts.map(function (p) { return lengthAtY(p[1]); });

      /* Leaves: one or two per span between nodes, alternating sides, opening as the stem passes. */
      leafLayer.textContent = '';
      leaves = [];
      var scale = edge ? 1 : 1.45;
      var side = 1;
      for (var j = 0; j < all.length - 1; j++) {
        var a = lengthAtY(all[j][1]);
        var b = lengthAtY(all[j + 1][1]);
        var count = (b - a) > 260 ? 2 : 1;
        for (var c = 0; c < count; c++) {
          var at = a + (b - a) * (count === 1 ? .52 : (c ? .7 : .34));
          var p0 = stem.getPointAtLength(Math.max(0, at - 1));
          var p1 = stem.getPointAtLength(Math.min(total, at + 1));
          var ang = Math.atan2(p1.y - p0.y, p1.x - p0.x) * 180 / Math.PI;
          var g = doc.createElementNS(SVGNS, 'g');
          g.setAttribute('transform', 'translate(' + p0.x.toFixed(1) + ' ' + p0.y.toFixed(1) + ') rotate(' + (ang - side * 128).toFixed(1) + ') scale(' + scale + ' ' + (scale * side) + ')');
          g.innerHTML = '<g class="rite__leaf' + ((j + c) % 3 === 1 ? ' rite__leaf--lit' : '') + '"><path class="rite__leaf-blade" d="' + LEAF_D + '"/><path class="rite__leaf-rib" d="' + LEAF_RIB + '"/></g>';
          leafLayer.appendChild(g);
          leaves.push({ el: g.firstChild, at: at, on: false });
          side = -side;
        }
      }
      drawn = -1;
      return true;
    }

    function paint(L) {
      if (Math.abs(L - drawn) < .5) return;
      drawn = L;
      stem.style.strokeDashoffset = (total - L).toFixed(1);
      for (var i = 0; i < steps.length; i++) {
        var lit = L >= nodeLen[i] - 4;
        if (steps[i].classList.contains('is-lit') !== lit) steps[i].classList.toggle('is-lit', lit);
      }
      for (var k = 0; k < leaves.length; k++) {
        var on = L >= leaves[k].at;
        if (on !== leaves[k].on) { leaves[k].on = on; leaves[k].el.classList.toggle('is-open', on); }
      }
    }

    /* The stem's tip follows a reading line a little below the middle of the viewport. */
    function update(s) {
      if (!total) return;
      if (N.reduced) { paint(total); return; }
      if (!active) return;
      var top = wrap.getBoundingClientRect().top;
      var line = s.vh * .6 - top;
      paint(line <= 0 ? 0 : line >= H ? total : lengthAtY(line));
    }

    function relayout() {
      if (!layout()) return;
      update({ vh: window.innerHeight });
    }

    relayout();
    N.observe(wrap, function (e) {
      active = e.isIntersecting;
      if (active) update({ vh: window.innerHeight });
    }, { rootMargin: '25% 0px 25% 0px' });
    N.onScroll(update);
    if ('ResizeObserver' in window) {
      var queued = false;
      new ResizeObserver(function () {
        if (queued) return;
        queued = true;
        window.requestAnimationFrame(function () { queued = false; relayout(); });
      }).observe(wrap);
    } else {
      window.addEventListener('resize', relayout);
    }
  }

  /* ------------------------------------------------------------------------
     The Vows: a vine climbs the side of the stone once it is in view.
     ------------------------------------------------------------------------ */

  function initVows() {
    var slot = doc.querySelector('.vows__vine');
    if (!slot) return;
    slot.innerHTML = N.vine({ height: 560, side: 'left', seed: 'the-vows', leaves: 10, lean: 14, tendrils: 2 });
    var svg = slot.firstChild;
    if (N.reduced) { svg.classList.add('is-grown'); return; }
    N.observe(slot.parentNode, function () { svg.classList.add('is-grown'); }, { once: true, threshold: .3 });
  }

  /* ------------------------------------------------------------------------
     The terminal
     ------------------------------------------------------------------------ */

  var TYPE_MS = 34;   // per character; also handed to CSS as --type
  var QUERY = 'automate pull requests across many repos';
  var MAX_ROWS = 4;
  /* Used only if the Summon scorer is missing: its own order for QUERY, as cosine-style scores. */
  var FALLBACK = [
    ['jelmer-silver-platter', .78],
    ['janitor-team-janitor', .74],
    ['palantir-go-githubapp', .56]
  ];

  /* The search table comes from the same scorer as the Summon section (js/summon.js runs
     first), so the terminal and the page agree. Its percentage is shown as a 0..1 score. */
  function searchRows() {
    var rows = [];
    if (typeof N.rank === 'function') {
      rows = N.rank(QUERY, {}).slice(0, MAX_ROWS).map(function (x) {
        return { r: x.repo, score: Math.round(x.pct * .8) / 100 };
      });
    }
    if (!rows.length) {
      rows = FALLBACK.map(function (x) { return { r: N.repo(x[0]), score: x[1] }; });
    }
    return rows.filter(function (x) { return x.r; });
  }

  function span(cls, text) { return '<span class="' + cls + '">' + N.esc(text) + '</span>'; }

  function statusSpan(r) {
    var st = String(r.status || '').toUpperCase();
    return span(N.stateOf(r) === 'unexamined' ? 't-dim' : 't-ok', st || 'UNLABELLED');
  }

  function cmdLine(text) {
    return { cmd: text, html: '<span class="t-ps">$</span> <span class="term__cmd">' + N.esc(text) + '</span><span class="term__cursor" aria-hidden="true"></span>' };
  }
  function outLine(html, cls) { return { html: html, cls: cls }; }
  var BLANK = { html: ' ', cls: 'term__line--blank' };

  function buildSession() {
    var lines = [];
    var L = N.data.ledger || {};

    /* search */
    var rows = searchRows();
    lines.push(cmdLine('necromancer search "' + QUERY + '"'), BLANK);
    if (rows.length) {
      var nameW = rows.reduce(function (m, x) { return Math.max(m, String(x.r.full_name).length); }, 10) + 2;
      var langW = rows.reduce(function (m, x) { return Math.max(m, String(x.r.language || '').length); }, 8) + 2;
      lines.push(outLine(N.esc('  ' + padEnd('#', 3) + padEnd('Repository', nameW) + padStart('Stars', 6) + '  ' + padEnd('Language', langW) + padStart('Score', 5) + '  Status'), 't-dim'));
      rows.forEach(function (x, i) {
        var r = x.r;
        lines.push(outLine(
          '  ' + span('t-dim', padEnd(i + 1, 3)) +
          span('t-name', padEnd(r.full_name, nameW)) +
          span('t-mid', padStart(N.fmt.num(r.stars), 6)) + '  ' +
          span('t-mid', padEnd(r.language || '', langW)) +
          span('t-name', padStart(x.score.toFixed(2), 5)) + '  ' +
          statusSpan(r)
        ));
      });
      lines.push(BLANK, outLine(N.esc('  ' + rows.length + ' found, ranked by what they do and not by stars'), 't-dim'));
    } else {
      lines.push(outLine('  nothing in this small sample answers that', 't-dim'));
    }
    lines.push(BLANK);

    /* feed */
    var feed = N.data.feed || {};
    var ids = [feed.lead].concat(feed.picks || []).filter(Boolean);
    var picks = ids.map(N.repo).filter(Boolean);
    lines.push(cmdLine('necromancer feed'));
    if (picks.length) {
      var shown = picks.slice(0, 3);
      var fw = shown.reduce(function (m, r) { return Math.max(m, String(r.full_name).length); }, 10) + 2;
      var dw = shown.reduce(function (m, r) { return Math.max(m, String(r.domain || '').length); }, 6) + 2;
      lines.push(outLine(N.esc('  picked ' + N.fmt.dateline() + ' · ' + picks.length + ' picks · no repeats for six months'), 't-dim'));
      shown.forEach(function (r) {
        lines.push(outLine('  ' + span('t-mid', padEnd(r.domain || '', dw)) + span('t-name', padEnd(r.full_name, fw)) + statusSpan(r)));
      });
      if (picks.length > shown.length) lines.push(outLine('  ... and ' + (picks.length - shown.length) + ' more', 't-dim'));
    } else {
      lines.push(outLine('  nothing came up today', 't-dim'));
    }
    lines.push(BLANK);

    /* status */
    lines.push(cmdLine('necromancer status'));
    var stat = [];
    if (isNum(L.exhumed)) stat.push(['found', N.fmt.num(L.exhumed), '']);
    if (isNum(L.judged)) {
      var v = Array.isArray(L.byVerdict) ? L.byVerdict : [];
      var yes = 0, no = 0;
      v.forEach(function (x) { if (x && isNum(x.count)) { if (x.eligible === true) yes += x.count; else if (x.eligible === false) no += x.count; } });
      stat.push(['checked', N.fmt.num(L.judged), v.length ? 'good ' + N.fmt.num(yes) + ' · rejected ' + N.fmt.num(no) : '']);
    }
    if (isNum(L.awaiting)) stat.push(['waiting', N.fmt.num(L.awaiting), 'not read yet']);
    if (isNum(L.languages)) {
      var names = (L.byLanguage || []).map(function (x) { return x && x.name; }).filter(Boolean);
      stat.push(['languages', N.fmt.num(L.languages), names.join(' ')]);
    }
    if (L.snapshot && N.fmt.date(L.snapshot)) stat.push(['snapshot', L.snapshot, '']);
    if (stat.length) {
      var vw = stat.reduce(function (m, x) { return Math.max(m, x[1].length); }, 0) + 3;
      stat.forEach(function (x) {
        lines.push(outLine('  ' + span('t-mid', padEnd(x[0], 12)) + span('t-name', padEnd(x[1], vw)) + (x[2] ? span('t-dim', x[2]) : '')));
      });
    } else {
      lines.push(outLine('  no figures in this copy of the ledger', 't-dim'));
    }
    lines.push(BLANK);
    lines.push({ html: '<span class="t-ps">$</span> <span class="term__cursor term__cursor--rest" aria-hidden="true"></span>', cls: 'term__line--end' });
    return lines;
  }

  function renderLine(l) {
    var cls = 'term__line' + (l.cmd ? ' term__line--cmd' : '') + (l.cls ? ' ' + l.cls : '');
    var style = l.cmd ? ' style="--n:' + l.cmd.length + '"' : '';
    return '<span class="' + cls + '"' + style + '>' + l.html + '</span>';
  }

  function initTerminal() {
    var fig = doc.querySelector('[data-term]');
    var screen = fig && fig.querySelector('.term__screen');
    if (!screen) return;
    screen.innerHTML = buildSession().map(renderLine).join('\n');
    fig.style.setProperty('--type', TYPE_MS + 'ms');

    if (N.reduced) { fig.classList.add('is-done'); return; }
    fig.classList.add('is-armed');

    var lines = slice(screen.querySelectorAll('.term__line'));
    var i = 0;
    function next() {
      if (i >= lines.length) { fig.classList.add('is-done'); return; }
      var el = lines[i++];
      if (el.classList.contains('term__line--cmd')) {
        var n = el.textContent.length - 2;   // minus the prompt and its space
        el.classList.add('is-on', 'is-typing');
        window.setTimeout(function () { el.classList.remove('is-typing'); next(); }, n * TYPE_MS + 460);
      } else {
        el.classList.add('is-on');
        window.setTimeout(next, el.classList.contains('term__line--blank') ? 120 : 60);
      }
    }
    N.observe(fig, function () { window.setTimeout(next, 450); }, { once: true, threshold: .45 });
  }

  /* ------------------------------------------------------------------------
     The Ledger
     ------------------------------------------------------------------------ */

  var COUNT_MS = 1200;
  var counted = false;      // the figures have counted up once; later updates just change the numbers
  var stopCount = null;
  var fromApi = false;
  var LANG_SHOWN = 7;       // languages in the bar before the rest are folded together

  /* "Go, JavaScript, Python" or, for a long list, "Go, JavaScript, Python, Rust, TypeScript and 20 more". */
  function languageNote(list) {
    var items = (Array.isArray(list) ? list : []).filter(function (x) { return x && x.name; });
    if (!items.length) return null;
    if (items.length <= 6) return items.map(function (x) { return x.name; }).join(', ');
    items = items.slice().sort(function (a, b) { return (+b.count || 0) - (+a.count || 0); });
    return items.slice(0, 5).map(function (x) { return x.name; }).join(', ') + ' and ' + (items.length - 5) + ' more';
  }

  /* Many languages: the biggest keep their own segment, the rest share one. */
  function foldLanguages(items) {
    if (items.length <= LANG_SHOWN + 1) return items;
    var sorted = items.slice().sort(function (a, b) { return b.count - a.count; });
    var keep = sorted.slice(0, LANG_SHOWN);
    var rest = sorted.slice(LANG_SHOWN).reduce(function (n, x) { return n + x.count; }, 0);
    return keep.concat([{ name: 'Everything else', count: rest, other: true }]);
  }

  function pct(n, total) { return total ? n / total * 100 : 0; }
  function fmtPct(p) { return (p > 0 && p < .1 ? '<0.1' : p.toFixed(1)) + '%'; }

  /* Count from zero with an ease-out, thousands separators all the way. */
  var countGen = 0;   // bumped when new figures arrive, so an older count-up stops writing
  function countUp(el, value, delay) {
    if (N.reduced || value <= 0) { el.textContent = N.fmt.num(value); return; }
    var start = 0;
    var gen = countGen;
    function frame(t) {
      if (gen !== countGen) return;
      if (!start) start = t;
      var k = Math.min(1, (t - start) / COUNT_MS);
      var e = 1 - Math.pow(1 - k, 4);
      el.textContent = N.fmt.num(Math.round(value * e));
      if (k < 1) window.requestAnimationFrame(frame);
    }
    window.setTimeout(function () { window.requestAnimationFrame(frame); }, delay || 0);
  }

  var VERDICT_FILL = {
    maintained: 'var(--leaf)',
    complete: 'var(--leaf-bright)',
    abandoned: 'var(--ember)',
    dead: 'rgba(216, 166, 94, .58)',
    generated: 'rgba(216, 166, 94, .34)'
  };
  var HATCH = 'repeating-linear-gradient(135deg, rgba(138, 134, 118, .62) 0 1.5px, rgba(138, 134, 118, .2) 1.5px 4.5px)';

  var GROUPS = [
    {
      key: 'byLanguage', title: 'By language',
      fill: function (x) {
        var k = String(x.name || '').toLowerCase().replace(/[^a-z]/g, '');
        return 'var(--lang-' + k + ', var(--bone-faint))';
      }
    },
    {
      key: 'byVerdict', title: 'By result',
      fill: function (x) {
        if (VERDICT_FILL[x.id]) return VERDICT_FILL[x.id];
        if (x.eligible === true) return 'var(--leaf)';
        if (x.eligible === false) return 'var(--ember)';
        return HATCH;
      }
    },
    {
      key: 'byStratum', title: 'By star count',
      /* fewest stars darkest, like the soil in the Descent */
      fill: function (x, i, n) { return 'rgba(244, 234, 215, ' + (.2 + .58 * (n > 1 ? i / (n - 1) : 1)).toFixed(2) + ')'; }
    }
  ];

  function barHTML(group, items, index) {
    var total = items.reduce(function (s, x) { return s + x.count; }, 0);
    var tiny = false;
    var segs = '', keys = '';
    items.forEach(function (x, i) {
      var p = pct(x.count, total);
      var small = p < 1;
      if (small) tiny = true;
      var label = x.name + ': ' + N.fmt.num(x.count) + ', ' + fmtPct(p);
      var fill = group.fill(x, i, items.length);
      segs += '<span class="lbar__seg" role="img" aria-label="' + N.esc(label) + '" title="' + N.esc(label) + '" data-k="' + i + '" style="--grow:' + x.count + ';--fill:' + fill + '"></span>';
      keys += '<li class="lbar__key" data-k="' + i + '">' +
        '<span class="lbar__swatch" style="--fill:' + fill + '" aria-hidden="true"></span>' +
        '<span class="lbar__name">' + N.esc(x.name) + '</span>' +
        '<span class="lbar__count">' + N.fmt.num(x.count) + '</span>' +
        '<span class="lbar__pct">' + fmtPct(p) + (small ? '<span class="lbar__mark" aria-hidden="true">*</span>' : '') + '</span>' +
        '</li>';
    });
    return {
      tiny: tiny,
      html: '<div class="lbar reveal" style="--i:' + index + '">' +
        '<h3 class="lbar__title">' + N.esc(group.title) + '</h3>' +
        '<div class="lbar__body">' +
          '<div class="lbar__track">' + segs + '</div>' +
          '<ul class="lbar__legend" aria-label="' + N.esc(group.title) + ', of ' + N.fmt.num(total) + '">' + keys + '</ul>' +
        '</div></div>'
    };
  }

  function initLedger() {
    var L = N.data.ledger || {};
    var figs = doc.querySelector('[data-ledger-figures]');
    var bars = doc.querySelector('[data-ledger-bars]');
    var caption = doc.querySelector('[data-ledger-caption]');
    var any = false;

    /* Figures */
    if (figs) {
      var counters = [];
      var notes = {
        judged: isNum(L.judged) && isNum(L.exhumed) && L.exhumed ? fmtPct(pct(L.judged, L.exhumed)) + ' of everything so far' : null,
        awaiting: isNum(L.awaiting) && isNum(L.exhumed) && L.exhumed ? fmtPct(pct(L.awaiting, L.exhumed)) + ' of everything so far, because reading takes time' : null,
        languages: languageNote(L.byLanguage)
      };
      slice(figs.querySelectorAll('[data-figure]')).forEach(function (cell) {
        var key = cell.getAttribute('data-figure');
        var v = L[key];
        if (!isNum(v)) { cell.hidden = true; return; }
        any = true;
        var note = cell.querySelector('.figure__note');
        if (note && key in notes) {
          if (notes[key]) note.textContent = notes[key];
          else note.parentNode.removeChild(note);
        }
        cell.hidden = false;
        var num = cell.querySelector('[data-count]');
        if (num) {
          num.textContent = N.fmt.num(N.reduced || counted ? v : 0);
          counters.push([num, v]);
        }
      });
      if (!counters.length) figs.hidden = true;
      else if (!counted) {
        figs.hidden = false;
        if (stopCount) stopCount();
        stopCount = N.observe(figs, function () {
          counted = true;
          counters.forEach(function (c, i) { countUp(c[0], c[1], i * 110); });
        }, { once: true, threshold: .3 });
      }
    }

    /* Bars */
    if (bars) {
      var html = '';
      var tinyNote = false;
      var n = 0;
      GROUPS.forEach(function (g) {
        var items = (Array.isArray(L[g.key]) ? L[g.key] : []).filter(function (x) { return x && isNum(x.count) && x.count > 0 && x.name; });
        if (!items.length) return;
        if (g.key === 'byLanguage') items = foldLanguages(items);
        var out = barHTML(g, items, n++);
        if (out.tiny) tinyNote = true;
        html += out.html;
      });
      if (html) {
        any = true;
        if (tinyNote) html += '<p class="ledger__foot reveal"><span class="ledger__foot-text"><span class="ledger__foot-mark" aria-hidden="true">*</span> Under 1% of the total, drawn wider than it really is so that you can see it. Everything else is to scale.</span></p>';
        bars.innerHTML = html;
        bars.hidden = false;
        if (!bars.hasAttribute('data-hover')) { bars.setAttribute('data-hover', ''); initBarHover(bars); }
      }
    }

    /* Caption */
    if (caption) {
      var date = L.snapshot ? N.fmt.date(L.snapshot) : '';
      if (!any) caption.textContent = 'No figures in this copy of the ledger';
      else if (N.data.source === 'corpus' || fromApi) caption.textContent = date ? 'Last counted ' + date : 'Counted from everything dug up so far';
      else caption.textContent = 'Numbers from an early test run' + (date ? ', ' + date : '');
    }
  }

  /* Fresh figures from the API replace the file's, once they arrive. */
  function initLedgerApi() {
    if (!N.apiOn) return;
    N.api('/stats').then(function (L) {
      if (!L || typeof L !== 'object' || !isNum(L.exhumed)) return;
      N.data.ledger = L;
      fromApi = true;
      countGen++;
      if (N.refreshFacts) N.refreshFacts();
      initLedger();
    }).catch(function () {});
  }

  /* Hovering a segment or a legend key picks out the pair. */
  function initBarHover(scope) {
    var hot = null;
    function set(bar, k) {
      if (hot && hot !== bar) hot.removeAttribute('data-hot');
      hot = bar;
      if (!bar) return;
      if (k == null) bar.removeAttribute('data-hot');
      else bar.setAttribute('data-hot', k);
      slice(bar.querySelectorAll('[data-k]')).forEach(function (el) {
        el.classList.toggle('is-hot', k != null && el.getAttribute('data-k') === k);
      });
    }
    scope.addEventListener('pointerover', function (e) {
      var t = e.target.closest('[data-k]');
      var bar = e.target.closest('.lbar');
      if (bar) set(bar, t ? t.getAttribute('data-k') : null);
    });
    scope.addEventListener('pointerleave', function () { if (hot) set(hot, null); hot = null; });
  }

  initPath();
  initVows();
  initTerminal();
  initLedger();
  initLedgerApi();
})();
