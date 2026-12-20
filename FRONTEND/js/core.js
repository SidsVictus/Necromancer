/* ==========================================================================
   Necromancer core
   The window.Necro namespace and every behaviour shared across sections:
   data access, formatters, card and vine generators, scroll and reveal
   helpers, nav, depth gauge, drawer shell, and the hero.

   Load order (all defer): data/repos.js, js/config.js, core.js, report.js,
   descent.js, feed.js, summon.js, rite.js, footer.js. data/pool.js is
   injected later, on demand. Everything here is ready by the time the
   section scripts run, so they can call Necro.* at the top level.
   ========================================================================== */
(function () {
  'use strict';

  var doc = document;
  var root = doc.documentElement;
  var win = window;
  var noop = function () {};

  /* ------------------------------------------------------------------------
     Data (defensive: data/repos.js may be missing or partial)
     ------------------------------------------------------------------------ */

  var DEFAULT_SUGGESTIONS = [
    'arbitrary-precision math for Python',
    'awk, but fast',
    'split Chinese text into words'
  ];
  var DEFAULT_FACTS = { exhumed: 5040, languages: 5 };

  var data = (win.NECRO_DATA && typeof win.NECRO_DATA === 'object') ? win.NECRO_DATA : {};
  if (!Array.isArray(data.repos)) data.repos = [];
  if (!Array.isArray(data.domains)) data.domains = [];
  if (!Array.isArray(data.suggestions) || !data.suggestions.length) data.suggestions = DEFAULT_SUGGESTIONS.slice();
  if (!data.feed || typeof data.feed !== 'object') data.feed = {};
  if (!Array.isArray(data.feed.picks)) data.feed.picks = [];
  if (!data.feed.byDomain || typeof data.feed.byDomain !== 'object') data.feed.byDomain = {};
  if (!data.ledger || typeof data.ledger !== 'object') data.ledger = {};
  win.NECRO_DATA = data;

  var repoIndex = null;
  var repoIndexSize = -1;
  /* Repos that are not in data/repos.js: the search pool and API answers. Looked up second,
     so they can open in the drawer without ever reaching the feed's own fallbacks. */
  var extraRepos = Object.create(null);

  function repo(id) {
    if (id == null) return null;
    if (!repoIndex || repoIndexSize !== data.repos.length) {
      repoIndex = Object.create(null);
      data.repos.forEach(function (r) {
        if (!r) return;
        if (r.id) repoIndex[r.id] = r;
        if (r.full_name) repoIndex[r.full_name] = r;
      });
      repoIndexSize = data.repos.length;
    }
    return repoIndex[id] || extraRepos[id] || null;
  }

  /* Same rule as the exporter's repo_slug: lowercase, every run of other characters becomes "-". */
  function slugOf(fullName) {
    return String(fullName || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
  }

  /* addRepos(list) registers repos for Necro.repo(); returns the ones it accepted. */
  function addRepos(list) {
    var out = [];
    (Array.isArray(list) ? list : []).forEach(function (r) {
      if (!r || typeof r !== 'object' || !(r.id || r.full_name)) return;
      if (!r.id) r.id = slugOf(r.full_name);
      if (!repo(r.id)) extraRepos[r.id] = r;
      if (r.full_name && !repo(r.full_name)) extraRepos[r.full_name] = r;
      out.push(repo(r.id));
    });
    return out;
  }

  /* Today's date in UTC as "YYYY-MM-DD": the day the daily picks are keyed by. */
  function todayUTC() { return new Date().toISOString().slice(0, 10); }

  function domain(id) {
    for (var i = 0; i < data.domains.length; i++) {
      if (data.domains[i] && data.domains[i].id === id) return data.domains[i];
    }
    return null;
  }

  /* Ledger keys are owned by the Data agent; read a number from the first key that has one. */
  function ledgerNumber(keys, fallback) {
    var L = data.ledger;
    for (var i = 0; i < keys.length; i++) {
      var v = keys[i].split('.').reduce(function (o, k) { return o == null ? o : o[k]; }, L);
      if (typeof v === 'number' && isFinite(v)) return v;
      if (typeof v === 'string' && /^\d[\d,]*$/.test(v)) return +v.replace(/,/g, '');
      if (Array.isArray(v) && v.length) return v.length;
      if (v && typeof v === 'object' && !Array.isArray(v)) {
        var n = Object.keys(v).length;
        if (n) return n;
      }
    }
    return fallback;
  }

  /* ------------------------------------------------------------------------
     The optional API (js/config.js). Blank means static mode.
     ------------------------------------------------------------------------ */

  var config = (win.NECRO_CONFIG && typeof win.NECRO_CONFIG === 'object') ? win.NECRO_CONFIG : {};
  var apiBase = typeof config.api === 'string' ? config.api.trim().replace(/\/+$/, '') : '';
  var API_TIMEOUT = 4000;

  /* api(path, params, {timeout, signal}) -> Promise of the parsed JSON.
     Rejects on a network error, a non-2xx status, bad JSON or a slow answer, so every caller
     can simply keep what it already shows. Never rejects into the console unhandled. */
  function api(path, params, opts) {
    opts = opts || {};
    if (!apiBase || !win.fetch) return Promise.reject(new Error('static mode'));
    var qs = [];
    Object.keys(params || {}).forEach(function (k) {
      var v = params[k];
      if (v != null && v !== '') qs.push(encodeURIComponent(k) + '=' + encodeURIComponent(v));
    });
    var url = apiBase + path + (qs.length ? '?' + qs.join('&') : '');
    var ctrl = typeof win.AbortController === 'function' ? new AbortController() : null;
    if (ctrl && opts.signal) {
      if (opts.signal.aborted) ctrl.abort();
      else opts.signal.addEventListener('abort', function () { ctrl.abort(); });
    }
    return new Promise(function (resolve, reject) {
      var timer = win.setTimeout(function () {
        if (ctrl) ctrl.abort();
        reject(new Error('timeout'));
      }, opts.timeout || API_TIMEOUT);
      win.fetch(url, { headers: { Accept: 'application/json' }, signal: ctrl ? ctrl.signal : undefined })
        .then(function (res) {
          if (!res.ok) throw new Error('HTTP ' + res.status);
          return res.json();
        })
        .then(function (json) { win.clearTimeout(timer); resolve(json); },
              function (err) { win.clearTimeout(timer); reject(err); });
    });
  }

  /* ------------------------------------------------------------------------
     The search pool (data/pool.js): every repo worth finding, loaded on the
     first sign of a search (focus on a search box) or when the page is idle.
     Until it arrives, or if it never does, search uses data/repos.js alone.
     ------------------------------------------------------------------------ */

  var POOL_SRC = 'data/pool.js';
  var pool = { state: 'idle', repos: null, waiters: [] };

  function poolSettle(state, list) {
    pool.state = state;
    pool.repos = list;
    var waiters = pool.waiters;
    pool.waiters = [];
    waiters.forEach(function (fn) { try { fn(list); } catch (e) { win.setTimeout(function () { throw e; }); } });
  }

  function poolArrived() {
    var P = win.NECRO_POOL;
    var list = P && Array.isArray(P.repos) ? addRepos(P.repos) : [];
    if (list.length) poolSettle('ready', list);
    else poolSettle('missing', null);
  }

  /* Only the exporter's data comes with a pool; asking for a file that is not there would
     put a 404 in the console of the hand-made sample. */
  var poolExpected = data.source === 'corpus' || data.pool === true;

  function loadPool() {
    if (pool.state !== 'idle') return;
    if (win.NECRO_POOL) { poolArrived(); return; }
    if (!poolExpected) { poolSettle('missing', null); return; }
    pool.state = 'loading';
    var s = doc.createElement('script');
    s.src = POOL_SRC;
    s.async = true;
    s.onload = poolArrived;
    s.onerror = function () { poolSettle('missing', null); };
    (doc.head || doc.documentElement).appendChild(s);
  }

  /* whenPool(fn): fn(repos) once the pool is in; fn(null) if it is missing. */
  function whenPool(fn) {
    if (pool.state === 'ready' || pool.state === 'missing') { win.setTimeout(function () { fn(pool.repos); }, 0); return; }
    pool.waiters.push(fn);
  }

  function initPool() {
    /* Intent: any search box gets focus. */
    doc.addEventListener('focusin', function (e) {
      if (e.target && e.target.matches && e.target.matches('input[type="search"]')) loadPool();
    });
    /* Idle: after load, unless an API does the searching or the visitor asked to save data. */
    var conn = win.navigator && win.navigator.connection;
    if (apiBase || (conn && conn.saveData)) return;
    function idle() {
      if (typeof win.requestIdleCallback === 'function') win.requestIdleCallback(loadPool, { timeout: 4000 });
      else win.setTimeout(loadPool, 1500);
    }
    if (doc.readyState === 'complete') idle();
    else win.addEventListener('load', idle);
  }

  /* ------------------------------------------------------------------------
     Chip rows of any length (feed domains, Summon languages).
     chipRow(container, {items:[{key,label,html?}], selected, attr, className, max, onSelect})
     Shows the first `max` chips; the rest sit behind a "+N more" toggle so a row
     of sixty machine-made names stays one tidy line until asked for. Every visible
     chip is a plain tab stop. Returns {select(key), update(items), get expanded}.
     ------------------------------------------------------------------------ */

  function chipRow(container, opts) {
    var items = [];
    var selected = opts.selected == null ? '' : String(opts.selected);
    var expanded = false;
    var attr = opts.attr || 'data-key';
    var max = opts.max || 8;

    function chip(it) {
      return '<button type="button" class="chip' + (opts.className ? ' ' + opts.className : '') + '" ' + attr + '="' + esc(it.key) + '"' +
        ' aria-pressed="' + (it.key === selected ? 'true' : 'false') + '">' + (it.html || esc(it.label)) + '</button>';
    }

    function render() {
      var over = items.length > max + 1;   // never hide a single chip behind a toggle
      var html = items.map(chip).join('');
      if (over) {
        html += '<button type="button" class="chip chip--more" aria-expanded="false" data-chip-more>' +
          '<span class="chip--more__label"></span></button>';
      }
      container.innerHTML = html;
      paint();
    }

    function paint() {
      var btns = container.querySelectorAll('button[' + attr + ']');
      var over = items.length > max + 1;
      var hiddenCount = 0;
      Array.prototype.forEach.call(btns, function (b, i) {
        var key = b.getAttribute(attr);
        b.setAttribute('aria-pressed', key === selected ? 'true' : 'false');
        /* the chosen chip always stays in view, even when collapsed */
        var hide = over && !expanded && i >= max && key !== selected;
        b.hidden = hide;
        if (hide) hiddenCount++;
      });
      var more = container.querySelector('[data-chip-more]');
      if (more) {
        more.setAttribute('aria-expanded', String(expanded));
        more.querySelector('.chip--more__label').textContent = expanded ? 'Fewer' : '+' + hiddenCount + ' more';
      }
    }

    container.addEventListener('click', function (e) {
      var more = e.target.closest('[data-chip-more]');
      if (more) {
        expanded = !expanded;
        paint();
        return;
      }
      var b = e.target.closest('button[' + attr + ']');
      if (!b || !container.contains(b)) return;
      var key = b.getAttribute(attr);
      if (opts.onSelect) opts.onSelect(key, b);
    });

    var api = {
      update: function (next) { items = (next || []).filter(function (it) { return it && it.key != null; }); render(); },
      select: function (key) { selected = key == null ? '' : String(key); paint(); },
      get expanded() { return expanded; },
      get size() { return items.length; }
    };
    api.update(opts.items);
    return api;
  }

  /* ------------------------------------------------------------------------
     Small utilities
     ------------------------------------------------------------------------ */

  function clamp(v, a, b) { return v < a ? a : v > b ? b : v; }
  function lerp(a, b, t) { return a + (b - a) * t; }

  var ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  function esc(s) { return s == null ? '' : String(s).replace(/[&<>"']/g, function (c) { return ESC[c]; }); }

  /* FNV-1a: string or number -> unsigned 32-bit seed. */
  function hash(v) {
    if (typeof v === 'number' && isFinite(v)) return (Math.floor(v) >>> 0) || 1;
    var s = String(v == null ? '' : v);
    var h = 2166136261;
    for (var i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return h >>> 0;
  }

  /* Mulberry32: seeded PRNG returning floats in [0, 1). Same seed, same sequence. */
  function rng(seed) {
    var a = hash(seed);
    return function () {
      a = (a + 0x6D2B79F5) >>> 0;
      var t = a;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function toEls(target) {
    if (!target) return [];
    if (typeof target === 'string') return Array.prototype.slice.call(doc.querySelectorAll(target));
    if (target.nodeType === 1) return [target];
    return Array.prototype.slice.call(target);
  }

  function byId(id) { return doc.getElementById(id); }

  /* ------------------------------------------------------------------------
     Formatters
     ------------------------------------------------------------------------ */

  var DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

  function parseDate(s) {
    if (s instanceof Date) return s.getTime();
    if (s == null || s === '') return NaN;
    s = String(s);
    return Date.parse(/^\d{4}-\d{2}-\d{2}$/.test(s) ? s + 'T00:00:00Z' : s);
  }

  function trimZero(s) { return s.replace(/\.0$/, ''); }

  var fmt = {
    /* 1791 -> "1.8k", 140 -> "140", 23456 -> "23.5k", 1200000 -> "1.2M" */
    stars: function (n) {
      n = Math.max(0, +n || 0);
      if (n < 1000) return String(Math.round(n));
      if (n < 99950) return trimZero((n / 1000).toFixed(1)) + 'k';
      if (n < 999500) return Math.round(n / 1000) + 'k';
      return trimZero((n / 1e6).toFixed(1)) + 'M';
    },
    /* 5040 -> "5,040" */
    num: function (n) { return (+n || 0).toLocaleString('en-US'); },
    /* "2011-03-29" -> "2011" */
    year: function (d) {
      var m = /^(\d{4})/.exec(String(d == null ? '' : d));
      if (m) return m[1];
      var t = parseDate(d);
      return isNaN(t) ? '' : String(new Date(t).getUTCFullYear());
    },
    /* "2011-03-29" -> "29 March 2011" */
    date: function (d) {
      var t = parseDate(d);
      if (isNaN(t)) return '';
      var x = new Date(t);
      return x.getUTCDate() + ' ' + MONTHS[x.getUTCMonth()] + ' ' + x.getUTCFullYear();
    },
    /* today -> "Friday 4 December 2026" (local time) */
    dateline: function (d) {
      var x = d ? new Date(parseDate(d)) : new Date();
      if (isNaN(x.getTime())) x = new Date();
      return DAYS[x.getDay()] + ' ' + x.getDate() + ' ' + MONTHS[x.getMonth()] + ' ' + x.getFullYear();
    },
    /* -> { days, months, years, label, dormant }; dormant = more than 365 days */
    since: function (d) {
      var t = parseDate(d);
      if (isNaN(t)) return { days: NaN, months: NaN, years: NaN, label: 'unknown', dormant: false };
      var days = Math.max(0, Math.floor((Date.now() - t) / 864e5));
      var months = Math.floor(days / 30.44);
      var years = Math.floor(days / 365.25);
      var label;
      if (days < 7) label = 'this week';
      else if (days < 14) label = 'last week';
      else if (days < 31) label = Math.floor(days / 7) + ' weeks ago';
      else if (days < 365) {
        var m = clamp(Math.round(days / 30.44), 1, 11);
        label = m === 1 ? 'a month ago' : m + ' months ago';
      } else label = years <= 1 ? 'a year ago' : years + ' years ago';
      return { days: days, months: months, years: years, label: label, dormant: days > 365 };
    }
  };

  /* ------------------------------------------------------------------------
     Archivist states
     ------------------------------------------------------------------------ */

  var STATES = {
    tended:     { label: 'Alive',      note: 'someone still looks after it',  verdict: 'Alive, and good to use.' },
    finished:   { label: 'Finished',   note: 'it does its job and needs nothing more, so old is fine',  verdict: 'Finished, and good to use.' },
    unexamined: { label: 'Not checked', note: 'we have not read this one, so we are not going to guess', verdict: 'Not checked yet.' }
  };

  /* repo object or raw status string -> "tended" | "finished" | "unexamined" */
  function stateOf(r) {
    var s = typeof r === 'string' ? r : (r && r.status);
    s = String(s || '').toUpperCase();
    if (s === 'MAINTAINED' || s === 'TENDED') return 'tended';
    if (s === 'COMPLETE' || s === 'FINISHED') return 'finished';
    return 'unexamined';
  }

  /* ------------------------------------------------------------------------
     Markup generators: seal, meta, headstone, sprout
     ------------------------------------------------------------------------ */

  var GLYPHS = {
    tended: '<svg class="seal__glyph" viewBox="0 0 12 12" aria-hidden="true" focusable="false">' +
      '<path d="M6 11.2V5.6" fill="none" stroke="currentColor" stroke-width="1.1" stroke-linecap="round"/>' +
      '<path d="M6 7C5.9 4.6 4.3 3.2 1.6 3.3 1.7 5.8 3.4 7.2 6 7Z" fill="currentColor"/>' +
      '<path d="M6 5.4C6.1 3 7.7 1.4 10.5 1.4 10.4 4 8.7 5.5 6 5.4Z" fill="currentColor"/></svg>',
    finished: '<svg class="seal__glyph" viewBox="0 0 12 12" aria-hidden="true" focusable="false">' +
      '<path d="M1.8 10.2C1.6 5.6 4.6 2 10.6 1.4 10.4 7.2 6.8 10.4 1.8 10.2Z" fill="currentColor"/>' +
      '<path d="M2.4 9.6C4.4 7.4 6.2 5.6 8.4 3.6" fill="none" stroke="#F4EAD7" stroke-width=".8" stroke-linecap="round"/></svg>',
    unexamined: '<svg class="seal__glyph" viewBox="0 0 12 12" aria-hidden="true" focusable="false">' +
      '<circle cx="6" cy="6" r="3.7" fill="none" stroke="currentColor" stroke-width="1.1" stroke-dasharray="1.7 1.5"/></svg>'
  };

  /* seal(stateOrRepo, {size:'l'}) -> '<span class="seal" data-state="...">...</span>' */
  function seal(s, opts) {
    opts = opts || {};
    var st = (s === 'tended' || s === 'finished' || s === 'unexamined') ? s : stateOf(s);
    return '<span class="seal' + (opts.size === 'l' ? ' seal--l' : '') + '" data-state="' + st + '">' +
      GLYPHS[st] + '<span class="seal__label">' + STATES[st].label + '</span></span>';
  }

  /* meta(repo, {lang, stars, born, touched}) -> '<span class="meta">...</span>' (each part on by default) */
  function meta(r, opts) {
    opts = opts || {};
    if (!r) return '';
    var parts = [];
    if (opts.lang !== false && r.language) {
      parts.push('<span class="meta__lang"><span class="lang-dot" data-lang="' + esc(r.language) + '"></span>' + esc(r.language) + '</span>');
    }
    if (opts.stars !== false && r.stars != null) {
      parts.push('<span class="meta__stars">' + fmt.stars(r.stars) + ' stars</span>');
    }
    if (opts.born !== false && r.created) {
      parts.push('<span class="meta__born">born ' + fmt.year(r.created) + '</span>');
    }
    if (opts.touched !== false && r.last_push) {
      var s = fmt.since(r.last_push);
      parts.push('<span class="meta__touched' + (s.dormant ? ' meta__dormant' : '') + '">updated ' + s.label + '</span>');
    }
    return '<span class="meta">' + parts.join('') + '</span>';
  }

  function splitName(r) {
    var full = String(r.full_name || '');
    var cut = full.indexOf('/');
    return {
      owner: r.owner || (cut > -1 ? full.slice(0, cut) : ''),
      name: r.name || (cut > -1 ? full.slice(cut + 1) : full)
    };
  }

  /* Escaped text with `backtick` spans (as GitHub descriptions write code) set as <code>. */
  function prose(s) {
    return esc(s).replace(/`([^`]+)`/g, '<code>$1</code>');
  }

  /* The description to show under the epitaph, or '' when it only says the epitaph again
     (the epitaph is often the description cleaned up, so both would read the same). */
  function descOf(r) {
    var d = r && r.description ? String(r.description) : '';
    if (!d || !r.epitaph) return d;
    var seen = Object.create(null);
    var mark = function (t) { (String(t || '').toLowerCase().match(/[a-z0-9]+/g) || []).forEach(function (w) { seen[w] = true; }); };
    mark(r.epitaph);
    mark(String(r.name || r.full_name || '').replace(/([a-z0-9])([A-Z])/g, '$1 $2'));
    var fresh = (d.toLowerCase().match(/[a-z0-9]+/g) || []).filter(function (w) { return !seen[w]; });
    return fresh.length ? d : '';
  }

  /* headstone(repoOrId, opts) -> HTML string of a <button class="headstone">.
     opts: size ('l'), vine (default true), desc (default true), domain (default false),
           reveal (adds .reveal), index (sets --i for stagger), className.
     The foot holds two centred .meta lines (language, stars, born / last touched) so a
     wrapped row never starts with a separator. */
  function headstone(r, opts) {
    if (typeof r === 'string') r = repo(r);
    if (!r) return '';
    opts = opts || {};
    var st = stateOf(r);
    var nm = splitName(r);
    var seed = hash(r.id || r.full_name);
    var side = (seed & 1) ? 'right' : 'left';
    var big = opts.size === 'l';
    var cls = 'headstone' + (big ? ' headstone--l' : '') + (opts.reveal ? ' reveal' : '') + (opts.className ? ' ' + opts.className : '');
    var style = opts.index != null ? ' style="--i:' + (+opts.index || 0) + '"' : '';
    var dom = opts.domain ? domain(r.domain) : null;

    return '<button type="button" class="' + cls + '" data-repo-id="' + esc(r.id || r.full_name) + '" data-state="' + st + '"' + style + ' aria-haspopup="dialog">' +
      (opts.vine === false ? '' :
        '<span class="headstone__vine headstone__vine--' + side + '" aria-hidden="true">' +
          vine({ height: big ? 320 : 210, width: big ? 40 : 30, side: side, seed: seed, leaves: big ? 7 : 4, lean: 4 }) +
        '</span>') +
      '<span class="headstone__seal">' + seal(st) + '</span>' +
      (dom ? '<span class="headstone__domain">' + esc(dom.name) + '</span>' : '') +
      '<span class="headstone__name">' + (nm.owner ? '<span class="headstone__owner">' + esc(nm.owner) + '/</span><wbr>' : '') + esc(nm.name) + '</span>' +
      (r.epitaph ? '<span class="headstone__epitaph">' + esc(r.epitaph) + '</span>' : '') +
      (opts.desc !== false && descOf(r) ? '<span class="headstone__desc">' + prose(descOf(r)) + '</span>' : '') +
      '<span class="headstone__foot">' + meta(r, { touched: false }) + meta(r, { lang: false, stars: false, born: false }) + '</span>' +
      '</button>';
  }

  /* The small sprout used at the start of underline fields (seed at rest, unfurls on focus). */
  function sprout() {
    return '<svg viewBox="0 0 18 26" aria-hidden="true" focusable="false">' +
      '<path class="sprout__stem" pathLength="1" d="M9 24.5C9.2 20 8.6 15.6 9 10.4"/>' +
      '<path class="sprout__leaf sprout__leaf--l" d="M9 14C8.5 10.4 5.7 8.4 1.8 8.8 2.4 12.5 5.3 14.4 9 14Z"/>' +
      '<path class="sprout__leaf sprout__leaf--r" d="M9 11C9.5 7.4 12.3 5.3 16.3 5.7 15.6 9.5 12.7 11.4 9 11Z"/>' +
      '<circle class="sprout__seed" cx="9" cy="24.2" r="1.7"/></svg>';
  }

  /* ------------------------------------------------------------------------
     Vine generator
     vine({height, width, side, leaves, seed, lean, curl, tendrils, stroke, rotate, className})
     Returns an SVG string. Deterministic for a given seed. The stem is one
     smooth path (Catmull-Rom through swaying nodes, ending in a spiral curl),
     drawn in with stroke-dashoffset when .is-grown is added; leaves carry
     --d (0..1, how far along the stem they sit) so they open as it passes.
     ------------------------------------------------------------------------ */

  function f1(n) { return Math.round(n * 10) / 10; }

  /* Catmull-Rom through points -> cubic segments [p1, c1, c2, p2] */
  function catmull(p) {
    var segs = [];
    for (var i = 0; i < p.length - 1; i++) {
      var p0 = p[i - 1] || p[i], p1 = p[i], p2 = p[i + 1], p3 = p[i + 2] || p2;
      segs.push([
        p1,
        [p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6],
        [p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6],
        p2
      ]);
    }
    return segs;
  }
  function segsToD(segs) {
    if (!segs.length) return '';
    var d = 'M' + f1(segs[0][0][0]) + ' ' + f1(segs[0][0][1]);
    segs.forEach(function (s) {
      d += 'C' + f1(s[1][0]) + ' ' + f1(s[1][1]) + ' ' + f1(s[2][0]) + ' ' + f1(s[2][1]) + ' ' + f1(s[3][0]) + ' ' + f1(s[3][1]);
    });
    return d;
  }
  function bez(s, t) {
    var u = 1 - t;
    return [
      u * u * u * s[0][0] + 3 * u * u * t * s[1][0] + 3 * u * t * t * s[2][0] + t * t * t * s[3][0],
      u * u * u * s[0][1] + 3 * u * u * t * s[1][1] + 3 * u * t * t * s[2][1] + t * t * t * s[3][1]
    ];
  }
  function bezTan(s, t) {
    var u = 1 - t;
    return [
      3 * u * u * (s[1][0] - s[0][0]) + 6 * u * t * (s[2][0] - s[1][0]) + 3 * t * t * (s[3][0] - s[2][0]),
      3 * u * u * (s[1][1] - s[0][1]) + 6 * u * t * (s[2][1] - s[1][1]) + 3 * t * t * (s[3][1] - s[2][1])
    ];
  }
  function segLen(s) {
    var L = 0, prev = s[0];
    for (var i = 1; i <= 12; i++) {
      var q = bez(s, i / 12);
      L += Math.hypot(q[0] - prev[0], q[1] - prev[1]);
      prev = q;
    }
    return L;
  }
  /* Spiral points from a start point, turning toward dir (+1 right / -1 left). */
  function spiral(start, heading, radius, dir, turns, steps) {
    var perp = [-heading[1] * dir, heading[0] * dir];
    var c = [start[0] + perp[0] * radius, start[1] + perp[1] * radius];
    var a0 = Math.atan2(start[1] - c[1], start[0] - c[0]);
    var out = [];
    for (var k = 1; k <= steps; k++) {
      var t = k / steps;
      var a = a0 + dir * t * turns * Math.PI * 2;
      var r = radius * (1 - .74 * t);
      out.push([c[0] + Math.cos(a) * r, c[1] + Math.sin(a) * r]);
    }
    return out;
  }
  function norm(v) { var l = Math.hypot(v[0], v[1]) || 1; return [v[0] / l, v[1] / l]; }

  function vine(o) {
    o = o || {};
    var H = Math.max(40, +o.height || 240);
    var rand = rng(o.seed == null ? 7 : o.seed);
    var W = +o.width || Math.max(36, H * .3);
    var side = o.side === 'right' ? 'right' : 'left';
    var lean = +o.lean || 0;
    var sw = +o.stroke || clamp(H / 130, 1.3, 2.6);
    var curl = o.curl !== false;
    var sc = clamp(H / 230, .62, 1.6);               // leaf scale
    var nLeaves = o.leaves == null ? Math.max(2, Math.round(H / 46)) : Math.max(0, o.leaves | 0);

    /* 1. Stem nodes, base (0, H) up to the top. Sway grows with height; the top eases toward lean. */
    var curlR = curl ? clamp(H * .05, 5, 16) : 0;
    var topY = curl ? curlR * 2.3 + 2 : 2;
    var n = Math.max(3, Math.round(H / 52));
    var amp = W * (.14 + rand() * .1);
    var turns = .65 + rand() * .55;
    var phase = rand() * Math.PI * 2;
    var base = Math.sin(phase) * amp * .4;
    var pts = [];
    for (var i = 0; i <= n; i++) {
      var t = i / n;
      var x = Math.sin(phase + t * turns * Math.PI * 2) * amp * (.4 + .6 * t) - base + lean * t * t;
      if (i > 0) x += (rand() - .5) * amp * .3;
      pts.push([x, H - t * (H - topY)]);
    }

    /* 2. Terminal curl: a tightening spiral that turns inward (toward +x before mirroring). */
    var stemCount = pts.length - 1;
    if (curl) {
      var top = pts[pts.length - 1];
      var heading = norm([top[0] - pts[pts.length - 2][0], top[1] - pts[pts.length - 2][1]]);
      pts = pts.concat(spiral(top, heading, curlR, 1, .85 + rand() * .25, 8));
    }

    var segs = catmull(pts);
    var lens = segs.map(segLen);
    var total = lens.reduce(function (a, b) { return a + b; }, 0) || 1;
    var cum = [0];
    for (var j = 0; j < lens.length; j++) cum.push(cum[j] + lens[j]);

    /* u in 0..1 along the stem (not the curl) -> point, heading angle, and fraction of the whole path */
    function at(u) {
      var g = clamp(u, 0, .9999) * stemCount;
      var si = Math.floor(g), lt = g - si;
      var s = segs[si];
      var p = bez(s, lt), tg = bezTan(s, lt);
      return { p: p, ang: Math.atan2(tg[1], tg[0]) * 180 / Math.PI, d: (cum[si] + lens[si] * lt) / total };
    }

    var minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    function grow(x, y, r) {
      r = r || 0;
      if (x - r < minX) minX = x - r; if (x + r > maxX) maxX = x + r;
      if (y - r < minY) minY = y - r; if (y + r > maxY) maxY = y + r;
    }
    pts.forEach(function (p) { grow(p[0], p[1], sw); });

    /* 3. Leaves: alternate sides, smaller toward the tip, a pair crowning the top like the mark. */
    var leafSpecs = [];
    var sideSign = rand() < .5 ? 1 : -1;
    for (var k = 0; k < nLeaves; k++) {
      var u = .14 + .74 * (k + .5 + (rand() - .5) * .55) / nLeaves;
      leafSpecs.push({ u: u, sg: sideSign, size: 1 - .32 * u });
      sideSign = -sideSign;
    }
    if (curl && nLeaves >= 2) {
      leafSpecs.push({ u: .965, sg: 1, size: .62 });
      leafSpecs.push({ u: .94, sg: -1, size: .55 });
    }

    var leavesOut = leafSpecs.map(function (L) {
      var a = at(L.u);
      var len = (19 + rand() * 9) * sc * L.size;
      var w = len * (.4 + rand() * .08);
      var st = len * .2;
      var ang = a.ang + L.sg * (46 + rand() * 20);
      var sg = L.sg;
      grow(a.p[0], a.p[1], st + len + 1);
      var blade = 'M' + f1(st) + ' 0' +
        'C' + f1(st + len * .2) + ' ' + f1(-w * 1.12 * sg) + ' ' + f1(st + len * .64) + ' ' + f1(-w * 1.02 * sg) + ' ' + f1(st + len) + ' ' + f1(w * .1 * sg) +
        'C' + f1(st + len * .62) + ' ' + f1(w * .74 * sg) + ' ' + f1(st + len * .22) + ' ' + f1(w * .78 * sg) + ' ' + f1(st) + ' 0Z';
      var rib = 'M' + f1(st) + ' 0Q' + f1(st + len * .45) + ' ' + f1(-w * .08 * sg) + ' ' + f1(st + len * .84) + ' ' + f1(w * .05 * sg);
      return '<g transform="translate(' + f1(a.p[0]) + ' ' + f1(a.p[1]) + ') rotate(' + f1(ang) + ')">' +
        '<g class="vine__leaf' + (rand() < .38 ? ' vine__leaf--lit' : '') + '" style="--d:' + a.d.toFixed(3) + '">' +
        '<path class="vine__stalk" d="M0 0L' + f1(st + .5) + ' 0"/>' +
        '<path class="vine__blade" d="' + blade + '"/>' +
        '<path class="vine__rib" d="' + rib + '"/></g></g>';
    }).join('');

    /* 4. Tendrils: thin curls off the stem, opposite the leaves. */
    var nT = o.tendrils != null ? (o.tendrils | 0) : (H > 150 ? 1 + (rand() < .45 ? 1 : 0) : 0);
    var tendrilsOut = '';
    for (var q = 0; q < nT; q++) {
      var tu = .3 + rand() * .45;
      var ta = at(tu);
      var tsg = rand() < .5 ? 1 : -1;
      var rad = (ta.ang + tsg * (62 + rand() * 18)) * Math.PI / 180;
      var dir = [Math.cos(rad), Math.sin(rad)];
      var tl = (10 + rand() * 9) * sc;
      var mid = [ta.p[0] + dir[0] * tl * .55 - dir[1] * tl * .12 * tsg, ta.p[1] + dir[1] * tl * .55 + dir[0] * tl * .12 * tsg];
      var end = [ta.p[0] + dir[0] * tl, ta.p[1] + dir[1] * tl];
      var tp = [ta.p, mid, end].concat(spiral(end, norm([end[0] - mid[0], end[1] - mid[1]]), (3 + rand() * 2) * sc, -tsg, 1.05, 7));
      tp.forEach(function (p) { grow(p[0], p[1], 1); });
      tendrilsOut += '<path class="vine__tendril" pathLength="1" stroke-width="' + f1(Math.max(.9, sw * .55)) + '" style="--d:' + ta.d.toFixed(3) + '" d="' + segsToD(catmull(tp)) + '"/>';
    }

    /* 5. Assemble. side "right" mirrors the plant so it curls the other way; rotate (degrees,
          clockwise) turns the whole plant, e.g. 90 makes it creep rightward from its base.
          The viewBox is the transformed bounding box, so the SVG is always tight. */
    var mirror = side === 'right';
    var rot = (+o.rotate || 0) * Math.PI / 180;
    var cs = Math.cos(rot), sn = Math.sin(rot);
    var bx = [Infinity, -Infinity], by = [Infinity, -Infinity];
    [[minX, minY], [maxX, minY], [minX, maxY], [maxX, maxY]].forEach(function (c) {
      var x = mirror ? -c[0] : c[0];
      var X = x * cs - c[1] * sn, Y = x * sn + c[1] * cs;
      bx[0] = Math.min(bx[0], X); bx[1] = Math.max(bx[1], X);
      by[0] = Math.min(by[0], Y); by[1] = Math.max(by[1], Y);
    });
    var pad = 1;
    var vw = bx[1] - bx[0] + pad * 2;
    var vh = by[1] - by[0] + pad * 2;
    var box = f1(bx[0] - pad) + ' ' + f1(by[0] - pad) + ' ' + f1(vw) + ' ' + f1(vh);
    var tf = (rot ? 'rotate(' + f1(+o.rotate) + ')' : '') + (mirror ? ' scale(-1 1)' : '');
    var body = '<path class="vine__stem" pathLength="1" stroke-width="' + f1(sw) + '" d="' + segsToD(segs) + '"/>' + tendrilsOut + leavesOut;

    return '<svg class="vine vine--' + side + (o.className ? ' ' + esc(o.className) : '') + '" xmlns="http://www.w3.org/2000/svg"' +
      ' viewBox="' + box + '" width="' + Math.ceil(vw) + '" height="' + Math.ceil(vh) + '"' +
      ' aria-hidden="true" focusable="false">' +
      (tf ? '<g transform="' + tf.trim() + '">' + body + '</g>' : body) +
      '</svg>';
  }

  /* ------------------------------------------------------------------------
     Observation and scroll
     ------------------------------------------------------------------------ */

  /* observe(target, cb, {once, threshold, rootMargin, root}) -> disconnect()
     cb(entry) receives the IntersectionObserverEntry. With once, cb fires only on entering. */
  function observe(target, cb, opts) {
    opts = opts || {};
    var els = toEls(target);
    if (!els.length) return noop;
    if (!('IntersectionObserver' in win)) {
      els.forEach(function (el) { cb({ isIntersecting: true, intersectionRatio: 1, target: el }); });
      return noop;
    }
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (opts.once) {
          if (!e.isIntersecting) return;
          io.unobserve(e.target);
        }
        cb(e);
      });
    }, {
      root: opts.root || null,
      rootMargin: opts.rootMargin || '0px',
      threshold: opts.threshold == null ? 0 : opts.threshold
    });
    els.forEach(function (el) { io.observe(el); });
    return function () { io.disconnect(); };
  }

  /* onScroll(fn) -> unsubscribe(). fn({y, vh, vw}) runs once now, then at most once per frame
     after scroll or resize. Read layout or write transforms in it; avoid doing both. */
  var scrollSubs = [];
  var scrollQueued = false;
  function scrollState() { return { y: win.pageYOffset || root.scrollTop || 0, vh: win.innerHeight, vw: win.innerWidth }; }
  function scrollFrame() {
    scrollQueued = false;
    var s = scrollState();
    scrollSubs.slice().forEach(function (fn) { fn(s); });
  }
  function queueScroll() {
    if (scrollQueued) return;
    scrollQueued = true;
    win.requestAnimationFrame(scrollFrame);
  }
  win.addEventListener('scroll', queueScroll, { passive: true });
  win.addEventListener('resize', queueScroll);
  function onScroll(fn) {
    scrollSubs.push(fn);
    fn(scrollState());
    return function () {
      var i = scrollSubs.indexOf(fn);
      if (i > -1) scrollSubs.splice(i, 1);
    };
  }

  /* ------------------------------------------------------------------------
     Namespace
     ------------------------------------------------------------------------ */

  var reducedQuery = win.matchMedia ? win.matchMedia('(prefers-reduced-motion: reduce)') : null;

  var Necro = win.Necro = win.Necro || {};
  Necro.data = data;
  Necro.reduced = !!(reducedQuery && reducedQuery.matches);
  if (reducedQuery) {
    var onReduced = function (e) { Necro.reduced = e.matches; };
    if (reducedQuery.addEventListener) reducedQuery.addEventListener('change', onReduced);
    else if (reducedQuery.addListener) reducedQuery.addListener(onReduced);
  }
  Necro.repo = repo;
  Necro.addRepos = addRepos;
  Necro.slug = slugOf;
  Necro.todayUTC = todayUTC;
  Necro.domain = domain;
  Necro.apiOn = !!apiBase;
  Necro.api = api;
  Necro.pool = { load: loadPool, ready: whenPool, get state() { return pool.state; }, get repos() { return pool.repos; } };
  Necro.chipRow = chipRow;
  Necro.ledgerNumber = ledgerNumber;
  Necro.fmt = fmt;
  Necro.states = STATES;
  Necro.stateOf = stateOf;
  Necro.seal = seal;
  Necro.meta = meta;
  Necro.headstone = headstone;
  Necro.vine = vine;
  Necro.sprout = sprout;
  Necro.observe = observe;
  Necro.onScroll = onScroll;
  Necro.esc = esc;
  Necro.prose = prose;
  Necro.descOf = descOf;
  Necro.hash = hash;
  Necro.rng = rng;
  Necro.clamp = clamp;
  Necro.lerp = lerp;
  /* The last hero query, stashed when js/summon.js has not defined Necro.search yet. */
  Necro.pendingQuery = Necro.pendingQuery || null;

  /* ------------------------------------------------------------------------
     Reveal: .reveal elements fade up once on entering the viewport.
     Content rendered later by section scripts is picked up automatically.
     ------------------------------------------------------------------------ */

  var revealIO = null;
  var revealSeen = typeof WeakSet === 'function' ? new WeakSet() : null;

  function show(el) { el.classList.add('is-in'); }

  /* reveal(scope?) registers any unregistered .reveal in scope (default: document). */
  function reveal(scope) {
    scope = scope || doc;
    var list = [];
    if (scope.nodeType === 1 && scope.classList.contains('reveal')) list.push(scope);
    if (scope.querySelectorAll) list = list.concat(Array.prototype.slice.call(scope.querySelectorAll('.reveal')));

    /* Parents with data-reveal-stagger number their .reveal children via --i. */
    var groups = scope.querySelectorAll ? scope.querySelectorAll('[data-reveal-stagger]') : [];
    Array.prototype.forEach.call(groups, function (g) {
      Array.prototype.forEach.call(g.querySelectorAll('.reveal'), function (el, i) {
        if (!el.style.getPropertyValue('--i')) el.style.setProperty('--i', i);
      });
    });

    list.forEach(function (el) {
      if (el.classList.contains('is-in')) return;
      if (revealSeen) { if (revealSeen.has(el)) return; revealSeen.add(el); }
      if (!revealIO || Necro.reduced) show(el);
      else revealIO.observe(el);
    });
  }
  Necro.reveal = reveal;

  function initReveal() {
    if ('IntersectionObserver' in win) {
      revealIO = new IntersectionObserver(function (entries) {
        entries.forEach(function (e) {
          if (e.isIntersecting) { show(e.target); revealIO.unobserve(e.target); }
        });
      }, { rootMargin: '0px 0px -8% 0px', threshold: .12 });
    }
    root.classList.add('reveal-ready');
    reveal(doc);

    if ('MutationObserver' in win) {
      var pending = [];
      var queued = false;
      new MutationObserver(function (records) {
        records.forEach(function (rec) {
          Array.prototype.forEach.call(rec.addedNodes, function (node) {
            if (node.nodeType === 1) pending.push(node);
          });
        });
        if (pending.length && !queued) {
          queued = true;
          win.requestAnimationFrame(function () {
            queued = false;
            var nodes = pending; pending = [];
            nodes.forEach(function (node) { if (node.isConnected) reveal(node); });
          });
        }
      }).observe(doc.body, { childList: true, subtree: true });
    }
  }

  /* ------------------------------------------------------------------------
     Section map: which section the reader is in (nav highlight, depth label)
     ------------------------------------------------------------------------ */

  var SECTIONS = [
    ['top', 'The surface'],
    ['descent', 'The Descent'],
    ['feed', 'The Raising'],
    ['summon', 'Summon'],
    ['rite', 'The Rite'],
    ['ledger', 'The Ledger'],
    ['closing', 'The end']
  ];
  var marks = [];
  var docH = 0;

  function measure() {
    var y = win.pageYOffset || 0;
    marks = [];
    SECTIONS.forEach(function (s) {
      var el = byId(s[0]);
      if (el) marks.push({ id: s[0], label: s[1], top: el.getBoundingClientRect().top + y });
    });
    docH = root.scrollHeight;
  }

  function currentSection(y, vh) {
    var cur = marks[0] || null;
    var line = y + vh * .4;
    for (var i = 0; i < marks.length; i++) {
      if (marks[i].top <= line) cur = marks[i];
    }
    return cur;
  }

  function initMeasure() {
    measure();
    var queued = false;
    function remeasure() {
      if (queued) return;
      queued = true;
      win.requestAnimationFrame(function () { queued = false; measure(); queueScroll(); });
    }
    win.addEventListener('resize', remeasure);
    win.addEventListener('load', remeasure);
    if ('ResizeObserver' in win) new ResizeObserver(remeasure).observe(doc.body);
    if (doc.fonts && doc.fonts.ready) doc.fonts.ready.then(remeasure);
  }

  /* ------------------------------------------------------------------------
     Depth gauge
     Necro.depth.set(text, ratio) takes control (e.g. the Descent, in stars);
     Necro.depth.reset() hands it back to the default: current section name,
     marker at overall page progress.
     ------------------------------------------------------------------------ */

  var depthEl = byId('depth');
  var depthLabel = depthEl && depthEl.querySelector('.depth__label');
  var depthDriven = false;
  var depthText = null;
  var depthRatio = -1;

  function paintDepth(text, ratio) {
    if (!depthEl) return;
    ratio = clamp(+ratio || 0, 0, 1);
    if (Math.abs(ratio - depthRatio) > .0004) {
      depthEl.style.setProperty('--depth-ratio', ratio.toFixed(4));
      depthRatio = ratio;
    }
    if (text != null && text !== depthText && depthLabel) {
      depthLabel.textContent = text;
      depthText = text;
    }
  }

  function depthDefault(s) {
    if (!depthEl || depthDriven) return;
    var cur = currentSection(s.y, s.vh);
    paintDepth(cur ? cur.label : '', s.y / Math.max(1, docH - s.vh));
    depthEl.classList.toggle('is-visible', s.y > s.vh * .5);
  }

  Necro.depth = {
    set: function (text, ratio) {
      if (!depthEl) return;
      depthDriven = true;
      depthEl.classList.add('is-driven', 'is-visible');
      paintDepth(text == null ? null : String(text), ratio == null ? depthRatio : ratio);
    },
    reset: function () {
      if (!depthEl) return;
      depthDriven = false;
      depthEl.classList.remove('is-driven');
      depthDefault(scrollState());
    },
    get driven() { return depthDriven; }
  };

  /* ------------------------------------------------------------------------
     Nav: solid after scroll, active link, mobile menu
     ------------------------------------------------------------------------ */

  function initNav() {
    var nav = byId('nav');
    if (!nav) return;
    var toggle = nav.querySelector('.nav__toggle');
    var panel = byId('nav-links');
    var links = Array.prototype.slice.call(nav.querySelectorAll('[data-nav]'));
    var solid = null;
    var active = null;
    var open = false;

    onScroll(function (s) {
      var isSolid = s.y > 24;
      if (isSolid !== solid) { nav.classList.toggle('is-solid', isSolid); solid = isSolid; }
      var cur = currentSection(s.y, s.vh);
      var id = cur ? cur.id : null;
      if (id !== active) {
        active = id;
        links.forEach(function (a) {
          if (a.getAttribute('data-nav') === id) a.setAttribute('aria-current', 'location');
          else a.removeAttribute('aria-current');
        });
      }
    });

    function setMenu(v, returnFocus) {
      open = v;
      nav.classList.toggle('is-open', v);
      if (toggle) toggle.setAttribute('aria-expanded', String(v));
      if (!v && returnFocus && toggle) toggle.focus();
    }
    if (toggle) toggle.addEventListener('click', function () { setMenu(!open); });
    if (panel) panel.addEventListener('click', function (e) { if (e.target.closest('a')) setMenu(false); });
    doc.addEventListener('keydown', function (e) { if (open && e.key === 'Escape') setMenu(false, true); });
    doc.addEventListener('click', function (e) { if (open && !nav.contains(e.target)) setMenu(false); });
    win.addEventListener('resize', function () { if (open && win.innerWidth > 960) setMenu(false); });
  }

  /* ------------------------------------------------------------------------
     Drawer shell: #report
     openReport(id) fills nothing itself. It dispatches a cancelable
     "necro:report" CustomEvent on document with detail {id, repo, body, el}.
     js/report.js renders into detail.body and calls event.preventDefault().
     If nobody claims the event, a minimal fallback is rendered.
     Any element with [data-report-close] closes the drawer.
     ------------------------------------------------------------------------ */

  var report = byId('report');
  var reportPanel = report && report.querySelector('.report__panel');
  var reportBody = report && report.querySelector('.report__body');
  var reportOpen = false;
  var reportReturn = null;
  var FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

  function focusables() {
    return Array.prototype.filter.call(reportPanel.querySelectorAll(FOCUSABLE), function (el) {
      return el.getClientRects().length > 0;
    });
  }

  function renderFallback(r, body) {
    if (!r) {
      body.innerHTML = '<p class="lede">We could not find that one in the sample.</p>';
      return;
    }
    var nm = splitName(r);
    body.innerHTML = '<div class="report-fallback">' +
      seal(r, { size: 'l' }) +
      '<h3 class="report-fallback__name">' + (nm.owner ? '<span>' + esc(nm.owner) + '/</span>' : '') + esc(nm.name) + '</h3>' +
      (r.epitaph ? '<p class="report-fallback__epitaph">' + esc(r.epitaph) + '</p>' : '') +
      (descOf(r) ? '<p class="report-fallback__desc">' + esc(descOf(r)) + '</p>' : '') +
      meta(r) +
      '<p class="report-fallback__desc">' + esc(STATES[stateOf(r)].verdict) + '</p>' +
      '<div class="report-fallback__actions">' +
        (r.url ? '<a class="btn btn--leaf" href="' + esc(r.url) + '" target="_blank" rel="noopener">Open on GitHub</a>' : '') +
        '<button class="btn" type="button" data-report-close>Close</button>' +
      '</div></div>';
  }

  function onReportKey(e) {
    if (!reportOpen) return;
    if (e.key === 'Escape') { e.preventDefault(); closeReport(); return; }
    if (e.key !== 'Tab') return;
    var list = focusables();
    if (!list.length) { e.preventDefault(); reportPanel.focus(); return; }
    var first = list[0], last = list[list.length - 1];
    var a = doc.activeElement;
    if (e.shiftKey && (a === first || a === reportPanel || !reportPanel.contains(a))) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && (a === last || !reportPanel.contains(a))) { e.preventDefault(); first.focus(); }
  }

  function onReportFocusIn(e) {
    if (reportOpen && !report.contains(e.target)) reportPanel.focus();
  }

  function openReport(id) {
    if (!report || !reportBody) return;
    var r = repo(id);
    reportBody.innerHTML = '';
    reportBody.scrollTop = 0;

    var ev;
    try {
      ev = new CustomEvent('necro:report', { cancelable: true, detail: { id: id, repo: r, body: reportBody, el: report } });
    } catch (err) {
      ev = doc.createEvent('CustomEvent');
      ev.initCustomEvent('necro:report', false, true, { id: id, repo: r, body: reportBody, el: report });
    }
    var unclaimed = doc.dispatchEvent(ev);
    if (unclaimed) renderFallback(r, reportBody);

    if (reportOpen) return;   // already open: content swapped, focus stays put
    reportOpen = true;
    reportReturn = doc.activeElement;
    root.style.setProperty('--sbw', Math.max(0, win.innerWidth - root.clientWidth) + 'px');
    root.classList.add('is-locked');
    report.removeAttribute('inert');
    report.setAttribute('aria-hidden', 'false');
    // next frame so the slide-in transition runs from the closed state
    win.requestAnimationFrame(function () {
      report.classList.add('is-open');
      reportPanel.focus({ preventScroll: true });
    });
    doc.addEventListener('keydown', onReportKey, true);
    doc.addEventListener('focusin', onReportFocusIn);
  }

  function closeReport() {
    if (!report || !reportOpen) return;
    reportOpen = false;
    report.classList.remove('is-open');
    report.setAttribute('aria-hidden', 'true');
    report.setAttribute('inert', '');
    root.classList.remove('is-locked');
    doc.removeEventListener('keydown', onReportKey, true);
    doc.removeEventListener('focusin', onReportFocusIn);
    var back = reportReturn;
    reportReturn = null;
    if (back && typeof back.focus === 'function' && doc.contains(back)) back.focus({ preventScroll: true });
    doc.dispatchEvent(new CustomEvent('necro:report-close'));
  }

  Necro.openReport = openReport;
  Necro.closeReport = closeReport;

  function initDrawer() {
    if (report) report.setAttribute('inert', '');
    /* One delegated handler: any [data-repo-id] opens its report; [data-report-close] closes. */
    doc.addEventListener('click', function (e) {
      if (e.defaultPrevented || e.button !== 0 || !e.target.closest) return;
      if (e.target.closest('[data-report-close]')) { closeReport(); return; }
      var t = e.target.closest('[data-repo-id]');
      if (!t) return;
      if (t.tagName === 'A' && (e.metaKey || e.ctrlKey || e.shiftKey)) return;   // let new-tab clicks through
      e.preventDefault();
      openReport(t.getAttribute('data-repo-id'));
    });
  }

  /* ------------------------------------------------------------------------
     Hero
     ------------------------------------------------------------------------ */

  function initHero() {
    var hero = byId('top');
    if (!hero) return;
    var heroVisible = true;
    observe(hero, function (e) { heroVisible = e.isIntersecting; });

    /* Facts from the ledger (the third fact is a vow, always zero). Rerun when the API's ledger arrives. */
    var factEx = hero.querySelector('[data-fact="exhumed"]');
    var factLang = hero.querySelector('[data-fact="languages"]');
    Necro.refreshFacts = function () {
      if (factEx) factEx.textContent = fmt.num(ledgerNumber(['exhumed', 'repos_exhumed', 'total', 'total_repos', 'repos', 'corpus'], DEFAULT_FACTS.exhumed));
      if (factLang) factLang.textContent = fmt.num(ledgerNumber(['languages', 'language_count', 'languages_count', 'by_language', 'byLanguage'], DEFAULT_FACTS.languages));
    };
    Necro.refreshFacts();

    /* Suggestions under the bar. */
    var list = byId('hero-suggest');
    if (list && data.suggestions.length) {
      list.innerHTML = data.suggestions.slice(0, 3).map(function (q) {
        return '<li><a class="hero__suggest-link" href="#summon" data-query="' + esc(q) + '">' + esc(q) + '</a></li>';
      }).join('');
    }

    var form = hero.querySelector('.hero__form');
    var input = byId('hero-q');

    /* Submit: hand the query to Summon (or stash it), then scroll there. */
    function summon(q) {
      q = String(q || '').trim();
      if (q) {
        if (typeof Necro.search === 'function') Necro.search(q, {});
        else Necro.pendingQuery = q;
      }
      var target = byId('summon');
      if (target) target.scrollIntoView({ behavior: Necro.reduced ? 'auto' : 'smooth', block: 'start' });
    }
    if (form && input) {
      form.addEventListener('submit', function (e) {
        e.preventDefault();
        summon(input.value);
      });
    }
    if (list) {
      list.addEventListener('click', function (e) {
        var a = e.target.closest('[data-query]');
        if (!a) return;
        e.preventDefault();
        if (input) input.value = a.getAttribute('data-query');
        summon(a.getAttribute('data-query'));
      });
    }

    if (input) typePlaceholder(input, data.suggestions, function () { return heroVisible; });

    /* Sprig around "buried": drawn once after the headline has risen. */
    var sprig = hero.querySelector('.hero__sprig');
    if (sprig) {
      sprig.innerHTML = vine({ height: 300, width: 60, side: 'right', rotate: 90, lean: 10, leaves: 6, tendrils: 1, seed: 'buried', stroke: 2.2 });
      var svg = sprig.firstChild;
      win.setTimeout(function () { svg.classList.add('is-grown'); }, Necro.reduced ? 0 : 1500);
    }

    /* Parallax: the art drifts at a third of the scroll speed. */
    var art = hero.querySelector('.hero__art');
    var lastY = -1;
    if (art) {
      onScroll(function (s) {
        if (Necro.reduced) return;
        var y = Math.min(s.y, s.vh * 1.2);
        if (y === lastY) return;
        lastY = y;
        art.style.transform = 'translate3d(0,' + (y * .32).toFixed(1) + 'px,0)';
      });
    }

    initMotes(hero, hero.querySelector('.hero__motes'));
  }

  /* Placeholder that types and erases example queries. Pauses while focused, filled or off-screen. */
  function typePlaceholder(input, list, isVisible) {
    if (!list.length) return;
    if (Necro.reduced) { input.placeholder = list[0]; return; }
    var i = 0, pos = 0, dir = 1;
    input.placeholder = '';
    function tick() {
      var text = list[i];
      if (doc.activeElement === input || input.value || !isVisible() || doc.hidden) {
        input.placeholder = text;
        pos = text.length;
        dir = -1;
        return win.setTimeout(tick, 900);
      }
      if (dir > 0) {
        pos++;
        input.placeholder = text.slice(0, pos);
        if (pos >= text.length) { dir = -1; return win.setTimeout(tick, 2400); }
        return win.setTimeout(tick, 48 + Math.random() * 46);
      }
      pos--;
      input.placeholder = text.slice(0, Math.max(0, pos));
      if (pos <= 0) { dir = 1; i = (i + 1) % list.length; return win.setTimeout(tick, 520); }
      return win.setTimeout(tick, 22);
    }
    win.setTimeout(tick, 1600);
  }

  /* Motes: sparse green fireflies drifting up, denser near the arch on the left.
     The pointer carries a soft lantern that brightens motes near it.
     Pauses when the hero is off-screen or the tab is hidden; DPR capped at 2. */
  function initMotes(hero, canvas) {
    if (!canvas || !canvas.getContext) return;
    var ctx = canvas.getContext('2d');
    if (!ctx) return;
    var dpr = 1, w = 0, h = 0;
    var motes = [];
    var running = false, raf = 0, last = 0, clock = 0;
    var visible = true;
    var lantern = { x: 0, y: 0, on: false, a: 0 };
    var LANTERN_R = 210;

    function sprite(size, stops) {
      var c = doc.createElement('canvas');
      c.width = c.height = size;
      var g = c.getContext('2d');
      var grad = g.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2);
      stops.forEach(function (s) { grad.addColorStop(s[0], s[1]); });
      g.fillStyle = grad;
      g.fillRect(0, 0, size, size);
      return c;
    }
    var dot = sprite(64, [[0, 'rgba(232,255,234,1)'], [.1, 'rgba(196,242,203,.92)'], [.3, 'rgba(155,219,166,.26)'], [.62, 'rgba(116,173,128,.06)'], [1, 'rgba(116,173,128,0)']]);
    var glow = sprite(256, [[0, 'rgba(155,219,166,.13)'], [.4, 'rgba(116,173,128,.05)'], [1, 'rgba(116,173,128,0)']]);

    function spawn(m, initial) {
      /* half cluster toward the arch (left third), half anywhere */
      m.x0 = Math.random() < .5 ? w * Math.pow(Math.random(), 1.5) * .4 : w * Math.random();
      m.y = h * (initial ? .1 + Math.random() * .9 : .45 + Math.random() * .55);
      m.r = .55 + Math.pow(Math.random(), 2.6) * 1.9;
      m.a = .22 + Math.random() * .5;
      m.vy = 4 + Math.random() * 10 + m.r * 3;
      m.sa = 5 + Math.random() * 20;
      m.sf = .035 + Math.random() * .09;
      m.sp = Math.random() * 6.283;
      m.tf = .1 + Math.random() * .35;
      m.tp = Math.random() * 6.283;
      m.life = 9 + Math.random() * 14;
      m.age = initial ? Math.random() * m.life : 0;
      return m;
    }

    function resize() {
      var r = hero.getBoundingClientRect();
      w = Math.max(1, Math.round(r.width));
      h = Math.max(1, Math.round(r.height));
      dpr = Math.min(win.devicePixelRatio || 1, 2);
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      var want = Math.round(clamp(w * h / 15000, 22, 96));
      while (motes.length < want) motes.push(spawn({}, true));
      if (motes.length > want) motes.length = want;
      if (!running) draw(0);
    }

    function draw(dt) {
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      ctx.globalCompositeOperation = 'lighter';

      lantern.a += ((lantern.on ? 1 : 0) - lantern.a) * Math.min(1, dt * 3.5);
      if (lantern.a > .01) {
        ctx.globalAlpha = lantern.a;
        ctx.drawImage(glow, lantern.x - 260, lantern.y - 260, 520, 520);
      }

      var topFade = h * .32;
      for (var i = 0; i < motes.length; i++) {
        var m = motes[i];
        m.age += dt;
        m.y -= m.vy * dt;
        if (m.age >= m.life || m.y < -20) { spawn(m, false); continue; }
        var x = m.x0 + Math.sin(m.sp + clock * m.sf * 6.283) * m.sa;
        var env = Math.sin(Math.PI * m.age / m.life);
        var tw = .6 + .4 * Math.sin(m.tp + clock * m.tf * 6.283);
        var alpha = m.a * env * tw * Math.min(1, m.y / topFade);
        var size = m.r * 9;
        if (lantern.a > .01) {
          var dx = x - lantern.x, dy = m.y - lantern.y;
          var d2 = dx * dx + dy * dy;
          if (d2 < LANTERN_R * LANTERN_R) {
            var k = 1 - Math.sqrt(d2) / LANTERN_R;
            k *= k * lantern.a;
            alpha += k * .8 * env;
            size *= 1 + k * .9;
          }
        }
        if (alpha <= .01) continue;
        ctx.globalAlpha = alpha > 1 ? 1 : alpha;
        ctx.drawImage(dot, x - size / 2, m.y - size / 2, size, size);
      }
      ctx.globalAlpha = 1;
      ctx.globalCompositeOperation = 'source-over';
    }

    function frame(t) {
      raf = 0;
      if (!running) return;
      var dt = Math.min(.05, (t - last) / 1000 || .016);
      last = t;
      clock += dt;
      draw(dt);
      raf = win.requestAnimationFrame(frame);
    }
    function start() {
      if (running || Necro.reduced) return;
      running = true;
      last = win.performance.now();
      raf = win.requestAnimationFrame(frame);
    }
    function stop() {
      running = false;
      if (raf) win.cancelAnimationFrame(raf);
      raf = 0;
    }
    function sync() { if (visible && !doc.hidden) start(); else stop(); }

    resize();
    if ('ResizeObserver' in win) new ResizeObserver(resize).observe(hero);
    else win.addEventListener('resize', resize);

    if (Necro.reduced) { draw(0); return; }   // one still frame, no motion

    hero.addEventListener('pointermove', function (e) {
      if (e.pointerType === 'touch') return;
      var r = canvas.getBoundingClientRect();
      lantern.x = e.clientX - r.left;
      lantern.y = e.clientY - r.top;
      lantern.on = true;
    });
    hero.addEventListener('pointerleave', function () { lantern.on = false; });

    observe(hero, function (e) { visible = e.isIntersecting; sync(); });
    doc.addEventListener('visibilitychange', sync);
    sync();
  }

  /* ------------------------------------------------------------------------
     Closing moment: two vines frame the last line and grow when it arrives.
     ------------------------------------------------------------------------ */

  function initClosing() {
    var closing = byId('closing');
    if (!closing) return;
    var left = closing.querySelector('.closing__vine--left');
    var right = closing.querySelector('.closing__vine--right');
    if (left) left.innerHTML = vine({ height: 460, side: 'left', seed: 'closing-left', leaves: 9, lean: 12 });
    if (right) right.innerHTML = vine({ height: 400, side: 'right', seed: 'closing-right', leaves: 8, lean: 10 });
    observe(closing, function () {
      Array.prototype.forEach.call(closing.querySelectorAll('.vine'), function (v) { v.classList.add('is-grown'); });
    }, { once: true, threshold: .08 });
  }

  /* ------------------------------------------------------------------------
     Boot
     ------------------------------------------------------------------------ */

  Array.prototype.forEach.call(doc.querySelectorAll('.field__sprout:empty'), function (el) { el.innerHTML = sprout(); });
  /* Lines that only make sense for the hand-made sample go once the exporter's data is in. */
  if (data.source === 'corpus') {
    Array.prototype.forEach.call(doc.querySelectorAll('[data-sample-only]'), function (el) { el.hidden = true; });
  }
  initPool();
  initMeasure();
  initReveal();
  initNav();
  initDrawer();
  initHero();
  initClosing();
  onScroll(depthDefault);
})();
