/* ==========================================================================
   The Dig (parked contribute page)
   Find a project, mark it with one of the five labels, put it on the cart,
   raise the cart, collect medals. Nothing leaves the browser: the cart and
   the running total live in localStorage under one key. The only network
   call is to the public GitHub API, and only when the visitor presses Find
   for a project that is not in the sample data.
   ========================================================================== */
(function () {
  'use strict';

  var doc = document;
  var win = window;
  var N = win.Necro || {};
  var data = N.data || win.NECRO_DATA || {};
  var REPOS = Array.isArray(data.repos) ? data.repos : [];

  /* ------------------------------------------------------------------------
     Small helpers (Necro's when present, a local copy when not)
     ------------------------------------------------------------------------ */

  var ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  var esc = N.esc || function (s) { return s == null ? '' : String(s).replace(/[&<>"']/g, function (c) { return ESC[c]; }); };
  var fmt = N.fmt || {
    num: function (n) { return (+n || 0).toLocaleString('en-US'); },
    year: function (d) { var m = /^(\d{4})/.exec(String(d || '')); return m ? m[1] : ''; },
    since: function (d) {
      var t = Date.parse(d);
      if (isNaN(t)) return { label: 'unknown', dormant: false };
      var days = Math.max(0, Math.floor((Date.now() - t) / 864e5));
      var y = Math.floor(days / 365.25);
      var label = days < 31 ? 'this month' : days < 365 ? Math.round(days / 30.44) + ' months ago' : (y <= 1 ? 'a year ago' : y + ' years ago');
      return { label: label, dormant: days > 365 };
    }
  };
  var mq = win.matchMedia ? win.matchMedia('(prefers-reduced-motion: reduce)') : null;
  function reduced() { return typeof N.reduced === 'boolean' ? N.reduced : !!(mq && mq.matches); }
  function $(id) { return doc.getElementById(id); }
  function nameHTML(full) {
    var cut = String(full).indexOf('/');
    return cut > -1 ? '<span>' + esc(full.slice(0, cut)) + '/</span>' + esc(full.slice(cut + 1)) : esc(full);
  }

  /* ------------------------------------------------------------------------
     The five labels and the six medals
     ------------------------------------------------------------------------ */

  var LABELS = {
    MAINTAINED: { name: 'Alive',     verdict: 'maintained', keep: true },
    COMPLETE:   { name: 'Finished',  verdict: 'complete',   keep: true },
    ABANDONED:  { name: 'Abandoned', verdict: 'abandoned',  keep: false },
    DEAD:       { name: 'Dead',      verdict: 'dead',       keep: false },
    GENERATED:  { name: 'Bot-made',  verdict: 'generated',  keep: false }
  };

  var BONE = '<rect x="-4.8" y="-1.15" width="9.6" height="2.3"/><circle cx="-5.2" cy="-1.5" r="1.75"/><circle cx="-5.2" cy="1.5" r="1.75"/><circle cx="5.2" cy="-1.5" r="1.75"/><circle cx="5.2" cy="1.5" r="1.75"/>';

  var MEDALS = [
    { id: 'first-shovel', name: 'First Shovel', at: 1,
      art: '<path class="m-em" d="M27 9.5H37M32 9.5V32"/>' +
           '<path class="m-em" d="M24.5 32H39.5V41.5C39.5 47.5 36 51.2 32 54C28 51.2 24.5 47.5 24.5 41.5Z"/>' +
           '<path class="m-em" d="M32 37V46"/>' },
    { id: 'gravedigger', name: 'Gravedigger', at: 10,
      art: '<path class="m-em" d="M8 50H56"/><path class="m-em" d="M14 50C19 41.5 45 41.5 50 50"/>' +
           '<g transform="rotate(18 32 30)"><path class="m-em" d="M28 9H36M32 9V30"/>' +
           '<path class="m-em" d="M26.5 30H37.5V37C37.5 41.4 35 44.2 32 46.4C29 44.2 26.5 41.4 26.5 37Z"/></g>' +
           '<g transform="translate(22 56.5) rotate(-10) scale(.85)"><g class="m-fill">' + BONE + '</g></g>' +
           '<g transform="translate(43 57) rotate(14) scale(.7)"><g class="m-fill">' + BONE + '</g></g>' },
    { id: 'groundskeeper', name: 'Groundskeeper', at: 50,
      art: '<path class="m-em" d="M29.6 9.4a2.4 2.4 0 1 0 4.8 0a2.4 2.4 0 1 0-4.8 0M32 11.8V15.5"/>' +
           '<path class="m-em" d="M27 15.5H37L40 20H24Z"/>' +
           '<path class="m-em" d="M25.5 20V42.5H38.5V20"/>' +
           '<path class="m-em" d="M23 42.5H41V47H23Z"/>' +
           '<path class="m-fill" d="M32 39C28.6 36 29.4 31.2 32 27.4 34.6 31.2 35.4 36 32 39Z"/>' +
           '<path class="m-leaf" d="M41 47C42.4 42.4 46 40.2 50.6 40.8 49.4 45.4 45.6 47.6 41 47Z"/>' +
           '<path class="m-leaf" d="M23 47C21.8 43.4 19 41.8 15.4 42.2 16.2 45.8 19.2 47.6 23 47Z"/>' },
    { id: 'undertaker', name: 'Undertaker', at: 100,
      art: '<path class="m-em" d="M24.5 13H39.5L38.2 40H25.8Z"/>' +
           '<path class="m-em" d="M13 42.6C17 47.8 47 47.8 51 42.6C47 39.4 17 39.4 13 42.6Z"/>' +
           '<path class="m-em" d="M25.3 31.6H38.7M25.5 35.4H38.5"/>' +
           '<path class="m-leaf" d="M38.4 33.6C40 29.2 43.8 27 48.2 27.8 46.8 32.2 43 34.4 38.4 33.6Z"/>' },
    { id: 'bone-collector', name: 'Bone Collector', at: 500,
      art: '<g transform="translate(32 32) rotate(38) scale(2.15)"><g class="m-fill">' + BONE + '</g></g>' +
           '<g transform="translate(32 32) rotate(-38) scale(2.15)"><g class="m-fill">' + BONE + '</g></g>' +
           '<path class="m-em" d="M10 54H54"/>' },
    { id: 'necromancer', name: 'Necromancer', at: 1000, caption: 'at this point it is your site too',
      art: '<path class="m-em" d="M20 33.5C20 21.8 25.4 15.6 32 15.6S44 21.8 44 33.5C44 38 42.4 40.4 40 41.6V48H24V41.6C21.6 40.4 20 38 20 33.5Z"/>' +
           '<circle class="m-fill" cx="26.9" cy="32.4" r="3.6"/><circle class="m-fill" cx="37.1" cy="32.4" r="3.6"/>' +
           '<path class="m-fill" d="M32 37.2L30.3 40.4H33.7Z"/>' +
           '<path class="m-em" d="M28 48V44.2M32 48V44.2M36 48V44.2"/>' +
           '<path class="m-leaf" d="M32 15.6C31.2 10.4 27.4 7.6 22 8 22.6 13 26.6 15.8 32 15.6Z"/>' +
           '<path class="m-leaf" d="M32 15.6C32.8 10.4 36.6 7.6 42 8 41.4 13 37.4 15.8 32 15.6Z"/>' }
  ];

  /* ------------------------------------------------------------------------
     Copy
     ------------------------------------------------------------------------ */

  var MSG = {
    notGithub: 'That is not a GitHub link. We only dig in one graveyard.',
    notFound: 'GitHub has never heard of that one. Check the spelling.',
    tooFamous: function (n) { return fmt.num(n) + ' stars. This one does not need our help.'; },
    offline: 'Could not reach GitHub just now. You can still mark it, and we will fetch the details later.',
    already: 'That one is already on your cart.',
    empty: 'Paste a link or type a name first.',
    noMatch: 'Nothing in our sample answers to that. Paste the full link and we will ask GitHub.',
    asking: function (f) { return 'Asking GitHub about ' + f; },
    found: function (f) { return 'Found ' + f + '. Mark it below.'; },
    matches: function (k) { return k === 1 ? 'One project in the sample answers to that.' : k + ' projects in the sample answer to that.'; },
    skipped: function (f) { return 'Left ' + f + ' for someone else.'; },
    removed: function (f) { return 'Took ' + f + ' off the cart.'; },
    emptied: 'Cart emptied.',
    aiSame: function (l) { return 'The AI said ' + l + ' too.'; },
    aiDiff: function (l) { return 'The AI said ' + l + '. One of you is wrong, and we would like to know which.'; },
    aiNone: 'The AI has not read this one yet. You got there first.',
    mine: 'That is allowed. It just gets a second pair of eyes.',
    raised: function (n) { return n + ' raised.'; },
    raisedRest: 'Each one gets a second look before it joins the pool.',
    raisedSmall: 'This is a preview, so they were only saved in this browser',
    medalLink: function (name) { return 'New medal: ' + name + ' — it is below, doing nothing'; },
    medalNew: function (names) {
      return names.length === 1
        ? 'New medal: ' + names[0] + '. It does nothing, as promised.'
        : 'New medals: ' + names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1] + '. They do nothing, as promised.';
    },
    progZero: 'Nothing raised yet. One gets you <b>First Shovel</b>.',
    prog: function (n, m, next) { return 'You have raised <b>' + fmt.num(n) + '</b>. ' + fmt.num(m) + ' more to ' + next + '.'; },
    progMax: function (n) { return 'You have raised <b>' + fmt.num(n) + '</b>. There are no more medals, which has never stopped anyone.'; }
  };

  /* ------------------------------------------------------------------------
     Storage: one namespaced key, { cart: [...], total: n }
     ------------------------------------------------------------------------ */

  var KEY = 'necromancer.dig.v1';
  var store = { cart: [], total: 0 };
  try {
    var saved = JSON.parse(win.localStorage.getItem(KEY) || 'null');
    if (saved && typeof saved === 'object') {
      if (Array.isArray(saved.cart)) store.cart = saved.cart.filter(function (c) { return c && c.full_name && LABELS[c.label]; });
      if (isFinite(+saved.total) && +saved.total >= 0) store.total = Math.floor(+saved.total);
    }
  } catch (e) { /* private mode or blocked storage: keep going in memory */ }
  function save() {
    try { win.localStorage.setItem(KEY, JSON.stringify(store)); } catch (e) { /* ignore */ }
  }
  function inCart(full) {
    var f = String(full).toLowerCase();
    return store.cart.some(function (c) { return c.full_name.toLowerCase() === f; });
  }

  /* ------------------------------------------------------------------------
     Elements
     ------------------------------------------------------------------------ */

  var path = doc.querySelector('[data-path]');
  var stem = path.querySelector('.path__stem');
  var steps = [$('find'), $('mark'), $('cart')];
  var nodes = steps.map(function (s) { return s.querySelector('.step__node'); });

  var form = $('find-form');
  var input = $('find-q');
  var statusEl = $('find-status');
  var receipt = $('receipt');
  var suggestList = $('suggest-list');
  var matchesEl = $('matches');
  var specimen = $('specimen');

  var markForm = $('mark-form');
  var markSet = $('mark-set');
  var labelsEl = markForm.querySelector('.labels');
  var radios = Array.prototype.slice.call(markForm.querySelectorAll('.lcard__input'));
  var noteInput = $('note-q');
  var mineInput = $('mine-q');
  var mineNote = $('mine-note');
  var addBtn = $('add-btn');
  var skipBtn = $('skip-btn');

  var cartList = $('cart-list');
  var cartEmpty = $('cart-empty');
  var cartCount = $('cart-count');
  var cartActions = $('cart-actions');
  var cartStatus = $('cart-status');
  var raiseBtn = $('raise-btn');
  var clearBtn = $('clear-btn');
  var handcart = doc.querySelector('.handcart');
  var boneLayer = doc.querySelector('.handcart__bones');
  var pill = $('cart-pill');

  var medalRow = $('medal-row');
  var medalLine = $('medal-line');
  var medalMeter = $('medal-meter');
  var medalStatus = $('medal-status');
  var previewOpts = $('preview-opts');

  var current = null;      // the project on the bench
  var choice = null;       // the chosen label value
  var token = 0;           // guards against late GitHub answers

  /* ------------------------------------------------------------------------
     Messages
     ------------------------------------------------------------------------ */

  function say(text, tone) {
    statusEl.textContent = text || '';
    if (tone) statusEl.setAttribute('data-tone', tone);
    else statusEl.removeAttribute('data-tone');
  }

  /* ------------------------------------------------------------------------
     Parsing what the visitor typed
     ------------------------------------------------------------------------ */

  var OWNER = '[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})';
  var NAME = '[A-Za-z0-9._-]{1,100}';
  var RE_URL = new RegExp('^(?:https?:\\/\\/)?(?:www\\.)?github\\.com\\/(' + OWNER + ')\\/(' + NAME + ')(?:\\/.*|[?#].*)?$', 'i');
  var RE_PAIR = new RegExp('^(' + OWNER + ')\\/(' + NAME + ')$');

  function parse(raw) {
    var s = String(raw || '').trim();
    if (!s) return { kind: 'empty' };
    var m = RE_URL.exec(s) || RE_PAIR.exec(s);
    if (m) {
      var name = m[2].replace(/\.git$/i, '');
      if (!name || name === '.' || name === '..') return { kind: 'invalid' };
      return { kind: 'repo', owner: m[1], name: name, full: m[1] + '/' + name };
    }
    if (/^[A-Za-z0-9][\w .+#-]{0,59}$/.test(s) && !/\.[a-z]{2,}(\s|$)/i.test(s)) return { kind: 'word', q: s };
    return { kind: 'invalid' };
  }

  function sampleRepo(full) {
    var f = String(full).toLowerCase();
    for (var i = 0; i < REPOS.length; i++) if (String(REPOS[i].full_name).toLowerCase() === f) return REPOS[i];
    return null;
  }

  function searchSample(q) {
    var words = q.toLowerCase().split(/\s+/).filter(Boolean);
    var scored = REPOS.map(function (r) {
      var name = String(r.name).toLowerCase();
      var full = String(r.full_name).toLowerCase();
      var kw = (r.keywords || []).concat(r.topics || []).join(' ').toLowerCase();
      var desc = String(r.description || '').toLowerCase();
      var score = 0;
      words.forEach(function (w) {
        if (name === w) score += 100;
        else if (name.indexOf(w) > -1) score += 50;
        else if (full.indexOf(w) > -1) score += 30;
        if (kw.indexOf(w) > -1) score += 20;
        if (desc.indexOf(w) > -1) score += 10;
      });
      return { r: r, s: score };
    }).filter(function (x) { return x.s > 0; });
    scored.sort(function (a, b) { return b.s - a.s || a.r.stars - b.r.stars; });
    return scored.slice(0, 5).map(function (x) { return x.r; });
  }

  /* ------------------------------------------------------------------------
     Project records (sample, GitHub, or unreachable)
     ------------------------------------------------------------------------ */

  function licenceOf(spdx) {
    if (!spdx || spdx === 'none') return { text: 'No licence', faint: true };
    if (spdx === 'NOASSERTION' || spdx === 'other') return { text: 'Licence unclear', faint: true };
    return { text: spdx, faint: false };
  }

  function fromSample(r) {
    return {
      full_name: r.full_name, url: r.url || 'https://github.com/' + r.full_name,
      description: r.description || '', stars: r.stars, language: r.language || '',
      created: r.created, pushed: r.last_push, licence: licenceOf(r.license),
      archived: false, readme: r.excerpt || '', readmeState: r.excerpt ? 'ok' : 'none',
      ai: r.status, state: +r.stars > 5000 ? 'blocked' : 'found', later: false
    };
  }

  function fromApi(j) {
    var lic = j.license ? licenceOf(j.license.spdx_id || 'other') : licenceOf(null);
    return {
      full_name: j.full_name, url: j.html_url || 'https://github.com/' + j.full_name,
      description: j.description || '', stars: j.stargazers_count || 0, language: j.language || '',
      created: j.created_at, pushed: j.pushed_at, licence: lic, archived: !!j.archived,
      readme: '', readmeState: 'wait', ai: null,
      state: (j.stargazers_count || 0) > 5000 ? 'blocked' : 'found', later: false
    };
  }

  function unreachable(p) {
    return {
      full_name: p.full, url: 'https://github.com/' + p.full, description: '', stars: null,
      language: '', created: null, pushed: null, licence: null, archived: false,
      readme: '', readmeState: 'later', ai: null, state: 'offline', later: true
    };
  }

  function loadingRecord(p) {
    var r = unreachable(p);
    r.state = 'loading';
    r.readmeState = 'wait';
    return r;
  }

  /* README: the start only, as plain text. Markdown and tags are stripped for
     legibility; the result is still written with textContent, never as HTML. */
  function cleanReadme(t) {
    t = String(t || '').replace(/\r/g, '').replace(/<!--[\s\S]*?-->/g, '');
    var out = t.split('\n').map(function (l) {
      return l
        .replace(/\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)/g, '')
        .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
        .replace(/<[^>]*>/g, '')
        .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
        .replace(/^\s{0,3}#{1,6}\s*/, '')
        .replace(/^\s*[-*+]\s+/, '· ')
        .replace(/(\*\*|__|`)/g, '')
        .replace(/\s+$/, '');
    }).filter(function (l) { return !/^\s*(=+|-{3,}|\|.*\|)\s*$/.test(l); }).join('\n');
    out = out.replace(/\n{3,}/g, '\n\n').trim();
    if (out.length > 720) {
      out = out.slice(0, 720);
      out = out.slice(0, Math.max(out.lastIndexOf(' '), 600)).replace(/[\s,.;:]+$/, '') + '…';
    }
    return out;
  }

  /* ------------------------------------------------------------------------
     GitHub (public API, no token, 6 second timeout)
     ------------------------------------------------------------------------ */

  function getJSON(url, accept) {
    var ctrl = typeof AbortController === 'function' ? new AbortController() : null;
    var timer = win.setTimeout(function () { if (ctrl) ctrl.abort(); }, 6000);
    return fetch(url, { headers: { Accept: accept || 'application/vnd.github+json' }, signal: ctrl ? ctrl.signal : undefined })
      .then(function (res) {
        win.clearTimeout(timer);
        if (res.status === 404) { var e = new Error('404'); e.kind = '404'; throw e; }
        if (!res.ok) { var o = new Error(String(res.status)); o.kind = 'offline'; throw o; }
        return accept ? res.text() : res.json();
      }, function (err) {
        win.clearTimeout(timer);
        err.kind = 'offline';
        throw err;
      });
  }

  function askGitHub(p) {
    var mine = ++token;
    var base = 'https://api.github.com/repos/' + encodeURIComponent(p.owner) + '/' + encodeURIComponent(p.name);
    form.classList.add('is-busy');
    say(MSG.asking(p.full), 'busy');
    present(loadingRecord(p), { quiet: true });

    getJSON(base).then(function (j) {
      if (mine !== token) return;
      form.classList.remove('is-busy');
      if (inCart(j.full_name)) { clearBench(); say(MSG.already, 'warn'); return; }
      var rec = fromApi(j);
      present(rec);
      if (rec.state === 'blocked') return;
      getJSON(base + '/readme', 'application/vnd.github.raw+json').then(function (text) {
        if (mine !== token || current !== rec) return;
        rec.readme = cleanReadme(text);
        rec.readmeState = rec.readme ? 'ok' : 'none';
        paintReadme(rec);
      }, function (err) {
        if (mine !== token || current !== rec) return;
        rec.readmeState = err.kind === '404' ? 'none' : 'later';
        paintReadme(rec);
      });
    }, function (err) {
      if (mine !== token) return;
      form.classList.remove('is-busy');
      if (err.kind === '404') {
        clearBench();
        say(MSG.notFound, 'warn');
        return;
      }
      present(unreachable(p));
    });
  }

  /* ------------------------------------------------------------------------
     I. Find it
     ------------------------------------------------------------------------ */

  function find(raw) {
    token++;   // forget any GitHub answer still on its way
    form.classList.remove('is-busy');
    hideMatches();
    var p = parse(raw);
    if (p.kind === 'empty') { clearBench(); say(MSG.empty, 'warn'); input.focus(); return; }
    if (p.kind === 'invalid') { clearBench(); say(MSG.notGithub, 'warn'); return; }
    if (p.kind === 'word') { clearBench(); showMatches(p.q); return; }
    if (inCart(p.full)) { clearBench(); say(MSG.already, 'warn'); return; }
    var r = sampleRepo(p.full);
    if (r) { present(fromSample(r)); return; }
    askGitHub(p);
  }

  form.addEventListener('submit', function (e) {
    e.preventDefault();
    receipt.innerHTML = '';
    find(input.value);
  });

  function showMatches(q) {
    var list = searchSample(q);
    if (!list.length) { say(MSG.noMatch, 'warn'); return; }
    say(MSG.matches(list.length), 'sr');
    matchesEl.innerHTML = '<p class="matches__head">Closest in the sample</p><div class="matches__list">' +
      list.map(function (r) {
        return '<button type="button" class="match" data-full="' + esc(r.full_name) + '">' +
          '<span class="match__name">' + nameHTML(r.full_name) + '</span>' +
          '<span class="match__stars">' + fmt.num(r.stars) + ' stars</span>' +
          (r.description ? '<span class="match__desc">' + esc(r.description) + '</span>' : '') +
          '</button>';
      }).join('') + '</div>';
    matchesEl.hidden = false;
  }
  function hideMatches() { matchesEl.hidden = true; matchesEl.innerHTML = ''; }

  matchesEl.addEventListener('click', function (e) {
    var b = e.target.closest('[data-full]');
    if (!b) return;
    input.value = b.getAttribute('data-full');
    find(input.value);
  });

  /* Chips: sample projects the AI has not labelled yet. */
  function renderSuggestions() {
    var pool = REPOS.filter(function (r) {
      return String(r.status || '').toUpperCase() === 'UNLABELLED' && !inCart(r.full_name);
    });
    for (var i = pool.length - 1; i > 0; i--) {
      var j = Math.floor(Math.random() * (i + 1));
      var t = pool[i]; pool[i] = pool[j]; pool[j] = t;
    }
    pool = pool.slice(0, 4);
    $('suggest').hidden = !pool.length;
    suggestList.innerHTML = pool.map(function (r) {
      return '<li><button type="button" class="chip" data-full="' + esc(r.full_name) + '" aria-label="' + esc(r.full_name) + '">' + esc(r.name) + '</button></li>';
    }).join('');
  }
  suggestList.addEventListener('click', function (e) {
    var b = e.target.closest('[data-full]');
    if (!b) return;
    receipt.innerHTML = '';
    input.value = b.getAttribute('data-full');
    find(input.value);
  });

  /* ------------------------------------------------------------------------
     The specimen sheet
     ------------------------------------------------------------------------ */

  function fact(label, valueHTML, cls, aside) {
    return '<div class="fact"><dt>' + label + '</dt><dd' + (cls ? ' class="' + cls + '"' : '') + '>' + valueHTML + '</dd>' +
      (aside ? '<dd class="fact__aside">' + aside + '</dd>' : '') + '</div>';
  }

  function present(rec, opts) {
    opts = opts || {};
    current = rec;
    resetMark();

    var waiting = rec.state === 'loading';
    var later = rec.state === 'offline';
    var pending = waiting ? '<span class="fact__val--wait">…</span>' : later ? '<span class="fact__val--faint">—</span>' : null;

    var stars = pending || '<span' + (rec.state === 'blocked' ? ' class="fact__val--ember"' : '') + '>' + fmt.num(rec.stars) + '</span>';
    var lang = pending || (rec.language
      ? '<span class="lang-dot" data-lang="' + esc(rec.language) + '"></span>' + esc(rec.language)
      : '<span class="fact__val--faint">Not stated</span>');
    var born = pending || (rec.created ? fmt.year(rec.created) : '<span class="fact__val--faint">—</span>');
    var since = rec.pushed ? fmt.since(rec.pushed) : null;
    var touched = pending || (since ? '<span' + (since.dormant ? ' class="fact__val--ember"' : '') + '>' + esc(since.label) + '</span>' : '<span class="fact__val--faint">—</span>');
    var lic = pending || (rec.licence ? '<span' + (rec.licence.faint ? ' class="fact__val--faint"' : '') + '>' + esc(rec.licence.text) + '</span>' : '<span class="fact__val--faint">—</span>');

    var desc = rec.description
      ? '<p class="specimen__desc">' + esc(rec.description) + '</p>'
      : (waiting || later ? '' : '<p class="specimen__desc specimen__desc--none">No description</p>');

    specimen.setAttribute('data-state', rec.state);
    specimen.innerHTML =
      '<header class="specimen__bar">' +
        '<h3 class="specimen__title">What we can see</h3>' +
        '<a class="btn btn--ghost btn--sm specimen__open" href="' + esc(rec.url) + '" target="_blank" rel="noopener">Open on GitHub</a>' +
      '</header>' +
      '<div class="specimen__main">' +
        '<div class="specimen__ident">' +
          '<p class="specimen__name" id="specimen-name">' + nameHTML(rec.full_name) + '</p>' +
          desc +
          '<div class="specimen__tags">' + (rec.archived ? '<span class="tag">Archived on GitHub</span>' : '') + '</div>' +
          (rec.state === 'found' || rec.state === 'loading' ? '<div class="specimen__readme" data-readme></div>' : '') +
        '</div>' +
        (later ? '' : '<dl class="specimen__facts">' +
          fact('Stars', stars, '', 'Shown for the record — stars do not count here either') +
          fact('Language', lang) +
          fact('Born', born) +
          fact('Last updated', touched) +
          fact('Licence', lic) +
        '</dl>') +
      '</div>' +
      (rec.state === 'blocked' ? '<p class="specimen__verdict">' + esc(MSG.tooFamous(rec.stars)) + '</p>' : '') +
      (rec.state === 'offline' ? '<p class="specimen__verdict">' + esc(MSG.offline) + '</p>' : '');
    paintReadme(rec);
    specimen.hidden = false;
    if (!opts.quiet) {
      specimen.classList.remove('is-new');
      void specimen.offsetWidth;
      specimen.classList.add('is-new');
      /* The sheet usually lands below the fold: bring it into view so Find visibly does something. */
      var box = specimen.getBoundingClientRect();
      if (box.bottom > win.innerHeight || box.top < 0) {
        specimen.scrollIntoView({ behavior: reduced() ? 'auto' : 'smooth', block: 'nearest' });
      }
    }

    if (rec.state === 'blocked') { say(MSG.tooFamous(rec.stars), 'sr'); lockMark(true); }
    else if (rec.state === 'offline') { say(MSG.offline, 'sr'); lockMark(false); }
    else if (rec.state === 'found') { say(MSG.found(rec.full_name), 'sr'); lockMark(false); }
    else lockMark(true);
    progress();
  }

  function paintReadme(rec) {
    var box = specimen.querySelector('[data-readme]');
    if (!box) return;
    box.innerHTML = '<p class="specimen__label">Start of the README</p>';
    if (rec.readmeState === 'ok') {
      var pre = doc.createElement('p');
      pre.className = 'specimen__readme-text' + (rec.readme.length < 260 ? ' is-short' : '');
      pre.textContent = rec.readme;
      box.appendChild(pre);
    } else {
      var p = doc.createElement('p');
      p.className = 'specimen__readme-none';
      if (rec.readmeState === 'wait') p.innerHTML = '<span class="fact__val--wait">…</span>';
      else p.textContent = rec.readmeState === 'none' ? 'No README, which says something on its own' : 'Not fetched yet';
      box.appendChild(p);
    }
  }

  function clearBench() {
    current = null;
    specimen.hidden = true;
    specimen.innerHTML = '';
    say('');
    resetMark();
    lockMark(true);
    progress();
  }

  /* ------------------------------------------------------------------------
     II. Mark it
     ------------------------------------------------------------------------ */

  function lockMark(locked) {
    markSet.disabled = !!locked;
    steps[1].classList.toggle('is-open', !locked);
  }

  function resetMark() {
    choice = null;
    radios.forEach(function (r) { r.checked = false; r.closest('.lcard').classList.remove('is-on'); });
    labelsEl.classList.remove('has-choice');
    noteInput.value = '';
    mineInput.checked = false;
    mineNote.textContent = '';
    addBtn.disabled = true;
  }

  radios.forEach(function (r) {
    r.addEventListener('change', function () {
      choice = r.value;
      radios.forEach(function (x) { x.closest('.lcard').classList.toggle('is-on', x.checked); });
      labelsEl.classList.add('has-choice');
      addBtn.disabled = false;
      progress();
    });
  });

  mineInput.addEventListener('change', function () {
    mineNote.textContent = mineInput.checked ? MSG.mine : '';
  });

  markForm.addEventListener('submit', function (e) {
    e.preventDefault();
    if (!current || !choice || markSet.disabled) return;
    var rec = current;
    if (inCart(rec.full_name)) { say(MSG.already, 'warn'); return; }
    var item = {
      full_name: rec.full_name,
      label: choice,
      note: noteInput.value.trim().slice(0, 160),
      mine: mineInput.checked,
      later: !!rec.later,
      ai: rec.ai || null,
      added: new Date().toISOString()
    };
    store.cart.push(item);
    save();
    showReceipt(item);
    backToStart();
    renderCart(true);
    renderSuggestions();
  });

  skipBtn.addEventListener('click', function () {
    if (!current) return;
    var name = current.full_name;
    backToStart();
    say(MSG.skipped(name));
  });

  function aiLine(item) {
    var ai = String(item.ai || '').toUpperCase();
    if (!LABELS[ai]) return MSG.aiNone;
    return ai === item.label ? MSG.aiSame(LABELS[ai].name) : MSG.aiDiff(LABELS[ai].name);
  }

  function showReceipt(item) {
    var L = LABELS[item.label];
    receipt.innerHTML =
      '<div class="receipt__row"><span class="stamp stamp--s" data-verdict="' + L.verdict + '">' + L.name + '</span>' +
      '<span class="receipt__name">' + nameHTML(item.full_name) + '</span></div>' +
      '<p class="receipt__ai">' + esc(aiLine(item)) + '</p>';
    receipt.classList.remove('is-new');
    void receipt.offsetWidth;
    receipt.classList.add('is-new');
  }

  /* Ready for the next one: clear the bench and bring the visitor back to step I. */
  function backToStart() {
    token++;
    form.classList.remove('is-busy');
    input.value = '';
    hideMatches();
    clearBench();
    var top = steps[0].getBoundingClientRect().top;
    if (top < 0 || top > win.innerHeight * .6) {
      steps[0].scrollIntoView({ behavior: reduced() ? 'auto' : 'smooth', block: 'start' });
    }
    input.focus({ preventScroll: true });
  }

  /* ------------------------------------------------------------------------
     III. The cart
     ------------------------------------------------------------------------ */

  var BONE_SPOTS = [
    [22, 18.4, -8], [40, 18.8, 6], [58, 18.4, -4], [75, 18.8, 9], [90, 18.4, -6],
    [31, 12.2, 12], [49, 12, -10], [66, 12.4, 5], [83, 12.2, -12],
    [40, 6, -4], [58, 5.8, 10]
  ];

  function paintBones(animateFrom) {
    var cart = store.cart;
    var n = Math.min(cart.length, BONE_SPOTS.length);
    var html = '';
    for (var i = 0; i < n; i++) {
      var s = BONE_SPOTS[i];
      var keep = LABELS[cart[i].label] && LABELS[cart[i].label].keep;
      html += '<g transform="translate(' + s[0] + ' ' + s[1] + ') rotate(' + s[2] + ') scale(1.45)">' +
        '<g class="hb' + (i >= animateFrom ? ' is-drop' : '') + '">' +
        '<g class="gl-bone">' + BONE + '</g>' +
        (keep ? '<path class="gl-leaf__blade" d="M1 -1C1.4 -4.4 3.6 -6.2 6.8 -6 6.4 -3 4.2 -1.2 1 -1Z"/>' : '') +
        '</g></g>';
    }
    boneLayer.innerHTML = html;
  }

  function renderCart(justAdded, keepBones) {
    var cart = store.cart;
    var n = cart.length;
    cartEmpty.hidden = n > 0 || !!keepBones;
    cartCount.hidden = n === 0;
    cartActions.hidden = n === 0;
    cartCount.innerHTML = '<b>' + n + '</b> on the cart';
    raiseBtn.textContent = 'Raise ' + n;

    cartList.innerHTML = cart.map(function (c, i) {
      var L = LABELS[c.label];
      return '<li class="citem' + (justAdded && i === n - 1 ? ' is-new' : '') + '">' +
        '<span class="citem__name">' + nameHTML(c.full_name) + '</span>' +
        '<button type="button" class="citem__remove" data-i="' + i + '" aria-label="Take ' + esc(c.full_name) + ' off the cart"></button>' +
        '<span class="citem__marks"><span class="stamp stamp--s" data-verdict="' + L.verdict + '">' + L.name + '</span>' +
          (c.mine ? '<span class="citem__flag">mine</span>' : '') +
          (c.later ? '<span class="citem__flag citem__flag--later">details later</span>' : '') +
        '</span>' +
        (c.note ? '<span class="citem__note">' + esc(c.note) + '</span>' : '') +
        '</li>';
    }).join('');
    if (justAdded) cartList.scrollTop = cartList.scrollHeight;

    if (!keepBones) paintBones(justAdded ? n - 1 : Infinity);
    if (justAdded) cartStatus.innerHTML = '';
    $('cart-pill-n').textContent = n;
    syncPill();
    progress();
  }

  cartList.addEventListener('click', function (e) {
    var b = e.target.closest('.citem__remove');
    if (!b) return;
    var i = +b.getAttribute('data-i');
    var gone = store.cart.splice(i, 1)[0];
    save();
    renderCart(false);
    renderSuggestions();
    cartStatus.innerHTML = '<p class="cart__note">' + esc(MSG.removed(gone.full_name)) + '</p>';
    var next = cartList.querySelectorAll('.citem__remove')[Math.min(i, store.cart.length - 1)];
    if (next) next.focus();
    else input.focus();
  });

  clearBtn.addEventListener('click', function () {
    if (!store.cart.length) return;
    store.cart = [];
    save();
    renderCart(false);
    renderSuggestions();
    cartStatus.innerHTML = '<p class="cart__note">' + esc(MSG.emptied) + '</p>';
    input.focus();
  });

  raiseBtn.addEventListener('click', function () {
    var n = store.cart.length;
    if (!n) return;
    var before = store.total;
    store.total += n;
    store.cart = [];
    save();

    var fresh = MEDALS.filter(function (m) { return before < m.at && store.total >= m.at; });
    /* The bones lift out of the cart, then the cart is drawn empty. */
    handcart.classList.add('is-raising');
    win.setTimeout(function () {
      handcart.classList.remove('is-raising');
      if (!store.cart.length) paintBones(Infinity);
    }, reduced() ? 0 : 900);

    renderCart(false, true);
    cartStatus.innerHTML =
      '<div class="raised is-new" tabindex="-1">' +
        '<p class="raised__line"><span class="raised__n">' + esc(MSG.raised(n)) + '</span> ' + esc(MSG.raisedRest) + '</p>' +
        '<p class="raised__small">' + esc(MSG.raisedSmall) + '</p>' +
        (fresh.length ? '<a class="raised__medal" href="#medals">' + esc(MSG.medalLink(fresh[fresh.length - 1].name)) + '</a>' : '') +
      '</div>';
    cartStatus.querySelector('.raised').focus({ preventScroll: true });
    renderSuggestions();
    setTotal(store.total, before);
  });

  /* Phones: the fixed count shows while the cart itself is off screen. */
  var cartVisible = false;
  var wide = win.matchMedia ? win.matchMedia('(min-width: 1100px)') : { matches: false };
  function syncPill() {
    var n = store.cart.length;
    pill.hidden = !n || wide.matches;
    pill.classList.toggle('is-away', cartVisible);
  }
  if ('IntersectionObserver' in win) {
    new IntersectionObserver(function (entries) {
      cartVisible = entries[0].isIntersecting;
      syncPill();
    }, { threshold: .15 }).observe(steps[2]);
  }

  /* ------------------------------------------------------------------------
     The stem: grows as the visitor works through the steps
     ------------------------------------------------------------------------ */

  function centreY(el, origin) {
    var r = el.getBoundingClientRect();
    return r.top + r.height / 2 - origin;
  }

  function progress() {
    var pr = path.getBoundingClientRect();
    var top = centreY(nodes[0], pr.top);
    var isWide = wide.matches;
    var end = isWide ? centreY(addBtn, pr.top) : centreY(nodes[2], pr.top);
    var h = Math.max(0, end - top);
    stem.style.setProperty('--stem-top', top.toFixed(1) + 'px');
    stem.style.setProperty('--stem-h', h.toFixed(1) + 'px');

    var level = 0;
    if (current && current.state !== 'blocked' && current.state !== 'loading') level = 1;
    if (level === 1 && choice) level = 2;
    var hasCart = store.cart.length > 0;

    var fill = 0;
    if (level >= 1) fill = centreY(nodes[1], pr.top) - top;
    if (level >= 2) fill = centreY(addBtn, pr.top) - top;
    if (hasCart && level === 0) fill = h;   // the cart already holds something: the path is walked
    if (hasCart && isWide && level < 2) fill = Math.max(fill, h);
    stem.querySelector('.path__fill').style.setProperty('--fill', Math.min(fill, h).toFixed(1) + 'px');

    steps[0].classList.add('is-lit');
    steps[1].classList.toggle('is-lit', level >= 1 || (hasCart && level === 0));
    steps[2].classList.toggle('is-lit', hasCart);
  }

  var queued = false;
  function queueProgress() {
    if (queued) return;
    queued = true;
    win.requestAnimationFrame(function () { queued = false; progress(); });
  }
  if ('ResizeObserver' in win) new ResizeObserver(queueProgress).observe(path);
  win.addEventListener('resize', function () { queueProgress(); syncPill(); });
  if (doc.fonts && doc.fonts.ready) doc.fonts.ready.then(queueProgress);

  /* ------------------------------------------------------------------------
     The medals
     ------------------------------------------------------------------------ */

  function medalSVG(m) {
    var art = m.art.replace(/class="m-em"/g, 'class="m-em" pathLength="1"');
    return '<svg class="medal__svg" viewBox="0 0 120 168" aria-hidden="true" focusable="false">' +
      '<path class="m-ribbon" d="M40 2H80V44L60 58L40 44Z"/>' +
      '<path class="m-stripe" d="M50 2V51M60 2V58M70 2V51"/>' +
      '<circle class="m-line" cx="60" cy="63" r="4.5"/>' +
      '<circle class="m-burst" cx="60" cy="114" r="47"/>' +
      '<circle class="m-disc" cx="60" cy="114" r="46"/>' +
      '<circle class="m-beads" cx="60" cy="114" r="41.5"/>' +
      '<circle class="m-thin" cx="60" cy="114" r="35.5"/>' +
      '<g transform="translate(29.6 83.6) scale(.95)">' + art + '</g>' +
      '</svg>';
  }

  medalRow.innerHTML = MEDALS.map(function (m) {
    return '<li class="medal reveal" data-medal="' + m.id + '">' +
      '<div class="medal__art">' + medalSVG(m) + '</div>' +
      '<p class="medal__name">' + esc(m.name) + '<span class="medal__new" hidden>new</span></p>' +
      '<p class="medal__need">' + fmt.num(m.at) + ' raised</p>' +
      (m.caption ? '<p class="medal__caption">' + esc(m.caption) + '</p>' : '') +
      '<p class="sr-only medal__state"></p>' +
      '</li>';
  }).join('');
  if (typeof N.reveal === 'function') N.reveal(medalRow);

  var medalsInView = false;
  var pendingFresh = [];

  function playFresh() {
    pendingFresh.forEach(function (id) {
      var li = medalRow.querySelector('[data-medal="' + id + '"]');
      if (!li) return;
      li.classList.remove('is-fresh');
      void li.offsetWidth;
      li.classList.add('is-fresh');
    });
    pendingFresh = [];
  }

  if ('IntersectionObserver' in win) {
    new IntersectionObserver(function (entries) {
      medalsInView = entries[0].isIntersecting;
      if (medalsInView && pendingFresh.length) playFresh();
    }, { threshold: .25 }).observe(medalRow);
  } else medalsInView = true;

  function paintMedals(fresh) {
    var t = store.total;
    MEDALS.forEach(function (m) {
      var li = medalRow.querySelector('[data-medal="' + m.id + '"]');
      var earned = t >= m.at;
      li.classList.toggle('is-earned', earned);
      if (!earned) li.classList.remove('is-fresh');
      li.querySelector('.medal__state').textContent = earned ? 'Earned' : 'Not yet';
      li.querySelector('.medal__new').hidden = fresh.indexOf(m) < 0;
    });

    var next = null, prevAt = 0;
    for (var i = 0; i < MEDALS.length; i++) {
      if (t < MEDALS[i].at) { next = MEDALS[i]; break; }
      prevAt = MEDALS[i].at;
    }
    if (t === 0) medalLine.innerHTML = MSG.progZero;
    else if (next) medalLine.innerHTML = MSG.prog(t, next.at - t, esc(next.name));
    else medalLine.innerHTML = MSG.progMax(t);
    var frac = next ? (t - prevAt) / (next.at - prevAt) : 1;
    medalMeter.style.setProperty('--m', (Math.max(0, Math.min(1, frac)) * 100).toFixed(1) + '%');

    Array.prototype.forEach.call(previewOpts.querySelectorAll('[data-total]'), function (b) {
      b.setAttribute('aria-pressed', String(+b.getAttribute('data-total') === t));
    });
  }

  function setTotal(total, before) {
    store.total = Math.max(0, Math.floor(total));
    save();
    var fresh = MEDALS.filter(function (m) { return before < m.at && store.total >= m.at; });
    paintMedals(fresh);
    if (fresh.length) {
      medalStatus.textContent = MSG.medalNew(fresh.map(function (m) { return m.name; }));
      pendingFresh = fresh.map(function (m) { return m.id; });
      if (medalsInView) playFresh();
    }
  }

  previewOpts.addEventListener('click', function (e) {
    var b = e.target.closest('[data-total]');
    if (!b) return;
    var before = store.total;
    medalStatus.textContent = '';
    setTotal(+b.getAttribute('data-total'), before);
  });

  /* ------------------------------------------------------------------------
     Boot
     ------------------------------------------------------------------------ */

  var vineBox = doc.querySelector('.dig__head-vine');
  if (vineBox && typeof N.vine === 'function') {
    vineBox.innerHTML = N.vine({ height: 300, width: 64, side: 'right', seed: 'the-dig', leaves: 7, lean: 10, tendrils: 1 });
    var v = vineBox.firstChild;
    win.setTimeout(function () { v.classList.add('is-grown'); }, reduced() ? 0 : 500);
  }

  renderSuggestions();
  lockMark(true);
  renderCart(false);
  paintMedals([]);
  progress();
})();
