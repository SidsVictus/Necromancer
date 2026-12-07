/* ==========================================================================
   The Dig (parked contribute page)
   Find a project, mark it with one of the five labels, put it on the cart,
   raise the cart, collect medals.

   Two modes, chosen once at load:
   - live: GET /api/me on this origin answers with contributions switched on.
     Finding goes through /api/lookup, raising through /api/contributions,
     medals and counts come from /api/me, and there is a second look, a pile
     and an account section. The cart waits in localStorage per login.
   - preview: no API (file://, a static host) or contributions are off.
     Exactly the original mock: the cart and the running total live in
     localStorage under one key, and the only network call is to the public
     GitHub API when the visitor presses Find for a project not in the sample.
   Anything that came from a server is escaped or set as text, never as HTML.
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
  function noop() {}
  function nameHTML(full) {
    full = String(full == null ? '' : full);
    var cut = full.indexOf('/');
    return cut > -1 ? '<span>' + esc(full.slice(0, cut)) + '/</span>' + esc(full.slice(cut + 1)) : esc(full);
  }
  function setTone(el, tone) {
    if (tone) el.setAttribute('data-tone', tone);
    else el.removeAttribute('data-tone');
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
     Copy (preview first, then what only the live page says)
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
    medalLink: function (name) { return 'New medal: ' + name + '. It is below, doing nothing'; },
    medalNew: function (names) {
      return names.length === 1
        ? 'New medal: ' + names[0] + '. It does nothing, as promised.'
        : 'New medals: ' + names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1] + '. They do nothing, as promised.';
    },
    progZero: 'Nothing raised yet. One gets you <b>First Shovel</b>.',
    prog: function (n, m, next) { return 'You have raised <b>' + fmt.num(n) + '</b>. ' + fmt.num(m) + ' more to ' + next + '.'; },
    progMax: function (n) { return 'You have raised <b>' + fmt.num(n) + '</b>. There are no more medals, which has never stopped anyone.'; },
    medalNote: 'Kept in this browser for now, until accounts arrive'
  };

  var LIVE = {
    signInFirst: 'Sign in first, then we will go and ask GitHub.',
    alreadyMarked: function (l) { return 'You marked this one already, as ' + l + '.'; },
    tagInPool: 'Already in the pool',
    tagNew: 'New to us',
    tagYours: 'Yours',
    ownForced: 'GitHub says it is yours, so it gets checked twice',
    notePlain: 'Notes are plain words: no links, no markup.',
    cartFull: 'That is a full cart. Raise these before adding more.',
    poolSame: function (l) { return 'We had it down as ' + l + ' too.'; },
    poolSide: function (l) { return 'We had it down as ' + l + '. Close enough: same side of the line.'; },
    poolDiff: function (l) { return 'We had it down as ' + l + '. One of you is wrong, and we would like to know which.'; },
    poolNone: 'Nobody has said what state this one is in yet. You got there first.',
    left: function (n, of) { return n + ' of ' + of + ' left today'; },
    cartLeft: function (n) { return n > 0 ? n + ' left today' : 'None left today, more tomorrow'; },
    overLeft: function (n) { return 'Only ' + n + ' left today, so the rest wait on the cart'; },
    cartSignIn: 'Sign in to fill it',
    raising: 'Raising',
    raisedRest: 'Each one waits for somebody else to agree before it counts.',
    raisedLeft: function (n) { return n > 0 ? n + ' left today. They are in your pile below' : 'That was today’s last. They are in your pile below'; },
    notRaised: 'Not raised',
    keptOn: function (n) { return n === 1 ? 'One stays on the cart to try again later' : n + ' stay on the cart to try again later'; },
    signInCart: 'Sign in first. The cart will wait.',
    expired: 'Your session ran out. Sign in again; the cart will wait for you.',
    termsFirst: 'The terms come first. Nothing was sent.',
    offNow: 'Contributions were just switched off on this server. Nothing was sent.',
    network: 'Could not reach the server. Nothing was sent; try again in a moment.',
    odd: 'The server gave an answer we did not understand. Try again in a moment.',
    slowDown: function (s) { return 'Too many requests at once. Try again in ' + s + (s === 1 ? ' second.' : ' seconds.'); },
    signedOut: 'Signed out. Your cart stays in this browser until you come back.',
    termsNote: 'One thing first: read and accept the contributor terms.',
    termsBtn: 'Read the terms',
    banned: 'This account is not allowed to contribute.',
    signOut: 'Sign out',
    devBad: 'Letters, digits and dashes only, as on GitHub.',
    lookOut: 'Sign in, and we will hand you one.',
    lookIdle: 'Ready when you are.',
    lookEmpty: 'Nothing is waiting for a second look. Everybody’s finds have been checked, which will not last.',
    lookLeft: function (n) { return n === 1 ? '1 look left today' : n + ' looks left today'; },
    lookAgreeDone: 'Same side as the first digger. That label counts now.',
    lookAgreeWait: 'Same side as the first digger. It still wants another pair of eyes.',
    lookAgreeDisputed: 'Same side as the first digger. It is still disputed, so it waits for more looks.',
    lookDisagree: 'You see it differently. It waits for more looks, or for a maintainer.',
    lookSettledAgainst: 'That settles it. The first label was overturned.',
    lookAgain: 'Ask again',
    progOut: 'Sign in and the counting starts.',
    progZero: 'Nothing confirmed yet. One gets you <b>First Shovel</b>.',
    prog: function (n, m, next) { return 'You have <b>' + fmt.num(n) + '</b> confirmed. ' + fmt.num(m) + ' more to ' + next + '.'; },
    progMax: function (n) { return 'You have <b>' + fmt.num(n) + '</b> confirmed. There are no more medals, which has never stopped anyone.'; },
    need: function (n) { return fmt.num(n) + ' confirmed'; },
    medalNote: 'A label counts once somebody else has checked it',
    states: { pending: 'Waiting for a look', confirmed: 'Confirmed', disputed: 'Disputed', rejected: 'Overturned', withdrawn: 'Withdrawn' },
    looks: function (got, need) { return got + ' of ' + need + (need === 1 ? ' look' : ' looks'); },
    pileCount: function (n) { return n === 1 ? '1 raised' : fmt.num(n) + ' raised'; },
    pileFail: 'Could not load your pile just now.',
    deleted: function (labels, looks) {
      function count(n, one, many) { return n === 1 ? 'one ' + one : fmt.num(n) + ' ' + many; }
      var kept = [];
      if (labels) kept.push(count(labels, 'label', 'labels'));
      if (looks) kept.push(count(looks, 'second look', 'second looks'));
      if (!kept.length) return 'Your account is gone. There was nothing else of yours to keep.';
      var list = kept.join(' and ');
      return 'Your account is gone. Your ' + list.replace(/^one /, '') + (labels + looks === 1 ? ' stays' : ' stay') +
        ', with nothing tying ' + (labels + looks === 1 ? 'it' : 'them') + ' to you.';
    },
    termsBad: 'These are not the terms the server expects. Reload the page and read them again.',
    termsLoadFail: 'Could not load the terms here. Read them on their own page, then come back.'
  };

  var MAX_BATCH = 25;
  /* Refusals worth another try later: those items stay on the cart. */
  var RETRY = { daily_limit: 1, unchecked: 1, github_busy: 1, github_unreachable: 1, github_failed: 1, lookup_unavailable: 1, rate_limited: 1 };
  var NOTE_BAD = /<\s*[a-zA-Z\/!?]|&[a-zA-Z#][a-zA-Z0-9]*;|https?:\/\/|www\.|\b[a-z0-9-]+\.(com|net|org|io|ru|xyz|top|info)\b/i;

  /* ------------------------------------------------------------------------
     Storage
     preview: one key, { cart: [...], total: n }
     live:    one key per login, { cart: [...] }; medals already celebrated per login
     ------------------------------------------------------------------------ */

  var PREVIEW_KEY = 'necromancer.dig.v1';
  var LIVE_KEY = 'necromancer.dig.live.v1.';
  var MEDAL_KEY = 'necromancer.dig.medals.v1.';

  function readJSON(key) {
    try { return JSON.parse(win.localStorage.getItem(key) || 'null'); } catch (e) { return null; }
  }
  function writeJSON(key, value) {
    try { win.localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* private mode: keep going in memory */ }
  }
  function forget(key) {
    try { win.localStorage.removeItem(key); } catch (e) { /* ignore */ }
  }
  function cleanCart(list) {
    return Array.isArray(list) ? list.filter(function (c) { return c && c.full_name && LABELS[c.label]; }) : [];
  }

  var store = { cart: [], total: 0 };   // the active cart (and the preview total)
  var storeKey = null;                  // where save() writes; null means nowhere

  function useStore(key) {
    storeKey = key;
    store = { cart: [], total: 0 };
    if (!key) return;
    var saved = readJSON(key);
    if (saved && typeof saved === 'object') {
      store.cart = cleanCart(saved.cart);
      if (key === PREVIEW_KEY && isFinite(+saved.total) && +saved.total >= 0) store.total = Math.floor(+saved.total);
    }
  }
  function save() {
    if (!storeKey) return;
    writeJSON(storeKey, storeKey === PREVIEW_KEY ? store : { cart: store.cart });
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
  var markMsg = $('mark-msg');

  var cartList = $('cart-list');
  var cartEmpty = $('cart-empty');
  var cartCount = $('cart-count');
  var cartLeft = $('cart-left');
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
  var medalNote = $('medal-note');
  var previewOpts = $('preview-opts');

  var mode = null;         // 'preview' or 'live', once decided
  var me = null;           // the last GET /api/me answer (live)
  var csrf = '';
  var current = null;      // the project on the bench
  var choice = null;       // the chosen label value
  var token = 0;           // guards against late answers

  /* ------------------------------------------------------------------------
     Messages
     ------------------------------------------------------------------------ */

  function say(text, tone) {
    statusEl.textContent = text || '';
    setTone(statusEl, tone);
  }
  function markSay(text) { markMsg.textContent = text || ''; }
  function cartNote(text, tone) {
    cartStatus.innerHTML = '<p class="cart__note"' + (tone ? ' data-tone="' + tone + '"' : '') + '>' + esc(text) + '</p>';
  }

  /* ------------------------------------------------------------------------
     Parsing what the visitor typed
     ------------------------------------------------------------------------ */

  var OWNER = '[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})';
  var NAME = '[A-Za-z0-9._-]{1,100}';
  var RE_URL = new RegExp('^(?:https?:\\/\\/)?(?:www\\.)?github\\.com\\/(' + OWNER + ')\\/(' + NAME + ')(?:\\/.*|[?#].*)?$', 'i');
  var RE_PAIR = new RegExp('^(' + OWNER + ')\\/(' + NAME + ')$');
  var RE_LOGIN = new RegExp('^' + OWNER + '$');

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
     Project records (sample, GitHub, the server, or unreachable)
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

  /* The facts the server sends (lookup and second look share the shape). */
  function fromFacts(r) {
    r = r || {};
    var full = String(r.full_name || '');
    var readme = cleanReadme(r.readme_start || '');
    var known = r.stars != null;
    return {
      full_name: full, url: 'https://github.com/' + full,
      description: r.description || '', stars: known ? +r.stars || 0 : null, language: r.language || '',
      created: r.created || null, pushed: r.last_push || null, licence: known ? licenceOf(r.license) : null,
      archived: !!r.archived, readme: readme, readmeState: readme ? 'ok' : 'none',
      ai: null, state: 'found', later: false
    };
  }

  function fromLookup(body) {
    var rec = fromFacts(body.repo);
    var pool = body.pool || {};
    rec.ai = pool.status || null;
    rec.inPool = !!pool.in_pool;
    rec.own = !!body.own;
    if (!body.allowed) {
      rec.state = 'blocked';
      rec.verdict = body.refusal && body.refusal.message ? body.refusal.message : '';
    } else if (pool.already_marked) {
      rec.state = 'blocked';
      var l = LABELS[pool.already_marked];
      rec.verdict = LIVE.alreadyMarked(l ? l.name : String(pool.already_marked));
    }
    return rec;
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
     GitHub (preview only: public API, no token, 6 second timeout)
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
        paintReadme(rec, specimen);
      }, function (err) {
        if (mine !== token || current !== rec) return;
        rec.readmeState = err.kind === '404' ? 'none' : 'later';
        paintReadme(rec, specimen);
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
     The API (live only). Same origin, the session cookie rides along, and
     every state-changing call carries the CSRF token from GET /api/me.
     Errors come back as Error objects with status, code and retryAfter.
     ------------------------------------------------------------------------ */

  function cookie(name) {
    var m = new RegExp('(?:^|; )' + name + '=([^;]*)').exec(doc.cookie || '');
    return m ? decodeURIComponent(m[1]) : '';
  }

  function apiError(status, code, message, retryAfter) {
    var e = new Error(message || code);
    e.status = status;
    e.code = code;
    e.retryAfter = retryAfter || 0;
    return e;
  }

  function call(method, url, body, retried) {
    var ctrl = typeof AbortController === 'function' ? new AbortController() : null;
    var timer = win.setTimeout(function () { if (ctrl) ctrl.abort(); }, 15000);
    var headers = { Accept: 'application/json' };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (method !== 'GET') headers['X-CSRF-Token'] = csrf || cookie('necro_csrf');
    return fetch(url, {
      method: method, headers: headers, credentials: 'same-origin', cache: 'no-store',
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: ctrl ? ctrl.signal : undefined
    }).then(function (res) {
      win.clearTimeout(timer);
      var type = res.headers.get('content-type') || '';
      var wait = parseInt(res.headers.get('retry-after') || '0', 10) || 0;
      if (type.indexOf('application/json') < 0) throw apiError(res.status, 'not_json', '', wait);
      return res.json().then(function (json) {
        if (res.ok) return json;
        var err = json && json.error ? json.error : {};
        throw apiError(res.status, err.code || 'error', err.message || '', wait);
      }, function () { throw apiError(res.status, 'not_json', '', wait); });
    }, function () {
      win.clearTimeout(timer);
      throw apiError(0, 'network', '');
    }).catch(function (e) {
      /* A stale token (the session changed in another tab): fetch a fresh one and try once more. */
      if (e.status === 403 && e.code === 'csrf' && !retried) {
        return refreshMe().then(function () { return call(method, url, body, true); });
      }
      throw e;
    });
  }

  /* What to tell people about a failed call. Also reacts to an expired session or a ban. */
  function explain(err) {
    if (!err || err.code === 'network') return LIVE.network;
    if (err.status === 401) { signedOutNow(LIVE.expired); return LIVE.expired; }
    if (err.code === 'banned') { applyBanned(); return LIVE.banned; }
    if (err.code === 'contributions_off') return LIVE.offNow;
    if (err.code === 'rate_limited') return LIVE.slowDown(err.retryAfter || 30);
    if (err.code === 'not_json' || !err.message) return LIVE.odd;
    return err.message;
  }

  function signedIn() { return !!(me && me.signed_in && me.user); }

  /* ------------------------------------------------------------------------
     I. Find it
     ------------------------------------------------------------------------ */

  function find(raw) {
    token++;   // forget any answer still on its way
    form.classList.remove('is-busy');
    hideMatches();
    var p = parse(raw);
    if (p.kind === 'empty') { clearBench(); say(MSG.empty, 'warn'); input.focus(); return; }
    if (p.kind === 'invalid') { clearBench(); say(MSG.notGithub, 'warn'); return; }
    if (p.kind === 'word') { clearBench(); showMatches(p.q); return; }
    if (inCart(p.full)) { clearBench(); say(MSG.already, 'warn'); return; }
    if (mode === 'live') { lookUp(p); return; }
    var r = sampleRepo(p.full);
    if (r) { present(fromSample(r)); return; }
    askGitHub(p);
  }

  /* Live: the server asks GitHub, checks the rules and says whether it is in the pool. */
  function lookUp(p) {
    if (!signedIn()) { clearBench(); say(LIVE.signInFirst, 'warn'); return; }
    var mine = ++token;
    form.classList.add('is-busy');
    say(MSG.asking(p.full), 'busy');
    present(loadingRecord(p), { quiet: true });
    call('GET', '/api/lookup?repo=' + encodeURIComponent(p.full)).then(function (body) {
      if (mine !== token) return;
      form.classList.remove('is-busy');
      if (!body || !body.repo) { clearBench(); say(LIVE.odd, 'warn'); return; }
      if (inCart(body.repo.full_name)) { clearBench(); say(MSG.already, 'warn'); return; }
      present(fromLookup(body));
    }, function (err) {
      if (mine !== token) return;
      form.classList.remove('is-busy');
      clearBench();
      say(explain(err), 'warn');
    });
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
     The specimen sheet (used by Find and by the second look)
     ------------------------------------------------------------------------ */

  function fact(label, valueHTML, cls, aside) {
    return '<div class="fact"><dt>' + label + '</dt><dd' + (cls ? ' class="' + cls + '"' : '') + '>' + valueHTML + '</dd>' +
      (aside ? '<dd class="fact__aside">' + aside + '</dd>' : '') + '</div>';
  }

  function sheetHTML(rec, nameId) {
    var waiting = rec.state === 'loading';
    var later = rec.state === 'offline';
    var pending = waiting ? '<span class="fact__val--wait">…</span>' : later ? '<span class="fact__val--faint">-</span>' : null;
    var dash = '<span class="fact__val--faint">-</span>';

    var stars = pending || (rec.stars == null ? dash : '<span' + (rec.state === 'blocked' ? ' class="fact__val--ember"' : '') + '>' + fmt.num(rec.stars) + '</span>');
    var lang = pending || (rec.language
      ? '<span class="lang-dot" data-lang="' + esc(rec.language) + '"></span>' + esc(rec.language)
      : '<span class="fact__val--faint">Not stated</span>');
    var born = pending || (rec.created ? esc(fmt.year(rec.created)) : dash);
    var since = rec.pushed ? fmt.since(rec.pushed) : null;
    var touched = pending || (since ? '<span' + (since.dormant ? ' class="fact__val--ember"' : '') + '>' + esc(since.label) + '</span>' : dash);
    var lic = pending || (rec.licence ? '<span' + (rec.licence.faint ? ' class="fact__val--faint"' : '') + '>' + esc(rec.licence.text) + '</span>' : dash);

    var desc = rec.description
      ? '<p class="specimen__desc">' + esc(rec.description) + '</p>'
      : (waiting || later ? '' : '<p class="specimen__desc specimen__desc--none">No description</p>');

    var tags = (rec.archived ? '<span class="tag">Archived on GitHub</span>' : '') +
      (rec.inPool === true ? '<span class="tag tag--quiet">' + LIVE.tagInPool + '</span>' : '') +
      (rec.inPool === false ? '<span class="tag tag--quiet">' + LIVE.tagNew + '</span>' : '') +
      (rec.own ? '<span class="tag tag--quiet">' + LIVE.tagYours + '</span>' : '');

    var verdict = rec.state === 'blocked' ? (rec.verdict || MSG.tooFamous(rec.stars)) : rec.state === 'offline' ? MSG.offline : '';

    return '<header class="specimen__bar">' +
        '<h3 class="specimen__title">What we can see</h3>' +
        '<a class="btn btn--ghost btn--sm specimen__open" href="' + esc(rec.url) + '" target="_blank" rel="noopener">Open on GitHub</a>' +
      '</header>' +
      '<div class="specimen__main">' +
        '<div class="specimen__ident">' +
          '<p class="specimen__name" id="' + nameId + '" tabindex="-1">' + nameHTML(rec.full_name) + '</p>' +
          desc +
          '<div class="specimen__tags">' + tags + '</div>' +
          (rec.state === 'found' || rec.state === 'loading' ? '<div class="specimen__readme" data-readme></div>' : '') +
        '</div>' +
        (later ? '' : '<dl class="specimen__facts">' +
          fact('Stars', stars, '', 'Shown for the record, since stars do not count here either') +
          fact('Language', lang) +
          fact('Born', born) +
          fact('Last updated', touched) +
          fact('Licence', lic) +
        '</dl>') +
      '</div>' +
      (verdict ? '<p class="specimen__verdict">' + esc(verdict) + '</p>' : '');
  }

  function present(rec, opts) {
    opts = opts || {};
    current = rec;
    resetMark();

    specimen.setAttribute('data-state', rec.state);
    specimen.innerHTML = sheetHTML(rec, 'specimen-name');
    paintReadme(rec, specimen);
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

    if (rec.state === 'blocked') { say(rec.verdict || MSG.tooFamous(rec.stars), 'sr'); lockMark(true); }
    else if (rec.state === 'offline') { say(MSG.offline, 'sr'); lockMark(false); }
    else if (rec.state === 'found') { say(MSG.found(rec.full_name), 'sr'); lockMark(false); }
    else lockMark(true);

    /* The server checks ownership; the tick can add caution, never remove it. */
    if (rec.own && rec.state === 'found') {
      mineInput.checked = true;
      mineInput.disabled = true;
      mineNote.textContent = LIVE.ownForced;
    }
    progress();
  }

  function paintReadme(rec, root) {
    var box = root.querySelector('[data-readme]');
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
    mineInput.disabled = false;
    mineNote.textContent = '';
    markSay('');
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
    var note = noteInput.value.trim().slice(0, 160);
    if (mode === 'live') {
      if (store.cart.length >= MAX_BATCH) { markSay(LIVE.cartFull); return; }
      if (note && NOTE_BAD.test(note)) { markSay(LIVE.notePlain); noteInput.focus(); return; }
    }
    var item = {
      full_name: rec.full_name,
      label: choice,
      note: note,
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
    var st = String(item.ai || '').toUpperCase();
    if (mode === 'live') {
      if (!LABELS[st]) return LIVE.poolNone;
      if (st === item.label) return LIVE.poolSame(LABELS[st].name);
      if (LABELS[st].keep === LABELS[item.label].keep) return LIVE.poolSide(LABELS[st].name);
      return LIVE.poolDiff(LABELS[st].name);
    }
    if (!LABELS[st]) return MSG.aiNone;
    return st === item.label ? MSG.aiSame(LABELS[st].name) : MSG.aiDiff(LABELS[st].name);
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

  function renderAllowance() {
    if (!raising) raiseBtn.disabled = false;
    if (mode !== 'live') { cartLeft.textContent = ''; return; }
    if (!signedIn()) { cartLeft.textContent = store.cart.length ? '' : LIVE.cartSignIn; return; }
    var a = me.allowance || {};
    var rem = +a.remaining || 0;
    cartLeft.textContent = store.cart.length > rem && rem > 0 ? LIVE.overLeft(rem) : LIVE.cartLeft(rem);
    setTone(cartLeft, rem === 0 ? 'warn' : '');
    if (!raising) raiseBtn.disabled = rem === 0;   // nothing would go through until tomorrow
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
        (c.why ? '<span class="citem__why">' + esc(c.why) + '</span>' : '') +
        '</li>';
    }).join('');
    if (justAdded) cartList.scrollTop = cartList.scrollHeight;

    if (!keepBones) paintBones(justAdded ? n - 1 : Infinity);
    if (justAdded) cartStatus.innerHTML = '';
    $('cart-pill-n').textContent = n;
    renderAllowance();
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
    cartNote(MSG.removed(gone.full_name));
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
    cartNote(MSG.emptied);
    input.focus();
  });

  /* The bones lift out of the cart, then the cart is drawn as it now is. */
  function liftBones() {
    handcart.classList.add('is-raising');
    win.setTimeout(function () {
      handcart.classList.remove('is-raising');
      paintBones(Infinity);
    }, reduced() ? 0 : 900);
  }

  raiseBtn.addEventListener('click', function () {
    if (mode === 'live') { raiseLive(); return; }
    var n = store.cart.length;
    if (!n) return;
    var before = store.total;
    store.total += n;
    store.cart = [];
    save();

    var fresh = MEDALS.filter(function (m) { return before < m.at && store.total >= m.at; });
    liftBones();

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

  /* Live: send up to MAX_BATCH; each project succeeds or fails on its own. */
  var raising = false;
  function raiseLive() {
    if (!store.cart.length || raising) return;
    if (!signedIn()) { cartNote(LIVE.signInCart, 'warn'); return; }
    if (me.terms && !me.terms.accepted) {
      openTerms(function (ok) { if (ok) raiseLive(); else cartNote(LIVE.termsFirst, 'warn'); });
      return;
    }
    raising = true;
    raiseBtn.disabled = true;
    clearBtn.disabled = true;
    cartStatus.innerHTML = '<p class="cart__note" data-tone="busy">' + esc(LIVE.raising) + '</p>';
    var batch = store.cart.slice(0, MAX_BATCH);
    var items = batch.map(function (c) {
      return { repo: c.full_name, label: c.label, note: c.note || null, is_owner: !!c.mine };
    });

    call('POST', '/api/contributions', { items: items }).then(function (res) {
      var accepted = res.accepted || [];
      var refused = res.refused || [];
      var why = {};
      refused.forEach(function (r) { why[String(r.repo).toLowerCase()] = r; });
      var keep = [], dropped = [];
      batch.forEach(function (c) {
        var r = why[c.full_name.toLowerCase()];
        if (!r) return;                       // accepted
        if (RETRY[r.code]) { c.why = r.message; keep.push(c); }
        else dropped.push(r);
      });
      store.cart = keep.concat(store.cart.slice(MAX_BATCH));
      save();

      if (accepted.length) liftBones();
      renderCart(false, accepted.length > 0);
      if (accepted.length && store.cart.length) win.setTimeout(function () { cartEmpty.hidden = true; }, 0);

      var left = typeof res.remaining_today === 'number' ? res.remaining_today : null;
      var html = '';
      if (accepted.length) {
        html += '<div class="raised is-new" tabindex="-1">' +
          '<p class="raised__line"><span class="raised__n">' + esc(MSG.raised(accepted.length)) + '</span> ' + esc(LIVE.raisedRest) + '</p>' +
          (left !== null ? '<p class="raised__small">' + esc(LIVE.raisedLeft(left)) + '</p>' : '') +
          '</div>';
      }
      var problems = dropped.concat(refused.filter(function (r) { return RETRY[r.code]; }));
      if (problems.length) {
        html += '<div class="refused' + (accepted.length ? '' : ' is-new') + '" tabindex="-1">' +
          '<p class="refused__head">' + esc(LIVE.notRaised) + '</p><ul class="refused__list">' +
          problems.map(function (r) {
            return '<li><span class="refused__name">' + nameHTML(r.repo) + '</span><span class="refused__why">' + esc(r.message) + '</span></li>';
          }).join('') + '</ul>' +
          (keep.length ? '<p class="raised__small">' + esc(LIVE.keptOn(keep.length)) + '</p>' : '') +
          '</div>';
      }
      cartStatus.innerHTML = html;
      var first = cartStatus.querySelector('[tabindex="-1"]');
      if (first) first.focus({ preventScroll: true });
      renderSuggestions();
      refreshMe().then(function () { loadPile(true); }, noop);
    }, function (err) {
      var msg = explain(err);
      if (err.code === 'terms') {
        if (me.terms) me.terms.accepted = false;
        openTerms(function (ok) { if (ok) raiseLive(); else cartNote(LIVE.termsFirst, 'warn'); });
      }
      cartNote(msg, 'warn');
    }).then(function () {
      raising = false;
      raiseBtn.disabled = false;
      clearBtn.disabled = false;
      renderAllowance();
    });
  }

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
     The second look (live): a project somebody else raised, without their label
     ------------------------------------------------------------------------ */

  var bench = $('bench');
  var benchLine = $('bench-line');
  var benchSmall = $('bench-small');
  var lookStart = $('look-start');
  var lookForm = $('look-form');
  var lookSheet = $('look-sheet');
  var lookNote = $('look-note');
  var lookSubmit = $('look-submit');
  var lookPass = $('look-pass');
  var lookDone = $('look-done');
  var lookVerdict = $('look-verdict');
  var lookAfter = $('look-after');
  var lookNext = $('look-next');
  var lookMsg = $('look-msg');
  var benchParts = Array.prototype.slice.call(bench.querySelectorAll('[data-when]'));

  /* The same five cards as step II, with their own names and ids. */
  var lookLabels = labelsEl.cloneNode(true);
  Array.prototype.forEach.call(lookLabels.querySelectorAll('[id]'), function (el) { el.id = 'look-' + el.id; });
  Array.prototype.forEach.call(lookLabels.querySelectorAll('[aria-labelledby],[aria-describedby]'), function (el) {
    ['aria-labelledby', 'aria-describedby'].forEach(function (a) {
      var v = el.getAttribute(a);
      if (v) el.setAttribute(a, v.split(/\s+/).map(function (id) { return 'look-' + id; }).join(' '));
    });
  });
  lookLabels.setAttribute('aria-label', 'What state is it in?');
  $('look-labels').appendChild(lookLabels);
  var lookRadios = Array.prototype.slice.call(lookLabels.querySelectorAll('.lcard__input'));
  lookRadios.forEach(function (r) { r.name = 'look-label'; r.checked = false; });

  var look = { item: null, skip: [], choice: null, busy: false, state: 'out' };

  function setBench(state) {
    look.state = state;
    bench.setAttribute('data-state', state);
    benchParts.forEach(function (el) {
      el.hidden = el.getAttribute('data-when').split(' ').indexOf(state) < 0;
    });
  }
  function lookSay(text, tone) {
    lookMsg.textContent = text || '';
    setTone(lookMsg, tone);
  }
  function looksLeft() {
    return signedIn() && me.allowance ? LIVE.lookLeft(+me.allowance.looks_remaining || 0) : '';
  }

  function renderLookShell() {
    if (!signedIn()) {
      look.item = null;
      setBench('out');
      benchLine.textContent = LIVE.lookOut;
      benchSmall.textContent = '';
      return;
    }
    if (look.state === 'out') {
      setBench('idle');
      benchLine.textContent = LIVE.lookIdle;
      lookStart.textContent = 'Hand me one';
    }
    benchSmall.textContent = looksLeft();
    if (look.state === 'done') lookAfter.textContent = looksLeft();
  }

  function resetLookMarks() {
    look.choice = null;
    lookRadios.forEach(function (r) { r.checked = false; r.closest('.lcard').classList.remove('is-on'); });
    lookLabels.classList.remove('has-choice');
    lookNote.value = '';
    lookSubmit.disabled = true;
  }

  lookRadios.forEach(function (r) {
    r.addEventListener('change', function () {
      look.choice = r.value;
      lookRadios.forEach(function (x) { x.closest('.lcard').classList.toggle('is-on', x.checked); });
      lookLabels.classList.add('has-choice');
      lookSubmit.disabled = false;
    });
  });

  function nextLook() {
    if (!signedIn() || look.busy) return;
    if (me.terms && !me.terms.accepted) {
      openTerms(function (ok) { if (ok) nextLook(); });
      return;
    }
    look.busy = true;
    lookSay('');
    setBench('busy');
    var q = look.skip.length ? '?skip=' + look.skip.slice(-50).join(',') : '';
    call('GET', '/api/review/next' + q).then(function (res) {
      if (!res || !res.item) {
        look.item = null;
        setBench('empty');
        benchLine.textContent = LIVE.lookEmpty;
        lookStart.textContent = LIVE.lookAgain;
        benchSmall.textContent = looksLeft();
        lookSay(LIVE.lookEmpty, 'sr');
        return;
      }
      look.item = res.item;
      var rec = fromFacts(res.item.repo);
      lookSheet.setAttribute('data-state', rec.state);
      lookSheet.innerHTML = sheetHTML(rec, 'look-name');
      paintReadme(rec, lookSheet);
      resetLookMarks();
      setBench('item');
      var name = $('look-name');
      var box = bench.getBoundingClientRect();
      if (box.top < 0 || box.top > win.innerHeight * .5) bench.scrollIntoView({ behavior: reduced() ? 'auto' : 'smooth', block: 'start' });
      if (name) name.focus({ preventScroll: true });
    }, function (err) {
      look.item = null;
      var msg = explain(err);
      if (!signedIn()) { renderLookShell(); lookSay(msg, 'warn'); return; }
      if (err.code === 'terms') {
        if (me.terms) me.terms.accepted = false;
        setBench('idle');
        openTerms(function (ok) { if (ok) nextLook(); });
        return;
      }
      setBench('idle');
      benchLine.textContent = LIVE.lookIdle;
      lookSay(msg, 'warn');
    }).then(function () { look.busy = false; });
  }

  lookStart.addEventListener('click', nextLook);
  lookNext.addEventListener('click', nextLook);
  lookPass.addEventListener('click', function () {
    if (look.item) look.skip.push(+look.item.contribution_id);
    look.item = null;
    nextLook();
  });

  lookForm.addEventListener('submit', function (e) {
    e.preventDefault();
    if (!look.item || !look.choice || look.busy) return;
    var note = lookNote.value.trim().slice(0, 160);
    if (note && NOTE_BAD.test(note)) { lookSay(LIVE.notePlain, 'warn'); lookNote.focus(); return; }
    look.busy = true;
    lookSubmit.disabled = true;
    lookSay('');
    call('POST', '/api/review', { ticket: look.item.ticket, label: look.choice, note: note || null }).then(function (res) {
      var line;
      if (res.agreed) line = res.state === 'confirmed' ? LIVE.lookAgreeDone : res.state === 'disputed' ? LIVE.lookAgreeDisputed : LIVE.lookAgreeWait;
      else line = res.state === 'rejected' ? LIVE.lookSettledAgainst : LIVE.lookDisagree;
      look.item = null;
      lookVerdict.textContent = line;
      lookAfter.textContent = '';
      setBench('done');
      /* The bench just got much shorter: keep the answer on screen. */
      var box = bench.getBoundingClientRect();
      if (box.top < 0 || box.bottom > win.innerHeight) bench.scrollIntoView({ behavior: reduced() ? 'auto' : 'smooth', block: 'center' });
      lookDone.focus({ preventScroll: true });
      refreshMe().then(function () { lookAfter.textContent = looksLeft(); }, noop);
    }, function (err) {
      var msg = explain(err);
      if (err.code === 'bad_ticket' || err.code === 'not_reviewable') {
        look.item = null;
        setBench('idle');
        benchLine.textContent = LIVE.lookIdle;
        lookStart.textContent = 'Hand me one';
      } else if (err.code === 'terms') {
        if (me.terms) me.terms.accepted = false;
        openTerms(noop);
      } else if (!signedIn()) {
        renderLookShell();
      } else {
        lookSubmit.disabled = !look.choice;
      }
      lookSay(msg, 'warn');
    }).then(function () { look.busy = false; });
  });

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

  /* Live: confirmed labels; preview: the running total. */
  function medalCount() {
    if (mode !== 'live') return store.total;
    return signedIn() && me.counts ? +me.counts.confirmed || 0 : 0;
  }
  function earnedIds() {
    var t = medalCount(), ids = {};
    MEDALS.forEach(function (m) { if (t >= m.at) ids[m.id] = true; });
    if (mode === 'live' && signedIn() && me.medals && Array.isArray(me.medals.earned)) {
      me.medals.earned.forEach(function (m) { if (m && m.id) ids[m.id] = true; });   // kept once awarded
    }
    return ids;
  }

  function paintMedals(fresh) {
    var t = medalCount();
    var ids = earnedIds();
    var live = mode === 'live';
    MEDALS.forEach(function (m) {
      var li = medalRow.querySelector('[data-medal="' + m.id + '"]');
      var earned = !!ids[m.id];
      li.classList.toggle('is-earned', earned);
      if (!earned) li.classList.remove('is-fresh');
      li.querySelector('.medal__state').textContent = earned ? 'Earned' : 'Not yet';
      li.querySelector('.medal__new').hidden = fresh.indexOf(m) < 0;
      li.querySelector('.medal__need').textContent = live ? LIVE.need(m.at) : fmt.num(m.at) + ' raised';
    });

    var next = null, prevAt = 0;
    for (var i = 0; i < MEDALS.length; i++) {
      if (t < MEDALS[i].at) { next = MEDALS[i]; break; }
      prevAt = MEDALS[i].at;
    }
    var C = live ? LIVE : MSG;
    if (live && !signedIn()) medalLine.textContent = LIVE.progOut;
    else if (t === 0) medalLine.innerHTML = C.progZero;
    else if (next) medalLine.innerHTML = C.prog(t, next.at - t, esc(next.name));
    else medalLine.innerHTML = C.progMax(t);
    var frac = next ? (t - prevAt) / (next.at - prevAt) : 1;
    medalMeter.style.setProperty('--m', (Math.max(0, Math.min(1, frac)) * 100).toFixed(1) + '%');
    medalNote.textContent = live ? LIVE.medalNote : MSG.medalNote;

    if (live) {
      var c = signedIn() && me.counts ? me.counts : {};
      $('tally-pending').textContent = fmt.num(c.pending || 0);
      $('tally-disputed').textContent = fmt.num(c.disputed || 0);
      $('tally-looks').textContent = fmt.num(c.looks || 0);
    }

    Array.prototype.forEach.call(previewOpts.querySelectorAll('[data-total]'), function (b) {
      b.setAttribute('aria-pressed', String(!live && +b.getAttribute('data-total') === t));
    });
  }

  function celebrate(fresh) {
    if (!fresh.length) return;
    medalStatus.textContent = MSG.medalNew(fresh.map(function (m) { return m.name; }));
    pendingFresh = fresh.map(function (m) { return m.id; });
    if (medalsInView) playFresh();
  }

  function setTotal(total, before) {
    store.total = Math.max(0, Math.floor(total));
    save();
    var fresh = MEDALS.filter(function (m) { return before < m.at && store.total >= m.at; });
    paintMedals(fresh);
    celebrate(fresh);
  }

  /* Live: medals that arrived since this browser last saw them (somebody checked a label while you were away). */
  function liveFresh() {
    if (!signedIn()) return [];
    var key = MEDAL_KEY + String(me.user.login).toLowerCase();
    var seen = readJSON(key);
    seen = Array.isArray(seen) ? seen : [];
    var ids = earnedIds();
    writeJSON(key, Object.keys(ids));
    return MEDALS.filter(function (m) { return ids[m.id] && seen.indexOf(m.id) < 0; });
  }

  previewOpts.addEventListener('click', function (e) {
    var b = e.target.closest('[data-total]');
    if (!b || mode === 'live') return;
    var before = store.total;
    medalStatus.textContent = '';
    setTotal(+b.getAttribute('data-total'), before);
  });

  /* ------------------------------------------------------------------------
     Your pile (live)
     ------------------------------------------------------------------------ */

  var yours = $('yours');
  var pileList = $('pile-list');
  var pileEmpty = $('pile-empty');
  var pileCount = $('pile-count');
  var pileMore = $('pile-more');
  var pileMsg = $('pile-msg');
  var pile = { rows: [], total: 0, owner: null, busy: false };

  function shortDate(iso) {
    var t = Date.parse(iso);
    if (isNaN(t)) return '';
    try { return new Date(t).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' }); }
    catch (e) { return String(iso).slice(0, 10); }
  }

  function loadPile(reset) {
    if (!signedIn() || pile.busy) return;
    pile.busy = true;
    var offset = reset ? 0 : pile.rows.length;
    var owner = me.user.login;
    call('GET', '/api/contributions/mine?limit=20&offset=' + offset).then(function (res) {
      if (!signedIn() || me.user.login !== owner) return;
      var rows = Array.isArray(res.contributions) ? res.contributions : [];
      pile.owner = owner;
      pile.rows = reset ? rows : pile.rows.concat(rows);
      pile.total = +res.total || 0;
      pileMsg.textContent = '';
      renderPile();
    }, function (err) {
      pileMsg.textContent = err.status === 401 ? explain(err) : LIVE.pileFail;
    }).then(function () { pile.busy = false; });
  }

  function renderPile() {
    pileCount.textContent = pile.total ? LIVE.pileCount(pile.total) : '';
    pileEmpty.hidden = pile.rows.length > 0;
    pileList.innerHTML = pile.rows.map(function (c) {
      var L = LABELS[c.label] || { name: String(c.label || ''), verdict: '' };
      var state = String(c.state || 'pending');
      return '<li class="prow" data-state="' + esc(state) + '">' +
        '<a class="prow__name" href="https://github.com/' + esc(c.repo) + '" target="_blank" rel="noopener">' + nameHTML(c.repo) + '</a>' +
        '<span class="prow__marks">' +
          '<span class="stamp stamp--s" data-verdict="' + esc(L.verdict) + '">' + esc(L.name) + '</span>' +
          '<span class="prow__state">' + esc(LIVE.states[state] || state) + '</span>' +
        '</span>' +
        '<span class="prow__meta">' +
          esc(LIVE.looks(+c.looks_received || 0, +c.looks_needed || 1)) +
          (c.own ? ' · yours' : '') +
          (c.created_at ? ' · ' + esc(shortDate(c.created_at)) : '') +
        '</span>' +
        (c.note ? '<span class="prow__note">' + esc(c.note) + '</span>' : '') +
        '</li>';
    }).join('');
    pileMore.hidden = pile.rows.length >= pile.total;
  }

  function clearPile() {
    pile = { rows: [], total: 0, owner: null, busy: false };
    renderPile();
    pileMsg.textContent = '';
  }

  pileMore.addEventListener('click', function () { loadPile(false); });

  /* ------------------------------------------------------------------------
     Your account (live): download, delete
     ------------------------------------------------------------------------ */

  var deleteOpen = $('delete-open');
  var deleteBox = $('delete-box');
  var deleteName = $('delete-name');
  var deleteGo = $('delete-go');
  var acctMsg = $('acct-msg');

  function closeDelete() {
    deleteBox.hidden = true;
    deleteOpen.setAttribute('aria-expanded', 'false');
    deleteName.value = '';
    deleteGo.disabled = true;
  }
  deleteOpen.addEventListener('click', function () {
    var open = deleteBox.hidden;
    if (!open) { closeDelete(); return; }
    deleteBox.hidden = false;
    deleteOpen.setAttribute('aria-expanded', 'true');
    acctMsg.textContent = '';
    deleteName.focus();
  });
  $('delete-keep').addEventListener('click', function () { closeDelete(); deleteOpen.focus(); });
  deleteName.addEventListener('input', function () {
    deleteGo.disabled = !signedIn() || deleteName.value.trim().toLowerCase() !== String(me.user.login).toLowerCase();
  });
  deleteBox.addEventListener('submit', function (e) {
    e.preventDefault();
    if (deleteGo.disabled || !signedIn()) return;
    var login = String(me.user.login).toLowerCase();
    deleteGo.disabled = true;
    call('DELETE', '/api/me').then(function (res) {
      forget(LIVE_KEY + login);
      forget(MEDAL_KEY + login);
      closeDelete();
      acctMsg.textContent = LIVE.deleted(+res.labels_kept_anonymously || 0, +res.looks_kept_anonymously || 0);
      yours.setAttribute('data-kept', 'true');
      signedOutNow(null);
    }, function (err) {
      deleteGo.disabled = false;
      acctMsg.textContent = explain(err);
    });
  });

  /* ------------------------------------------------------------------------
     The contributor terms (live): loaded from terms.html into a dialog
     ------------------------------------------------------------------------ */

  var termsDlg = $('terms-dlg');
  var termsBody = $('terms-body');
  var termsMsg = $('terms-msg');
  var termsAccept = $('terms-accept');
  var termsVersion = null;     // data-version of the loaded text
  var termsCb = null;

  function loadTerms() {
    if (termsVersion !== null) return Promise.resolve(termsVersion);
    return fetch('terms.html', { credentials: 'same-origin', cache: 'no-cache' }).then(function (r) {
      if (!r.ok) throw new Error('terms');
      return r.text();
    }).then(function (html) {
      var parsed = new DOMParser().parseFromString(html, 'text/html');
      var art = parsed.getElementById('terms');
      if (!art) throw new Error('terms');
      Array.prototype.forEach.call(art.querySelectorAll('script'), function (s) { s.remove(); });
      var node = doc.importNode(art, true);
      node.removeAttribute('id');
      node.removeAttribute('aria-labelledby');
      termsBody.innerHTML = '';
      termsBody.appendChild(node);
      termsVersion = art.getAttribute('data-version') || '';
      return termsVersion;
    });
  }

  function openTerms(cb) {
    termsCb = cb || null;
    termsMsg.textContent = '';
    termsAccept.disabled = true;
    if (typeof termsDlg.showModal === 'function') { if (!termsDlg.open) termsDlg.showModal(); }
    else termsDlg.setAttribute('open', '');
    loadTerms().then(function (v) {
      if (me && me.terms && v !== me.terms.current) { termsMsg.textContent = LIVE.termsBad; return; }
      termsAccept.disabled = false;
    }, function () {
      termsBody.innerHTML = '<p class="terms-dlg__fail">' + esc(LIVE.termsLoadFail) + '</p>';
    });
  }

  function closeTerms(ok) {
    if (typeof termsDlg.close === 'function') { if (termsDlg.open) termsDlg.close(); }
    else termsDlg.removeAttribute('open');
    var cb = termsCb;
    termsCb = null;
    if (cb) cb(ok);
  }

  termsAccept.addEventListener('click', function () {
    if (!me || !me.terms) return;
    termsAccept.disabled = true;
    call('POST', '/api/me/terms', { version: me.terms.current }).then(function () {
      me.terms.accepted = true;
      if (me.blocked && me.blocked.code === 'terms') me.blocked = null;
      renderWho();
      closeTerms(true);
      refreshMe().catch(noop);
    }, function (err) {
      termsAccept.disabled = false;
      termsMsg.textContent = explain(err);
    });
  });
  $('terms-cancel').addEventListener('click', function () { closeTerms(false); });
  termsDlg.addEventListener('cancel', function (e) { e.preventDefault(); closeTerms(false); });

  /* ------------------------------------------------------------------------
     Who is signed in (live)
     ------------------------------------------------------------------------ */

  var whoOut = $('who-out');
  var whoIn = $('who-in');
  var whoNoteEl = $('who-note');
  var loginBtn = $('login-btn');
  var devForm = $('dev-form');
  var devLogin = $('dev-login');
  var stickyNote = null;    // a message that outlives the next repaint (signed out, session ran out)

  function whoNote(text, tone, action) {
    whoNoteEl.innerHTML = '';
    if (!text) return;
    var p = doc.createElement('p');
    p.className = 'who__msg';
    p.textContent = text;
    setTone(p, tone);
    whoNoteEl.appendChild(p);
    if (action) {
      var b = doc.createElement('button');
      b.type = 'button';
      b.className = 'btn btn--sm';
      b.textContent = action.label;
      b.addEventListener('click', action.fn);
      whoNoteEl.appendChild(b);
    }
  }

  function renderWho() {
    var banned = !!(me && me.banned);
    var inn = signedIn();
    var sign = (me && me.sign_in) || {};
    whoOut.hidden = inn || banned;
    loginBtn.hidden = !sign.github;
    loginBtn.href = '/api/auth/login?next=' + encodeURIComponent(win.location.pathname + win.location.search);
    devForm.hidden = inn || banned || !sign.dev;
    whoIn.hidden = !inn;
    yours.hidden = !inn && yours.getAttribute('data-kept') !== 'true';
    yours.setAttribute('data-signed', inn ? 'in' : 'out');

    if (inn) {
      yours.removeAttribute('data-kept');
      var u = me.user;
      $('who-login').textContent = u.login;
      var face = $('who-face');
      face.innerHTML = '';
      if (typeof u.avatar_url === 'string' && /^https:\/\//i.test(u.avatar_url)) {
        var img = doc.createElement('img');
        img.alt = '';
        img.width = 36;
        img.height = 36;
        img.src = u.avatar_url;
        face.appendChild(img);
      } else {
        face.textContent = String(u.login || '?').charAt(0).toUpperCase();
      }
      var a = me.allowance || {};
      $('who-left').textContent = LIVE.left(+a.remaining || 0, +a.daily_limit || 0);
    }

    if (banned) whoNote(LIVE.banned, 'warn', { label: LIVE.signOut, fn: logout });
    else if (inn && me.blocked && me.blocked.code === 'terms') whoNote(LIVE.termsNote, '', { label: LIVE.termsBtn, fn: function () { openTerms(noop); } });
    else if (inn && me.blocked) whoNote(me.blocked.message, 'warn');
    else if (stickyNote) whoNote(stickyNote, '');
    else whoNote('');
    if (inn) stickyNote = null;
  }

  var lastRefresh = 0;
  function refreshMe() {
    lastRefresh = Date.now();
    return call('GET', '/api/me').then(function (body) {
      if (body && body.contributions_enabled === false) {
        whoNote(LIVE.offNow, 'warn');
        return body;
      }
      applyMe(body);
      return body;
    }, function (err) {
      if (err.code === 'banned') applyBanned();
      throw err;
    });
  }

  function applyMe(body) {
    if (!body || typeof body !== 'object') return;
    me = body;
    if (body.csrf_token) csrf = body.csrf_token;
    var login = signedIn() ? String(me.user.login) : null;
    var key = login ? LIVE_KEY + login.toLowerCase() : null;
    if (key !== storeKey) {
      useStore(key);
      clearBench();
      receipt.innerHTML = '';
      cartStatus.innerHTML = '';
      renderCart(false);
      renderSuggestions();
      look.skip = [];
      look.state = signedIn() ? 'out' : look.state;
    } else {
      renderAllowance();
    }
    renderWho();
    renderLookShell();
    var fresh = liveFresh();
    paintMedals(fresh);
    celebrate(fresh);
    if (login && pile.owner !== login) loadPile(true);
    if (!login) clearPile();
  }

  function applyBanned() {
    me = { contributions_enabled: true, signed_in: false, banned: true, sign_in: {} };
    if (storeKey) { useStore(null); renderCart(false); }
    clearBench();
    renderWho();
    renderLookShell();
    paintMedals([]);
    clearPile();
  }

  /* Signed out on purpose, by deleting the account, or because the session ran out. */
  function signedOutNow(note) {
    stickyNote = note || null;
    me = { contributions_enabled: true, signed_in: false, sign_in: (me && me.sign_in) || {}, terms: (me && me.terms) || null };
    applyMe(me);
    refreshMe().catch(noop);
  }

  function logout() {
    call('POST', '/api/auth/logout', {}).then(function () {
      signedOutNow(LIVE.signedOut);
    }, function (err) {
      whoNote(explain(err), 'warn');
    });
  }
  $('logout-btn').addEventListener('click', logout);

  devForm.addEventListener('submit', function (e) {
    e.preventDefault();
    var login = devLogin.value.trim();
    if (!RE_LOGIN.test(login)) { whoNote(LIVE.devBad, 'warn'); devLogin.focus(); return; }
    call('POST', '/api/auth/dev-login', { login: login }).then(function (res) {
      if (res && res.csrf_token) csrf = res.csrf_token;
      stickyNote = null;
      return refreshMe();
    }).catch(function (err) { whoNote(explain(err), 'warn'); });
  });

  /* Coming back to the tab: somebody may have checked a label meanwhile. */
  function maybeRefresh() {
    if (mode !== 'live' || !signedIn() || Date.now() - lastRefresh < 15000) return;
    refreshMe().then(function () { loadPile(true); }, noop);
  }
  doc.addEventListener('visibilitychange', function () { if (doc.visibilityState === 'visible') maybeRefresh(); });
  win.addEventListener('focus', maybeRefresh);

  /* ------------------------------------------------------------------------
     Mode
     ------------------------------------------------------------------------ */

  function setMode(m, opts) {
    mode = m;
    doc.documentElement.setAttribute('data-mode', m);
    $('off-note').hidden = !(opts && opts.off);
    useStore(m === 'preview' ? PREVIEW_KEY : null);
    renderCart(false);
    renderSuggestions();
    paintMedals([]);
    progress();
  }

  function boot() {
    if (win.location.protocol === 'file:' || !win.fetch) { setMode('preview'); return; }
    var done = false;
    var guard = win.setTimeout(function () { if (!done) { done = true; setMode('preview'); } }, 6000);
    call('GET', '/api/me').then(function (body) {
      if (done) return;
      done = true;
      win.clearTimeout(guard);
      if (!body || typeof body.contributions_enabled !== 'boolean') { setMode('preview'); return; }
      if (!body.contributions_enabled) { setMode('preview', { off: true }); return; }
      setMode('live');
      lastRefresh = Date.now();
      applyMe(body);
    }, function (err) {
      if (done) return;
      done = true;
      win.clearTimeout(guard);
      if (err.code === 'banned') { setMode('live'); applyBanned(); return; }
      setMode('preview');
    });
  }

  /* ------------------------------------------------------------------------
     Boot
     ------------------------------------------------------------------------ */

  var vineBox = doc.querySelector('.dig__head-vine');
  if (vineBox && typeof N.vine === 'function') {
    vineBox.innerHTML = N.vine({ height: 300, width: 64, side: 'right', seed: 'the-dig', leaves: 7, lean: 10, tendrils: 1 });
    var v = vineBox.firstChild;
    win.setTimeout(function () { v.classList.add('is-grown'); }, reduced() ? 0 : 500);
  }

  setBench('out');
  lockMark(true);
  boot();
})();
