/* ==========================================================================
   Summon: search over the sample plot, entirely in the browser.

   Exposes
     Necro.search(query, {lang})  set the input, apply the language filter,
                                  run the search and render it (never scrolls)
     Necro.rank(query, {lang})    the scorer alone -> [{repo, score, cover, pct}]

   Scoring is deterministic and never reads stars. Per query term: the best
   field hit (keywords > name > topics > epitaph > description > domain >
   excerpt), with partial credit for synonyms, prefixes and name fragments,
   weighted by how rare the term is in the corpus. Then a coverage multiplier
   (how many distinct terms the repo answers) and a small exact-phrase bonus.
   A language named in the query boosts that language; the chips filter hard.
   ========================================================================== */
(function () {
  'use strict';

  var Necro = window.Necro;
  if (!Necro) return;

  var doc = document;
  var data = Necro.data || {};
  var esc = Necro.esc;

  /* ------------------------------------------------------------------------
     Text: normalise, stopwords, stemming, synonyms
     ------------------------------------------------------------------------ */

  var STOP = toSet(
    'a an the for to of in on with and or but nor that this these those is are was were be been being ' +
    'i im me my mine we us our you your it its they them their there here ' +
    'need needs want wants wanna would could should can will shall may might must ' +
    'into from by as at about over across via per than then so such too very really just only also ' +
    'how what which who whom whose where when why whatever ' +
    'some any all each every much lot lots one ones am do does did doing done ' +
    'has have had having not no if else without ' +
    'tool tools library libraries lib libs package packages thing things something anything stuff ' +
    'way ways kind sort make makes get gets got find finds finding use uses using used like ' +
    'good best better simple small easy nice help helps let lets please looking look run runs running right correct'
  );

  /* Synonym groups, written as plain words; stemmed when the index is built.
     Grown from the keywords people actually find in the sample data. */
  var SYNONYMS = [
    'js javascript ecmascript es6',
    'ts typescript',
    'py python pip pypi',
    'go golang',
    'rs rust cargo crate',
    'node nodejs npm',
    'cli terminal command commandline console shell tty',
    'img image picture photo pic',
    'screenshot screencapture capture grab',
    'db database sql nosql',
    'auth authentication login oauth',
    'password secret credential keychain keyring vault',
    'parse parser parsing',
    'decode decoder decoding deserialize',
    'fast quick speed performance efficient blazing rapid performant faster fastest',
    'math maths mathematics numeric numerical arithmetic calculation',
    'precision precise bignum bigint multiprecision decimal',
    'job task scheduler cron',
    'background worker',
    'dedupe dedup duplicate deduplication similar similarity lookalike',
    'split segment segmentation tokenize tokenizer tokenization tokenise tokeniser',
    'chinese mandarin cjk',
    'japanese sjis cjk',
    'machine computer uname hostname',
    'count number tally',
    'secure security safe safely',
    'automate automation automated automatic',
    'pr pull merge',
    'repo repository project codebase',
    'many multiple bulk batch mass several',
    'watch watcher',
    'monitor monitoring observability metric',
    'config configuration setting preference dotfiles',
    'folder directory dir',
    'validate validation validator verify',
    'format formatting formatter pretty prettify beautify indent',
    'serialize serialise stringify dump marshal',
    'encode encoding charset codec',
    'tree hierarchy nested mptt',
    'cookie consent gdpr',
    'persist persistence storage localstorage store',
    'font typeface webfont',
    'rss atom feed aggregator',
    'pager less paging',
    'editor edit editing vim emacs',
    'extension addon plugin',
    'browser chrome firefox chromium',
    'share sharing transfer',
    'voice speech alexa assistant',
    'phonetic phonetics acoustic acoustics audio',
    'astronomy astrophysics astronomical sky telescope',
    'weather forecast meteorology metar',
    'aviation airport aerodrome flight aircraft',
    'pathfinding routing navigation route astar',
    'gene genomic genomics dna bioinformatics sequencing biology metagenomics',
    'quantum qubit qec',
    'polynomial horner',
    'provenance lineage prov',
    'diagram flowchart bpmn',
    'protobuf proto grpc protoc',
    'build bazel',
    'webhook hook',
    'codemod refactor refactoring migration',
    'ddos flood attack',
    'firewall packet ebpf xdp',
    'websocket socket realtime signaling webrtc',
    'simulation simulator simulate',
    'infrastructure devops ops sysadmin admin',
    'jmx java jvm mbean',
    'bmc ipmi redfish baremetal',
    'ip ipv4 ipv6 cidr subnet netmask',
    'network networking',
    'react jsx',
    'vue pinia',
    'ui component widget',
    'sanity cms headless',
    'query queries querying',
    'typed types typing typesafe',
    'retro homebrew emulator emulation vintage',
    'csv tsv column tabular',
    'test testing unittest snapshot',
    'resolve resolver resolution',
    'bundler webpack bundle bundling',
    'ast estree',
    'upscale upscaling superresolution',
    'denoise denoising noise',
    'nlp linguistic linguistics',
    'llm gpt transformer qwen',
    'hash hashing fingerprint perceptual',
    'compare comparison diff',
    'upload uploader',
    'download downloader'
  ];

  /* Query words that name a language: boost that language's repos. */
  var LANG_WORDS = {
    python: 'Python', py: 'Python',
    javascript: 'JavaScript', js: 'JavaScript',
    typescript: 'TypeScript', ts: 'TypeScript',
    go: 'Go', golang: 'Go',
    rust: 'Rust', rs: 'Rust'
  };
  /* More languages, used only when the data has repos in them. Names that are also everyday
     words ("shell", "swift", "dart", "r") stay out: "shell script" is a request, not a language. */
  var MORE_LANG_WORDS = {
    java: 'Java', kotlin: 'Kotlin', scala: 'Scala', ruby: 'Ruby', php: 'PHP', perl: 'Perl', lua: 'Lua',
    haskell: 'Haskell', elixir: 'Elixir', erlang: 'Erlang', clojure: 'Clojure', ocaml: 'OCaml', zig: 'Zig',
    nim: 'Nim', julia: 'Julia', cpp: 'C++', csharp: 'C#', fsharp: 'F#', fortran: 'Fortran', groovy: 'Groovy',
    elm: 'Elm', purescript: 'PureScript', racket: 'Racket', scheme: 'Scheme', solidity: 'Solidity',
    objc: 'Objective-C', vlang: 'V', gleam: 'Gleam'
  };
  function learnLanguages(names) {
    var have = Object.create(null);
    names.forEach(function (n) { have[n] = true; });
    Object.keys(MORE_LANG_WORDS).forEach(function (w) {
      var L = MORE_LANG_WORDS[w];
      if (L && have[L]) LANG_WORDS[w] = L;
    });
  }
  /* Close cousins get part of the boost (TypeScript is JavaScript with opinions). */
  var LANG_KIN = { JavaScript: 'TypeScript', TypeScript: 'JavaScript' };

  var FIELD_WEIGHT = {
    keywords: 5, name: 4.5, topics: 3.5, lang: 3.5, epitaph: 3,
    description: 2.5, domain: 1.5, excerpt: 1.2
  };
  var TEXT_FIELDS = ['keywords', 'name', 'topics', 'epitaph', 'description', 'domain', 'excerpt'];

  /* Match quality: how much a kind of hit is worth relative to an exact one. */
  var Q_EXACT = 1, Q_SYN = .82, Q_PREFIX = .6, Q_FRAGMENT = .5;

  var MAX_RESULTS = 8;
  var MAX_TERMS = 24;

  function toSet(str) {
    var s = Object.create(null);
    str.split(/\s+/).forEach(function (w) { if (w) s[w] = true; });
    return s;
  }

  /* Lowercase, strip punctuation, split on whitespace, hyphens, underscores, dots, slashes. */
  function words(text) {
    return String(text == null ? '' : text)
      .toLowerCase()
      .replace(/['’]/g, '')
      .split(/[^a-z0-9]+/)
      .filter(function (w) { return w.length > 1 || /\d/.test(w); });
  }

  var VOWEL = /[aeiouy]/;

  /* Light stemming, the same for queries and documents: plurals, -ing, -ed, -ly,
     then a final silent e, so "parse", "parses" and "parsing" all meet at "pars". */
  function stem(w) {
    if (w.length < 4 || /\d/.test(w)) return w;
    if (/ies$/.test(w) && w.length > 4) w = w.slice(0, -3) + 'y';
    else if (/sses$/.test(w)) w = w.slice(0, -2);
    else if (/(x|z|ch|sh)es$/.test(w)) w = w.slice(0, -2);
    else if (/[^su]s$/.test(w) && !/is$/.test(w)) w = w.slice(0, -1);

    var m;
    if (w.length > 5 && (m = /^(.+?)ing$/.exec(w)) && VOWEL.test(m[1])) w = undouble(m[1]);
    else if (w.length > 5 && (m = /^(.+?)ed$/.exec(w)) && VOWEL.test(m[1])) w = undouble(m[1]);
    else if (w.length > 5 && /[^l]ly$/.test(w)) w = w.slice(0, -2);

    if (w.length > 4 && /[^e]e$/.test(w)) w = w.slice(0, -1);
    return w;
  }
  /* "running" -> "runn" -> "run"; but keep "process", "install", "buzz". */
  function undouble(w) {
    return (/([^aeiouylsz])\1$/.test(w)) ? w.slice(0, -1) : w;
  }

  /* stem -> list of stems it may stand for (itself first). */
  var synIndex = Object.create(null);
  SYNONYMS.forEach(function (line) {
    var group = line.split(/\s+/).map(stem);
    group.forEach(function (s) {
      var list = synIndex[s] || (synIndex[s] = []);
      group.forEach(function (o) { if (o !== s && list.indexOf(o) < 0) list.push(o); });
    });
  });

  /* ------------------------------------------------------------------------
     Index: an inverted index over every repo, built once per repo list.
     post[stem] holds one number per repo that has the stem: (record << 7) | field bits.
     A query only touches the repos that share a word with it, so a pool of
     twenty thousand answers as fast as the hand-picked fifty.
     ------------------------------------------------------------------------ */

  var NF = TEXT_FIELDS.length;
  var FW = TEXT_FIELDS.map(function (f) { return FIELD_WEIGHT[f]; });
  var NAME_F = TEXT_FIELDS.indexOf('name');
  var PHRASE_CHECK = 60;   // only the best few candidates are checked for an exact phrase

  function seq(text) {
    return words(text).filter(function (w) { return !STOP[w]; }).map(stem);
  }

  function newEngine() {
    return { recs: [], post: Object.create(null), vocab: [], n: 0, buf: null, mark: null };
  }

  function addRepo(E, r) {
    var dom = Necro.domain ? Necro.domain(r.domain) : null;
    var texts = [
      (r.keywords || []).join(' '),
      r.name || r.full_name,
      (r.topics || []).join(' '),
      r.epitaph,
      r.description,
      dom ? dom.name : '',
      r.excerpt
    ];
    var masks = Object.create(null);
    for (var f = 0; f < NF; f++) {
      var ws = words(texts[f]);
      for (var k = 0; k < ws.length; k++) {
        if (STOP[ws[k]]) continue;
        var st = stem(ws[k]);
        masks[st] = (masks[st] | 0) | (1 << f);
      }
    }
    var i = E.recs.length;
    for (var s in masks) (E.post[s] || (E.post[s] = [])).push((i << 7) | masks[s]);
    E.recs.push({
      repo: r,
      lang: r.language || '',
      compactName: String(r.name || '').toLowerCase().replace(/[^a-z0-9]/g, '')
    });
  }

  function finish(E) {
    E.n = E.recs.length;
    E.vocab = Object.keys(E.post).sort();
    E.buf = new Float32Array(E.n * NF);      // per term: best match quality per record and field
    E.mark = new Uint8Array(E.n);
    E.raw = new Float64Array(E.n);
    E.cov = new Float64Array(E.n);
    E.content = new Uint8Array(E.n);
    E.seen = new Uint8Array(E.n);
    return E;
  }

  function usable(list) {
    var seen = Object.create(null);
    return (Array.isArray(list) ? list : []).filter(function (r) {
      var k = r && (r.id || r.full_name);
      if (!k || seen[k]) return false;
      seen[k] = true;
      return true;
    });
  }

  function buildNow(list) {
    var E = newEngine();
    usable(list).forEach(function (r) { addRepo(E, r); });
    return finish(E);
  }

  /* Big lists are indexed in slices between frames, so the page never stalls. */
  function buildSoon(list, done) {
    var E = newEngine();
    var items = usable(list);
    var at = 0;
    var later = typeof window.requestIdleCallback === 'function'
      ? function (fn) { window.requestIdleCallback(fn, { timeout: 120 }); }
      : function (fn) { window.setTimeout(fn, 0); };
    function step(deadline) {
      var until = Date.now() + 12;
      while (at < items.length) {
        addRepo(E, items[at++]);
        if ((at & 63) === 0 && Date.now() > until && !(deadline && deadline.timeRemaining && deadline.timeRemaining() > 2)) break;
      }
      if (at < items.length) later(step);
      else done(finish(E));
    }
    later(step);
  }

  var engine = buildNow(data.repos);

  /* ------------------------------------------------------------------------
     Query parsing and matching
     ------------------------------------------------------------------------ */

  /* -> [{stem, word, syns, lang, prefix}] ; prefix: may match as a prefix */
  function parseQuery(q, live) {
    var raw = words(q).slice(0, 64);
    var typingLast = live && /[a-z0-9]$/i.test(String(q));
    var seen = Object.create(null);
    var terms = [];
    raw.forEach(function (w, i) {
      if (STOP[w]) return;
      var s = stem(w);
      if (seen[s]) return;
      seen[s] = true;
      var typing = typingLast && i === raw.length - 1;
      var known = engine.post[s] || synIndex[s];
      terms.push({
        stem: s,
        word: w,
        syns: synIndex[s] || [],
        lang: LANG_WORDS[w] || null,
        prefix: typing ? s.length >= 2 : (!known && s.length >= 3)
      });
    });
    return terms.slice(0, MAX_TERMS);
  }

  /* Best quality with which term t matches a single document stem d. */
  function matchStem(t, d) {
    if (d === t.stem) return Q_EXACT;
    if (t.syns.indexOf(d) > -1) return Q_SYN;
    if (t.prefix && d.length > t.stem.length && d.lastIndexOf(t.stem, 0) === 0) return Q_PREFIX;
    return 0;
  }

  /* First index in the sorted vocabulary at or after s. */
  function lowerBound(arr, s) {
    var lo = 0, hi = arr.length;
    while (lo < hi) {
      var mid = (lo + hi) >>> 1;
      if (arr[mid] < s) lo = mid + 1; else hi = mid;
    }
    return lo;
  }

  /* Every record term t touches, with its score.
     -> {recs:[i], score:[..], quality:[..], content:[0|1]} ; recs.length is the document frequency. */
  function termHits(E, t) {
    var buf = E.buf, mark = E.mark, touched = [];
    function apply(list, q) {
      if (!list) return;
      for (var j = 0; j < list.length; j++) {
        var v = list[j], i = v >>> 7, m = v & 127, o = i * NF;
        if (!mark[i]) { mark[i] = 1; touched.push(i); }
        for (var f = 0; f < NF; f++) if ((m & (1 << f)) && buf[o + f] < q) buf[o + f] = q;
      }
    }
    apply(E.post[t.stem], Q_EXACT);
    for (var s = 0; s < t.syns.length; s++) apply(E.post[t.syns[s]], Q_SYN);
    if (t.prefix) {
      for (var p = lowerBound(E.vocab, t.stem); p < E.vocab.length; p++) {
        var d = E.vocab[p];
        if (d.lastIndexOf(t.stem, 0) !== 0) break;
        if (d.length > t.stem.length) apply(E.post[d], Q_PREFIX);
      }
    }
    /* Part of a run-together name ("jsonschema" for "schema"). */
    if (t.stem.length >= 5) {
      for (var r = 0; r < E.n; r++) {
        var on = r * NF + NAME_F;
        if (buf[on] === 0 && E.recs[r].compactName.indexOf(t.stem) > -1) {
          buf[on] = Q_FRAGMENT;
          if (!mark[r]) { mark[r] = 1; touched.push(r); }
        }
      }
    }
    /* A language named in the query. */
    var langHit = null;
    if (t.lang) {
      langHit = Object.create(null);
      for (var g = 0; g < E.n; g++) {
        var L = E.recs[g].lang;
        var c = L === t.lang ? FIELD_WEIGHT.lang : (LANG_KIN[t.lang] === L ? FIELD_WEIGHT.lang * .4 : 0);
        if (c) { langHit[g] = c; if (!mark[g]) { mark[g] = 1; touched.push(g); } }
      }
    }

    var out = { recs: [], score: [], quality: [], content: [] };
    for (var k = 0; k < touched.length; k++) {
      var i = touched[k], o = i * NF, best = 0, sum = 0;
      for (var f = 0; f < NF; f++) {
        var q = buf[o + f];
        if (!q) continue;
        buf[o + f] = 0;
        var cf = FW[f] * q;
        sum += cf;
        if (cf > best) best = cf;
      }
      mark[i] = 0;
      var textBest = best;
      if (langHit && langHit[i]) { sum += langHit[i]; if (langHit[i] > best) best = langHit[i]; }
      if (!best) continue;
      out.recs.push(i);
      out.score.push(Math.min(best * 1.6, best + .25 * (sum - best)));
      out.quality.push(Math.min(1, best / 3));
      out.content.push(!t.lang && textBest > 0 ? 1 : 0);
    }
    return out;
  }

  /* Do the query's terms appear in order, consecutively, in the repo's name, epitaph or description? */
  function hasPhrase(terms, r) {
    if (terms.length < 2) return false;
    var stems = terms.map(function (t) { return t.stem; });
    return [seq(r.name), seq(r.epitaph), seq(r.description)].some(function (p) {
      outer:
      for (var i = 0; i + stems.length <= p.length; i++) {
        for (var k = 0; k < stems.length; k++) if (p[i + k] !== stems[k]) continue outer;
        return true;
      }
      return false;
    });
  }

  /* Best match: 86 to 97% when well covered, honestly lower (55 to 70%) when not. */
  function topPercent(cover) {
    if (cover >= .6) return 86 + 11 * (cover - .6) / .4;
    if (cover <= .4) return 55 + 15 * Math.max(0, cover) / .4;
    return 70 + 16 * (cover - .4) / .2;
  }

  /* rank(query, {lang, live}) -> [{repo, score, cover, pct}] best first, at most 8.
     Rarer terms say more: each term is weighted by a smoothed inverse document frequency. */
  function rank(query, opts) {
    opts = opts || {};
    var E = engine;
    var terms = parseQuery(query, opts.live);
    if (!terms.length || !E.n) return [];

    var hits = terms.map(function (t) { return termHits(E, t); });
    var weights = hits.map(function (h) { return Math.log(1 + E.n / (h.recs.length || .5)); });
    var totalW = weights.reduce(function (a, b) { return a + b; }, 0) || 1;
    var hasContent = terms.some(function (t) { return !t.lang; });
    var filter = opts.lang || '';

    var raw = E.raw, cov = E.cov, content = E.content, seen = E.seen, cand = [];
    hits.forEach(function (h, ti) {
      var w = weights[ti];
      for (var k = 0; k < h.recs.length; k++) {
        var i = h.recs[k];
        if (!seen[i]) { seen[i] = 1; cand.push(i); raw[i] = 0; cov[i] = 0; content[i] = 0; }
        raw[i] += w * h.score[k];
        cov[i] += w * h.quality[k];
        if (h.content[k]) content[i] = 1;
      }
    });

    var scored = [];
    for (var c = 0; c < cand.length; c++) {
      var i = cand[c];
      seen[i] = 0;
      var rec = E.recs[i];
      if (filter && rec.lang !== filter) continue;
      if (!raw[i] || (hasContent && !content[i])) continue;
      var cv = cov[i] / totalW;
      scored.push({ repo: rec.repo, score: raw[i] * (.25 + .75 * Math.pow(cv, 1.4)), cover: cv });
    }

    function order(a, b) {
      return (b.score - a.score) || (b.cover - a.cover) ||
        String(a.repo.full_name).localeCompare(String(b.repo.full_name));
    }
    scored.sort(order);
    if (!scored.length) return [];

    /* The phrase bonus (15%) can only reorder near neighbours: check the leaders only. */
    if (terms.length > 1) {
      var head = scored.slice(0, PHRASE_CHECK);
      head.forEach(function (x) { if (hasPhrase(terms, x.repo)) x.score *= 1.15; });
      head.sort(order);
      scored = head.concat(scored.slice(PHRASE_CHECK));
    }

    var top = scored[0];
    var floor = top.score * .035;
    var out = scored.filter(function (x) { return x.score >= floor && x.cover >= .1; }).slice(0, MAX_RESULTS);
    var best = topPercent(top.cover);
    out.forEach(function (x, i) {
      var ratio = x.score / top.score;
      x.pct = i === 0 ? Math.round(best) : Math.round(41 + (best - 41) * Math.pow(ratio, .6));
    });
    /* Rounding can tie a lower rank with a higher one; keep the column strictly honest. */
    for (var j = 1; j < out.length; j++) if (out[j].pct > out[j - 1].pct) out[j].pct = out[j - 1].pct;
    return out;
  }

  /* Does this displayed word answer any of the query's terms? (for quiet highlighting) */
  function answers(terms, word) {
    if (STOP[word]) return false;
    var d = stem(word);
    for (var i = 0; i < terms.length; i++) if (!terms[i].lang && matchStem(terms[i], d)) return true;
    return false;
  }

  Necro.rank = function (query, opts) {
    return rank(query, opts).map(function (x) { return { repo: x.repo, score: x.score, cover: x.cover, pct: x.pct }; });
  };

  /* ------------------------------------------------------------------------
     The section
     ------------------------------------------------------------------------ */

  var section = doc.getElementById('summon');
  var form = section && section.querySelector('.summon__form');
  var input = section && doc.getElementById('summon-q');
  var stage = section && section.querySelector('.summon__stage');
  if (!section || !form || !input || !stage) return;

  var shell = section.querySelector('.summon') || section;
  var statusEl = section.querySelector('.summon__status');
  var langGroup = section.querySelector('.summon__langs');
  var dead = section.querySelector('.summon__sort-opt--dead');

  var suggestions = (Array.isArray(data.suggestions) ? data.suggestions : []).filter(Boolean);
  var lang = '';
  var debounce = 0;
  var swapTimer = 0;
  var lastKey = null;   // signature of the stage on screen, to skip identical re-renders
  var visible = false;

  var sprout = section.querySelector('.field__sprout');
  if (sprout && !sprout.firstChild && Necro.sprout) sprout.innerHTML = Necro.sprout();

  /* Animations wait until the stage is on screen (the hero hands off from far above). */
  Necro.observe(stage, function (e) {
    if (e.isIntersecting && !visible) {
      visible = true;
      stage.classList.add('is-visible');
    }
  }, { threshold: .05 });

  /* ---- Rendering ---- */

  function splitName(r) {
    var full = String(r.full_name || '');
    var cut = full.indexOf('/');
    return {
      owner: r.owner || (cut > -1 ? full.slice(0, cut) : ''),
      name: r.name || (cut > -1 ? full.slice(cut + 1) : full)
    };
  }

  /* Epitaph with the words that answered the query quietly marked. */
  function marked(text, terms) {
    return String(text || '').split(/([A-Za-z0-9]+)/).map(function (part, i) {
      if (i % 2 === 0) return esc(part);
      return answers(terms, part.toLowerCase())
        ? '<mark class="summon-row__hit">' + esc(part) + '</mark>'
        : esc(part);
    }).join('');
  }

  function rowHTML(x, i, terms) {
    var r = x.repo;
    var nm = splitName(r);
    return '<li class="summon__item" style="--i:' + i + '">' +
      '<button type="button" class="summon-row' + (i === 0 ? ' summon-row--top' : '') + '" data-repo-id="' + esc(r.id || r.full_name) + '" aria-haspopup="dialog">' +
        '<span class="summon-row__rank" aria-hidden="true">' + (i + 1) + '</span>' +
        '<span class="summon-row__name">' + (nm.owner ? '<span class="summon-row__owner">' + esc(nm.owner) + '/</span>' : '') + esc(nm.name) + '</span>' +
        '<span class="summon-row__epitaph">' + marked(r.epitaph || r.description, terms) + '</span>' +
        '<span class="summon-row__meta">' + Necro.meta(r) + '</span>' +
        '<span class="summon-row__seal">' + Necro.seal(r) + '</span>' +
        '<span class="summon-row__res">' +
          '<span class="summon-row__bar" aria-hidden="true"><span class="summon-row__fill" style="--p:' + (x.pct / 100).toFixed(2) + '"></span></span>' +
          '<span class="summon-row__pct"><span class="sr-only">resonance </span>' + x.pct + '%</span>' +
          '<span class="summon-row__go" aria-hidden="true"></span>' +
        '</span>' +
      '</button></li>';
  }

  function asksHTML(list, cls) {
    return list.map(function (q, i) {
      return '<li class="' + cls + '__item" style="--i:' + i + '">' +
        '<span class="' + cls + '__num" aria-hidden="true">' + (i + 1) + '</span>' +
        '<button type="button" class="' + cls + '__ask" data-query="' + esc(q) + '">' + esc(q) + '</button></li>';
    }).join('');
  }

  function idleHTML() {
    if (!suggestions.length) return '';
    return '<div class="summon__idle">' +
      '<h3 class="summon__idle-title">Things people ask the dead</h3>' +
      '<ol class="summon__asks">' + asksHTML(suggestions, 'summon__asks') + '</ol></div>';
  }

  function emptyHTML(elsewhere) {
    var picks = suggestions.slice(0, 4);
    return '<div class="summon__empty">' +
      (elsewhere ? '<p class="summon__elsewhere">' + elsewhere + (elsewhere === 1 ? ' answer lies' : ' answers lie') +
        ' outside ' + esc(lang) + '. <button type="button" class="summon__widen" data-lang="">Search every language</button></p>' : '') +
      (picks.length ? '<p class="summon__empty-label">Try asking</p><ul class="summon__tries">' +
        picks.map(function (q) { return '<li><button type="button" class="summon__try" data-query="' + esc(q) + '">' + esc(q) + '</button></li>'; }).join('') +
        '</ul>' : '') +
      '</div>';
  }

  function echo(q) {
    q = String(q).replace(/\s+/g, ' ').trim();
    return q.length > 64 ? q.slice(0, 62).trim() + '…' : q;
  }

  function setStatus(html, mode) {
    shell.setAttribute('data-mode', mode);
    if (!statusEl) return;
    statusEl.setAttribute('data-mode', mode);
    statusEl.innerHTML = html;
  }

  /* Swap the stage content: outgoing fades quickly, incoming rises with a stagger. */
  function swap(html, mode) {
    clearTimeout(swapTimer);
    var current = stage.firstElementChild;
    var animate = visible && !Necro.reduced && current;
    function put() {
      stage.setAttribute('data-mode', mode);
      stage.innerHTML = html;
    }
    if (!animate) { put(); return; }
    current.classList.add('is-leaving');
    swapTimer = setTimeout(put, 130);
  }

  function showIdle() {
    if (lastKey === 'idle') return;
    lastKey = 'idle';
    setStatus('', 'idle');
    swap(idleHTML(), 'idle');
  }

  var EMPTY_LINE = data.source === 'corpus'
    ? 'Nothing we have dug up answers that. Either nobody built it, or we have not dug there yet.'
    : 'Nothing in this small sample answers that. Either nobody built it, or we have not dug there yet.';

  /* Put a set of results (or the empty state) on the stage. */
  function show(q, terms, results, live) {
    /* What the rows would show, including which epitaph words are marked. */
    var key = lang + '\n' + results.map(function (x) {
      return x.repo.id + ':' + x.pct + ':' + marked(x.repo.epitaph, terms);
    }).join('\n');

    var where = lang ? ' in ' + esc(lang) : '';
    if (results.length) {
      setStatus('<span class="summon__count">' + results.length + '</span> dug up for ' +
        '<q class="summon__q">' + esc(echo(q)) + '</q>' + where, 'results');
      /* Same rows as on screen (e.g. a trailing space was typed): keep them still. */
      if (key === lastKey) return;
      lastKey = key;
      swap('<ol class="summon__results" aria-label="Results, most relevant first">' +
        results.map(function (x, i) { return rowHTML(x, i, terms); }).join('') + '</ol>', 'results');
    } else {
      var elsewhere = lang ? rank(q, { live: live }).length : 0;
      if (lastKey === 'empty:' + lang + elsewhere) return;
      lastKey = 'empty:' + lang + elsewhere;
      setStatus(EMPTY_LINE, 'empty');
      swap(emptyHTML(elsewhere), 'empty');
    }
  }

  /* Run the current input. live: as-you-type (idle when nothing meaningful is typed yet).
     The browser's own ranking paints at once; with an API, its answer replaces it when it comes. */
  function run(live) {
    clearTimeout(debounce);
    var q = input.value;
    var terms = parseQuery(q, live);
    apiShown = '';
    if (!String(q).trim() || (live && !terms.length)) { cancelApi(); showIdle(); return []; }
    var results = rank(q, { lang: lang, live: live });
    show(q, terms, results, live);
    askApi(q, live);
    lastLive = live;
    return results;
  }

  /* ---- The API's search (only when js/config.js names one) ---- */

  var apiTimer = 0;
  var apiCtrl = null;
  var apiShown = '';      // query + language the stage shows the API's answer for
  var lastLive = false;
  var API_DEBOUNCE = 320;

  function cancelApi() {
    clearTimeout(apiTimer);
    if (apiCtrl) { apiCtrl.abort(); apiCtrl = null; }
  }

  function askApi(q, live) {
    cancelApi();
    if (!Necro.apiOn) return;
    var langNow = lang;
    apiTimer = setTimeout(function () {
      apiCtrl = typeof AbortController === 'function' ? new AbortController() : null;
      Necro.api('/search', { q: q.trim(), language: langNow, limit: MAX_RESULTS }, { signal: apiCtrl && apiCtrl.signal, timeout: 3500 })
        .then(function (res) {
          if (input.value !== q || lang !== langNow) return;   // the reader has moved on
          var list = res && Array.isArray(res.results) ? res.results : null;
          if (!list) return;
          var results = [];
          list.forEach(function (x) {
            var r = x && x.repo ? Necro.addRepos([x.repo])[0] : null;
            if (r && results.length < MAX_RESULTS) results.push({ repo: r, pct: Math.max(1, Math.min(99, Math.round((+x.score || 0) * 100))) });
          });
          for (var i = 1; i < results.length; i++) if (results[i].pct > results[i - 1].pct) results[i].pct = results[i - 1].pct;
          apiShown = q + '\n' + langNow;
          show(q, parseQuery(q, live), results, live);
        })
        .catch(function () { /* keep the browser's own answer */ });
    }, live ? API_DEBOUNCE : 0);
  }

  /* ---- Language chips (the hard filter), built from the data ---- */

  var LANG_CHIPS = 6;   // "All" and five languages before the "+N more" toggle
  var langChips = null;

  /* Languages with repos to find, most repos first. Before the pool arrives, the ledger
     (the whole collection) and the hand-picked repos stand in for it. */
  function langItems() {
    var counts = Object.create(null);
    var poolRepos = Necro.pool.repos;
    if (poolRepos) {
      poolRepos.forEach(function (r) { if (r && r.language) counts[r.language] = (counts[r.language] || 0) + 1; });
    } else {
      var byLang = data.ledger && Array.isArray(data.ledger.byLanguage) ? data.ledger.byLanguage : [];
      byLang.forEach(function (x) { if (x && x.name) counts[x.name] = Math.max(counts[x.name] || 0, +x.count || 0); });
      (data.repos || []).forEach(function (r) { if (r && r.language && !(r.language in counts)) counts[r.language] = 1; });
    }
    var names = Object.keys(counts).sort(function (a, b) { return (counts[b] - counts[a]) || a.localeCompare(b); });
    learnLanguages(names);
    return [{ key: '', label: 'All' }].concat(names.map(function (n) {
      return { key: n, label: n, html: '<span class="lang-dot" data-lang="' + esc(n) + '"></span>' + esc(n) };
    }));
  }

  function renderLangs() {
    if (!langGroup) return;
    var items = langItems();
    if (lang && !items.some(function (it) { return it.key === lang; })) lang = '';
    /* One language (or none) leaves nothing to filter. */
    langGroup.hidden = items.length < 3;
    if (!langChips) {
      langChips = Necro.chipRow(langGroup, {
        items: items, selected: lang, attr: 'data-lang', max: LANG_CHIPS,
        onSelect: function (key) {
          setLang(key);
          if (input.value.trim()) run(false);
        }
      });
    } else {
      langChips.update(items);
      langChips.select(lang);
    }
  }

  function setLang(next) {
    lang = next || '';
    if (langChips) langChips.select(lang);
  }

  function langFrom(v) {
    if (!v) return '';
    var s = String(v).toLowerCase();
    if (s === 'all') return '';
    var hit = LANG_WORDS[s];
    return hit || '';
  }

  /* ---- Events ---- */

  form.addEventListener('submit', function (e) {
    e.preventDefault();
    run(false);
  });

  input.addEventListener('input', function () {
    clearTimeout(debounce);
    debounce = setTimeout(function () { run(true); }, 180);
  });

  input.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape' || !input.value) return;
    e.preventDefault();
    input.value = '';
    clearTimeout(debounce);
    showIdle();
  });

  /* Suggestions, retries and "search every language" live inside the stage. */
  stage.addEventListener('click', function (e) {
    var widen = e.target.closest('.summon__widen');
    if (widen) {
      setLang('');
      run(false);
      input.focus({ preventScroll: true });
      return;
    }
    var ask = e.target.closest('[data-query]');
    if (!ask) return;
    input.value = ask.getAttribute('data-query');
    run(false);
    input.focus({ preventScroll: true });
  });

  /* The one dead control: focusable, described, and inert. */
  if (dead) {
    dead.addEventListener('click', function (e) { e.preventDefault(); });
  }

  /* ---- Public entry point (the hero form calls this, then scrolls here) ---- */

  Necro.search = function (query, opts) {
    opts = opts || {};
    Necro.pool.load();
    input.value = String(query == null ? '' : query);
    if (opts.lang !== undefined) setLang(langFrom(opts.lang));
    return run(false).map(function (x) { return { repo: x.repo, pct: x.pct }; });
  };

  /* ---- Boot ---- */

  renderLangs();
  showIdle();

  /* The pool arrives: index it in slices, then quietly re-run whatever is on screen. */
  Necro.pool.ready(function (list) {
    if (!list) return;
    renderLangs();
    buildSoon(list.concat(data.repos || []), function (E) {
      engine = E;
      Necro.searchSize = E.n;
      var q = input.value;
      if (!q.trim() || apiShown === q + '\n' + lang) return;
      var terms = parseQuery(q, lastLive);
      if (lastLive && !terms.length) return;
      show(q, terms, rank(q, { lang: lang, live: lastLive }), lastLive);
    });
  });
  /* A search before the pool is in asks for it (the hero hands queries over without focusing here). */
  form.addEventListener('submit', function () { Necro.pool.load(); });
  if (Necro.pendingQuery) {
    var pending = Necro.pendingQuery;
    Necro.pendingQuery = null;
    Necro.search(pending, {});
  }
})();
