/* ==========================================================================
   Exhumation report
   Renders one repo into the drawer (#report .report__body) when core fires
   "necro:report". Used by every section. A document, not a dashboard:
   header, lifeline, what the Archivist reads, verdict, actions.
   ========================================================================== */
(function () {
  'use strict';

  var N = window.Necro;
  if (!N) return;

  var esc = N.esc;
  var clamp = N.clamp;
  var MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  var DAY = 864e5;

  var active = null;        // the lifeline currently in the drawer
  var timers = [];

  /* ---------- Small formatters ---------- */

  function time(d) {
    if (d == null || d === '') return NaN;
    var s = String(d);
    return Date.parse(/^\d{4}-\d{2}-\d{2}$/.test(s) ? s + 'T00:00:00Z' : s);
  }
  function monthYear(t) {
    var x = new Date(t);
    return MONTHS[x.getUTCMonth()] + ' ' + x.getUTCFullYear();
  }

  function licence(l) {
    if (l == null || l === '') return null;
    var k = String(l).trim().toLowerCase();
    if (k === 'none') return { text: 'No licence, so ask before you borrow', quiet: true };
    if (k === 'noassertion' || k === 'other') return { text: 'Licence unclear', quiet: true };
    return { text: String(l), quiet: false };
  }

  /* 370 -> "370 KB", 18733 -> "18.3 MB", 512000 -> "500 MB" */
  function size(kb) {
    kb = +kb;
    if (!isFinite(kb) || kb <= 0) return null;
    if (kb < 1000) return Math.max(1, Math.round(kb)) + ' KB';
    var mb = kb / 1024;
    if (mb < 1000) return (mb < 100 ? mb.toFixed(1).replace(/\.0$/, '') : Math.round(mb)) + ' MB';
    return (mb / 1024).toFixed(1).replace(/\.0$/, '') + ' GB';
  }

  function splitName(r) {
    var full = String(r.full_name || '');
    var cut = full.indexOf('/');
    return {
      owner: r.owner || (cut > -1 ? full.slice(0, cut) : ''),
      name: r.name || (cut > -1 ? full.slice(cut + 1) : full) || r.id || 'unnamed'
    };
  }

  /* Small glyphs for the lifeline and the verdict (same leaf as the seals). */
  var LEAF = '<svg viewBox="0 0 12 12" aria-hidden="true" focusable="false">' +
    '<path d="M6 11.2V5.6" fill="none" stroke="currentColor" stroke-width="1.1" stroke-linecap="round"/>' +
    '<path d="M6 7C5.9 4.6 4.3 3.2 1.6 3.3 1.7 5.8 3.4 7.2 6 7Z" fill="currentColor"/>' +
    '<path d="M6 5.4C6.1 3 7.7 1.4 10.5 1.4 10.4 4 8.7 5.5 6 5.4Z" fill="currentColor"/></svg>';
  var RING = '<svg viewBox="0 0 12 12" aria-hidden="true" focusable="false">' +
    '<circle cx="6" cy="6" r="4" fill="none" stroke="currentColor" stroke-width="1.1" stroke-dasharray="1.7 1.5"/></svg>';

  /* ---------- Lifeline ---------- */

  /* Works out the dates. Returns null when there is nothing to draw. */
  function lifeOf(r) {
    var born = time(r.created);
    var touched = time(r.last_push);
    var now = Date.now();
    if (isNaN(born) && isNaN(touched)) return null;
    var hasBorn = !isNaN(born);
    var hasTouched = !isNaN(touched);
    if (!hasBorn) born = touched;
    if (hasTouched && touched < born) touched = born;   // tolerate a bad record
    now = Math.max(now, hasTouched ? touched : born) + DAY;
    var since = hasTouched ? N.fmt.since(r.last_push) : null;
    return {
      born: born, touched: touched, now: now,
      hasBorn: hasBorn, hasTouched: hasTouched,
      p: hasTouched ? (touched - born) / (now - born) : null,
      dormant: !!(since && since.dormant),
      since: since
    };
  }

  function dormantLabel(since) {
    return since.years >= 2 ? 'untouched for ' + since.years + ' years' : 'untouched for over a year';
  }

  function lifeHTML(r, st) {
    var L = lifeOf(r);
    if (!L) return '<p class="exh__none">No dates on record.</p>';

    /* Faint year ticks: every year, or every fifth on a long life. */
    var y0 = new Date(L.born).getUTCFullYear() + 1;
    var y1 = new Date(L.now).getUTCFullYear();
    var every = (y1 - y0) > 24 ? 5 : 1;
    var ticks = '';
    for (var y = y0; y <= y1; y++) {
      if (y % every) continue;
      var f = (Date.UTC(y, 0, 1) - L.born) / (L.now - L.born);
      if (f > 0.01 && f < 0.99) ticks += '<span class="life__tick" style="left:' + (f * 100).toFixed(2) + '%"></span>';
    }

    var caption = !L.hasTouched ? '' : (L.dormant ? dormantLabel(L.since) : 'still being worked on');

    var labels =
      (L.hasBorn ? label('born', 'born', String(new Date(L.born).getUTCFullYear())) : '') +
      (L.hasTouched ? label('touched', 'last updated', monthYear(L.touched)) : '') +
      label('today', 'today', monthYear(Date.now())) +
      (caption ? '<span class="life__label life__caption" data-key="caption">' + esc(caption) + '</span>' : '');

    var todayMark = L.dormant
      ? '<span class="life__mark life__mark--today" data-key="today-mark"></span>'
      : '<span class="life__sprout" data-key="today-mark">' + LEAF + '</span>';

    /* The words for screen readers; the drawing itself is decorative. */
    var said = [];
    if (L.hasBorn) said.push('Born ' + N.fmt.date(r.created) + '.');
    if (L.hasTouched) said.push('Last updated ' + N.fmt.date(r.last_push) + ', ' + L.since.label + '.');
    if (caption) said.push(caption.charAt(0).toUpperCase() + caption.slice(1) + '.');

    return '<div class="life' + (L.dormant ? ' is-dormant' : ' is-living') + '" data-state="' + st + '"' +
      ' data-p="' + (L.p == null ? '' : L.p.toFixed(5)) + '" data-born="' + (L.hasBorn ? 1 : 0) + '" aria-hidden="true">' +
        '<div class="life__track">' +
          '<span class="life__ticks">' + ticks + '</span>' +
          '<span class="life__seg life__seg--lived" data-key="lived"></span>' +
          '<span class="life__seg life__seg--rest" data-key="rest"></span>' +
          (L.hasBorn ? '<span class="life__mark life__mark--born" data-key="born-mark"></span>' : '') +
          (L.hasTouched ? '<span class="life__mark life__mark--touched" data-key="touched-mark"></span>' : '') +
          todayMark +
          labels +
        '</div>' +
      '</div>' +
      '<p class="sr-only">' + esc(said.join(' ')) + '</p>';
  }

  function label(key, k, v) {
    return '<span class="life__label" data-key="' + key + '">' +
      '<span class="life__k">' + esc(k) + '</span><span class="life__v">' + esc(v) + '</span></span>';
  }

  /* Positions markers proportionally (with a minimum gap so they never sit on each
     other) and places the labels in tiers so none of them collide. Needs layout,
     so it runs after render and again on resize or when the fonts arrive. */
  var MIN_GAP = 20;     // px between markers
  var LABEL_GAP = 14;   // px between labels in one tier

  function layoutLife(life) {
    if (!life || !life.isConnected) return;
    var track = life.querySelector('.life__track');
    var W = track.clientWidth;
    if (!W) return;
    var q = function (k) { return track.querySelector('[data-key="' + k + '"]'); };
    var pRaw = life.getAttribute('data-p');
    var hasTouched = pRaw !== '';
    var x1 = hasTouched ? clamp(+pRaw * W, MIN_GAP, W - MIN_GAP) : 0;
    if (hasTouched && life.getAttribute('data-born') === '0') x1 = 0;

    var lived = q('lived'), rest = q('rest');
    lived.style.left = '0px';
    lived.style.width = x1 + 'px';
    rest.style.left = x1 + 'px';
    rest.style.width = (W - x1) + 'px';
    var set = function (el, x) { if (el) { el.style.left = x + 'px'; el.style.setProperty('--d', (x / W).toFixed(3)); } };
    set(q('born-mark'), 0);
    set(q('touched-mark'), x1);
    set(q('today-mark'), W);

    /* Labels, in order of importance; each takes the first tier where it fits. */
    var tiers = { up: [], down: [], down2: [] };
    var specs = [
      { el: q('born'), x: 0, align: 'start', tiers: ['up'] },
      { el: q('today'), x: W, align: 'end', tiers: ['up'] },
      { el: q('touched'), x: x1, align: 'center', tiers: ['up', 'down', 'down2'] },
      { el: q('caption'), x: hasTouched ? (life.classList.contains('is-dormant') ? (x1 + W) / 2 : x1 / 2) : W / 2, align: 'center', tiers: ['down', 'down2', 'up'] }
    ];
    var used2 = false;
    specs.forEach(function (s) {
      if (!s.el) return;
      var w = Math.ceil(s.el.offsetWidth);
      var l = s.align === 'start' ? s.x : s.align === 'end' ? s.x - w : s.x - w / 2;
      l = clamp(l, 0, Math.max(0, W - w));
      var box = [l, l + w];
      var tier = s.tiers[s.tiers.length - 1];
      for (var i = 0; i < s.tiers.length; i++) {
        var taken = tiers[s.tiers[i]].some(function (b) { return box[0] < b[1] + LABEL_GAP && box[1] + LABEL_GAP > b[0]; });
        if (!taken) { tier = s.tiers[i]; break; }
      }
      tiers[tier].push(box);
      if (tier === 'down2') used2 = true;
      s.el.setAttribute('data-tier', tier);
      s.el.style.left = l + 'px';
      /* text sits toward its marker */
      var mid = l + w / 2;
      s.el.style.textAlign = s.align === 'center' ? (Math.abs(mid - s.x) < 2 ? 'center' : (s.x < mid ? 'left' : 'right')) : (s.align === 'start' ? 'left' : 'right');
      s.el.style.setProperty('--d', (s.x / W).toFixed(3));
    });
    life.classList.toggle('has-down2', used2);
    life.classList.add('is-laid');
  }

  window.addEventListener('resize', function () {
    if (active) window.requestAnimationFrame(function () { layoutLife(active); });
  });
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(function () { if (active) layoutLife(active); });
  }

  /* ---------- Evidence ---------- */

  function factsHTML(r) {
    var rows = [];
    var lic = licence(r.license);
    if (lic) rows.push(['Licence', '<span class="' + (lic.quiet ? 'exh__quiet' : 'exh__mono') + '">' + esc(lic.text) + '</span>']);
    var sz = size(r.size_kb);
    if (sz) rows.push(['Size', '<span class="exh__mono">' + esc(sz) + '</span>']);
    if (r.language) rows.push(['Language', '<span class="exh__lang"><span class="lang-dot" data-lang="' + esc(r.language) + '"></span>' + esc(r.language) + '</span>']);
    var topics = Array.isArray(r.topics) ? r.topics.filter(Boolean) : [];
    rows.push(['Topics', topics.length
      ? '<ul class="exh__tags">' + topics.map(function (t) { return '<li class="exh__tag">' + esc(t) + '</li>'; }).join('') + '</ul>'
      : '<span class="exh__quiet">None given</span>']);
    if (r.stars != null && isFinite(+r.stars)) {
      rows.push(['Stars', '<span class="exh__stars">It has ' + esc(N.fmt.num(+r.stars)) + (+r.stars === 1 ? ' star' : ' stars') +
        '. You could be number ' + esc(N.fmt.num(+r.stars + 1)) + '.</span>']);
    }
    return '<dl class="exh__facts">' + rows.map(function (row) {
      return '<div class="exh__fact"><dt>' + row[0] + '</dt><dd>' + row[1] + '</dd></div>';
    }).join('') + '</dl>';
  }

  /* ---------- The document ---------- */

  function render(r, body) {
    timers.forEach(window.clearTimeout);
    timers = [];
    active = null;

    if (!r) {
      body.innerHTML = '<div class="exh exh--missing">' +
        '<p class="exh__epitaph">We could not find that one in the sample.</p>' +
        '<div class="exh__actions"><button class="btn" type="button" data-report-close>Close</button></div></div>';
      return;
    }

    var st = N.stateOf(r);
    var S = N.states[st] || {};
    var nm = splitName(r);
    var dom = r.domain ? N.domain(r.domain) : null;
    var seed = N.hash('report-' + (r.id || r.full_name));
    var desc = N.descOf ? N.descOf(r) : (r.description || '');
    /* Skip the description when the README quote below already says it word for word. */
    var words = function (t) { return (String(t || '').toLowerCase().match(/[a-z0-9]+/g) || []).join(' '); };
    if (desc && r.excerpt && (' ' + words(r.excerpt) + ' ').indexOf(' ' + words(desc) + ' ') !== -1) desc = '';

    body.innerHTML =
      '<article class="exh" data-state="' + st + '">' +
        '<header class="exh__head">' +
          '<span class="exh__vine" aria-hidden="true">' +
            N.vine({ height: 230, width: 44, side: 'right', seed: seed, leaves: 5, tendrils: 1, lean: -6 }) +
          '</span>' +
          '<div class="exh__stamp">' + N.seal(st, { size: 'l' }) +
            (dom ? '<span class="exh__domain">' + esc(dom.name) + '</span>' : '') +
          '</div>' +
          '<h3 class="exh__name">' + (nm.owner ? '<span class="exh__owner">' + esc(nm.owner) + '/</span>' : '') +
            '<span class="exh__repo">' + esc(nm.name) + '</span></h3>' +
          (r.epitaph ? '<p class="exh__epitaph">' + esc(r.epitaph) + '</p>' : '') +
          (desc ? '<p class="exh__desc">' + (N.prose ? N.prose(desc) : esc(desc)) + '</p>' : '') +
        '</header>' +

        '<section class="exh__part exh__part--life" aria-labelledby="exh-life">' +
          '<h4 class="exh__label" id="exh-life">Lifeline</h4>' +
          lifeHTML(r, st) +
        '</section>' +

        '<section class="exh__part" aria-labelledby="exh-reads">' +
          '<h4 class="exh__label sr-only" id="exh-reads">What we looked at</h4>' +
          (r.excerpt
            ? '<figure class="exh__readme"><figcaption class="exh__says">In its maker\u2019s words</figcaption>' +
              '<blockquote><p>' + esc(r.excerpt) + '</p></blockquote></figure>'
            : '') +
          factsHTML(r) +
        '</section>' +

        '<section class="exh__part exh__verdict" aria-labelledby="exh-verdict">' +
          '<h4 class="exh__label" id="exh-verdict">Our call</h4>' +
          '<p class="exh__verdict-line"><span class="exh__verdict-glyph">' + (st === 'unexamined' ? RING : LEAF) + '</span>' +
            esc(S.verdict || 'Not checked yet.') + '</p>' +
        '</section>' +

        '<div class="exh__actions">' +
          (r.url ? '<a class="btn btn--leaf" href="' + esc(r.url) + '" target="_blank" rel="noopener">Open on GitHub<span class="btn__arrow" aria-hidden="true"></span><span class="sr-only"> (opens in a new tab)</span></a>' : '') +
          '<button class="btn" type="button" data-report-close>Close</button>' +
        '</div>' +
      '</article>';

    var life = body.querySelector('.life');
    var vine = body.querySelector('.exh__vine');
    active = life;
    layoutLife(life);

    /* Draw the lifeline and grow the vine once the panel has slid in. */
    if (N.reduced) {
      if (life) life.classList.add('is-drawn');
      if (vine) vine.classList.add('is-grown');
      return;
    }
    timers.push(window.setTimeout(function () { if (life) { layoutLife(life); life.classList.add('is-drawn'); } }, 420));
    timers.push(window.setTimeout(function () { if (vine) vine.classList.add('is-grown'); }, 520));
  }

  document.addEventListener('necro:report', function (e) {
    if (!e.detail || !e.detail.body) return;
    e.preventDefault();
    render(e.detail.repo, e.detail.body);
  });
  document.addEventListener('necro:report-close', function () {
    timers.forEach(window.clearTimeout);
    timers = [];
    active = null;
  });
})();
