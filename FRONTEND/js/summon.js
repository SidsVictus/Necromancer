/* ==========================================================================
   Summon: search over the sample plot, entirely in the browser.

   Exposes
     Necro.search(query, {lang})  set the input, apply the language filter,
                                  run the search and render it (never scrolls)
     Necro.rank(query, {lang})    the scorer alone -> [{repo, score, cover, pct}]

   Scoring is deterministic and never reads stars. It is BM25F: each query word
   is scored across the fields (name and topics count most, then the
   description, then keywords and the README excerpt), weighted by how rare the
   word is in everything loaded. A result must answer most of the informative
   words, or it is not shown; an exact project name always comes first. Saying
   nothing beats padding the list with lucky one-word matches.
   A language named in the query leans towards it; the chips filter hard.
   ========================================================================== */
(function () {
  'use strict';

  var Necro = window.Necro;
  if (!Necro) return;

  var doc = document;
  var data = Necro.data || {};
  var esc = Necro.esc;

  /* ------------------------------------------------------------------------
     Text: tokens, stopwords, stemming, synonyms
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
    'app apps application applications program programs software project projects module modules ' +
    'many several various way ways kind sort make makes get gets got find finds finding use uses using used like ' +
    'good best better simple small easy easily nice help helps let lets please looking look right correct ' +
    'written write built build based implementation implemented support supports allow allows provide provides'
  );

  /* Words that mean the same thing, written as plain words; stemmed when the index is built.
     Only true equivalents: a loose synonym is how "home assistant" ends up finding Alexa skills. */
  var SYNONYMS = [
    'js javascript ecmascript',
    'ts typescript',
    'py python',
    'go golang',
    'rs rust',
    'node nodejs',
    'k8s kubernetes',
    'cli commandline',
    'img image picture photo',
    'screenshot screencapture',
    'db database',
    'auth authentication authorisation authorization',
    'parse parser parsing',
    'decode decoder', 'encode encoder',
    'serialize serialise serialization serialisation stringify marshal',
    'fast quick speedy performant blazing',
    'math maths mathematics mathematical',
    'numeric numerical',
    'precision multiprecision bignum bigint bigfloat',
    'scheduler cron scheduling',
    'dedupe dedup deduplicate deduplication',
    'similar similarity lookalike',
    'split segment segmentation tokenize tokenise tokenizer tokeniser tokenization tokenisation',
    'chinese mandarin',
    'automate automation automatic automated',
    'pr pullrequest',
    'repo repository',
    'config configuration',
    'folder directory dir',
    'validate validation validator',
    'format formatter formatting prettify beautify',
    'rss atom',
    'reader aggregator',
    'extension addon plugin',
    'speech voice',
    'astronomy astronomical astrophysics',
    'weather forecast meteorology',
    'pathfinding routing',
    'genome genomic genomics bioinformatics',
    'quantum qubit',
    'diagram flowchart',
    'protobuf protocolbuffers',
    'codemod refactor refactoring',
    'simulation simulator simulate',
    'subnet cidr netmask',
    'upscale upscaling superresolution',
    'denoise denoising',
    'nlp naturallanguage',
    'diff compare comparison',
    'upload uploader', 'download downloader',
    'emulator emulation emulate',
    'colour color', 'colourise colorize', 'visualise visualize visualisation visualization',
    'optimise optimize optimisation optimization', 'analyse analyze analyser analyzer',
    'licence license', 'catalogue catalog', 'behaviour behavior', 'normalise normalize normalisation normalization'
  ];

  /* Query words that name a language: they lean towards that language rather than demand a word. */
  var LANG_WORDS = {
    python: 'Python', py: 'Python',
    javascript: 'JavaScript', js: 'JavaScript', node: 'JavaScript', nodejs: 'JavaScript',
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
  /* Close cousins get part of the lean (TypeScript is JavaScript with opinions). */
  var LANG_KIN = { JavaScript: 'TypeScript', TypeScript: 'JavaScript' };

  /* Fields, most telling first. Weight: how much one mention counts. B: how much a long
     field is discounted (a word in a three-word name says more than one in a paragraph). */
  var FIELDS = ['name', 'topics', 'description', 'epitaph', 'keywords', 'excerpt'];
  var FW = [5, 3.5, 2.2, 1.4, 1.2, .7];
  var FB = [.3, .3, .7, .6, .5, .75];
  var NF = FIELDS.length;
  var K1 = 1.2;

  /* Match quality relative to the word itself. */
  var Q_EXACT = 1, Q_JOINED = .9, Q_SYN = .8, Q_PREFIX = .6, Q_FRAGMENT = .6, Q_GUESS = .5;

  var MAX_RESULTS = 8;
  var MAX_TERMS = 12;
  var PREFIX_MAX = 48;     // a short prefix while typing expands to at most this many words
  var PHRASE_CHECK = 60;   // only the leaders are checked for the exact phrase
  var MIN_PCT = 40;        // below this, a result is not shown at all

  function toSet(str) {
    var s = Object.create(null);
    str.split(/\s+/).forEach(function (w) { if (w) s[w] = true; });
    return s;
  }

  /* Text -> chunks; a chunk is a run joined by hyphens, dots or underscores ("jieba-rs"),
     with camelCase split ("PolyglotDB" -> polyglot, db). Each chunk gives its parts and,
     when it has several, the parts run together ("jiebars"), so either spelling finds it. */
  function chunks(text) {
    var out = [];
    String(text == null ? '' : text).replace(/['’]/g, '')
      .replace(/[A-Za-z0-9]+(?:[-_.][A-Za-z0-9]+)*/g, function (c) {
        var parts = [];
        c.split(/[-_.]/).forEach(function (p) {
          p.replace(/([a-z0-9])([A-Z])/g, '$1 $2').replace(/([A-Z]+)([A-Z][a-z])/g, '$1 $2')
            .toLowerCase().split(' ').forEach(function (w) { if (w.length > 1 || /\d/.test(w)) parts.push(w); });
        });
        if (parts.length) out.push(parts);
        return c;
      });
    return out;
  }

  /* Flat word list (for phrase checks and highlighting). */
  function words(text) {
    var out = [];
    chunks(text).forEach(function (p) { out.push.apply(out, p); });
    return out;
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

  /* stem -> the stems it may stand for. */
  var synIndex = Object.create(null);
  SYNONYMS.forEach(function (line) {
    var group = line.split(/\s+/).map(stem);
    group.forEach(function (s) {
      var list = synIndex[s] || (synIndex[s] = []);
      group.forEach(function (o) { if (o !== s && list.indexOf(o) < 0) list.push(o); });
    });
  });

  function compact(s) { return String(s || '').toLowerCase().replace(/[^a-z0-9]/g, ''); }

  /* ------------------------------------------------------------------------
     Index: an inverted index over every repo, built once per repo list.
     post[stem] holds one number per repo that has the stem:
     record * 2^24 + six 4-bit counts, one per field. A query only touches the
     repos that share a word with it, so twenty thousand answer about as fast as fifty.
     ------------------------------------------------------------------------ */

  var SHIFT = 16777216;   // 2^24

  function newEngine() {
    return { recs: [], post: Object.create(null), vocab: [], n: 0, lens: [], avg: null };
  }

  function addRepo(E, r) {
    var texts = [
      r.name || r.full_name,
      (r.topics || []).join(' '),
      r.description,
      r.epitaph && r.epitaph.replace(/\.$/, '') !== String(r.description || '').replace(/\.$/, '') ? r.epitaph : '',
      (r.keywords || []).join(' '),
      r.excerpt
    ];
    var counts = Object.create(null);
    for (var f = 0; f < NF; f++) {
      var len = 0;
      chunks(texts[f]).forEach(function (parts) {
        for (var k = 0; k < parts.length; k++) {
          if (STOP[parts[k]]) continue;
          bump(counts, stem(parts[k]), f);
          len++;
        }
        if (parts.length > 1) bump(counts, stem(parts.join('')), f);
      });
      E.lens.push(len);
    }
    var i = E.recs.length;
    for (var s in counts) (E.post[s] || (E.post[s] = [])).push(i * SHIFT + counts[s]);
    E.recs.push({
      repo: r,
      lang: r.language || '',
      name: compact(r.name),
      full: compact(r.full_name)
    });
  }
  /* Add one to field f's 4-bit count (it stops at 15; a word said fifteen times has made its point). */
  function bump(counts, s, f) {
    var v = counts[s] | 0, c = (v >>> (f * 4)) & 15;
    if (c < 15) counts[s] = v + (1 << (f * 4));
  }

  function finish(E) {
    E.n = E.recs.length;
    E.vocab = Object.keys(E.post).sort();
    var lens = new Uint16Array(E.lens.length), avg = new Float64Array(NF);
    for (var j = 0; j < E.lens.length; j++) { lens[j] = Math.min(65535, E.lens[j]); avg[j % NF] += E.lens[j]; }
    for (var f = 0; f < NF; f++) avg[f] = Math.max(1, avg[f] / Math.max(1, E.n));
    E.lens = lens;
    E.avg = avg;
    /* Scratch space reused by every query. */
    E.q = new Float32Array(E.n);      // per term: quality of the best match per record
    E.s = new Float32Array(E.n);      // per term: saturated weight of that match (0..1)
    E.m = new Uint8Array(E.n);        // per term: fields it was found in, one bit each
    E.and = new Uint8Array(E.n);      // per query: fields that hold every word
    E.mark = new Uint8Array(E.n);
    E.bm = new Float64Array(E.n);
    E.cov = new Float64Array(E.n);
    E.hits = new Uint8Array(E.n);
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
        if ((at & 31) === 0 && Date.now() > until && !(deadline && deadline.timeRemaining && deadline.timeRemaining() > 2)) break;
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

  /* -> [{stem, word, syns, lang, prefix, parts, joined}]
     parts: for "near-duplicate", the stems of "near" and "duplicate" (all must be present);
     joined: a neighbour run together with this word, when the pool spells it that way
     ("home assistant" -> "homeassistant"). */
  function parseQuery(q, live) {
    var text = String(q == null ? '' : q);
    var typingLast = live && /[a-z0-9]$/i.test(text);
    var list = chunks(text).slice(0, 32);
    var seen = Object.create(null);
    var terms = [];
    list.forEach(function (parts, ci) {
      var typing = typingLast && ci === list.length - 1;
      if (parts.length > 1) {
        var kept = parts.filter(function (w) { return !STOP[w]; });
        if (!kept.length) return;
        var whole = stem(parts.join(''));
        if (seen[whole]) return;
        seen[whole] = true;
        terms.push({ stem: whole, word: parts.join('-'), syns: [], lang: null, prefix: false,
          parts: kept.length > 1 ? kept.map(stem) : null, single: kept.length === 1 ? stem(kept[0]) : null });
        return;
      }
      var w = parts[0];
      if (STOP[w]) return;
      var s = stem(w);
      if (seen[s]) return;
      seen[s] = true;
      var known = engine.post[s] || synIndex[s];
      terms.push({
        stem: s,
        word: w,
        syns: synIndex[s] || [],
        lang: LANG_WORDS[w] || null,
        prefix: typing ? s.length >= 3 : false,
        guess: !typing && !known && s.length >= 5,
        parts: null
      });
    });
    /* Neighbours the pool writes as one word. */
    for (var i = 0; i + 1 < terms.length; i++) {
      var a = terms[i], b = terms[i + 1];
      if (a.parts || b.parts) continue;
      var j = stem(a.word + b.word);
      if (engine.post[j]) { a.joined = j; b.joined = j; }
    }
    return terms.slice(0, MAX_TERMS);
  }

  /* Does document stem d answer term t? (used for quiet highlighting) */
  function matchStem(t, d) {
    if (d === t.stem || d === t.single) return true;
    if (t.syns.indexOf(d) > -1) return true;
    if (t.parts && t.parts.indexOf(d) > -1) return true;
    return !!(t.prefix && d.length > t.stem.length && d.lastIndexOf(t.stem, 0) === 0);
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

  /* BM25F: field counts, weighted and length-normalised, summed, then saturated to 0..1. */
  function saturate(E, i, packed) {
    var tf = 0, o = i * NF;
    for (var f = 0; f < NF; f++) {
      var c = (packed >>> (f * 4)) & 15;
      if (c) tf += FW[f] * c / (1 - FB[f] + FB[f] * E.lens[o + f] / E.avg[f]);
    }
    return tf / (K1 + tf);
  }

  function fieldBits(packed) {
    var m = 0;
    for (var f = 0; f < NF; f++) if ((packed >>> (f * 4)) & 15) m |= 1 << f;
    return m;
  }

  /* Every record a single word touches -> list of record ids; E.q / E.s hold the best match,
     E.m the fields it turned up in. */
  function wordHits(E, t) {
    var Q = E.q, S = E.s, M = E.m, mark = E.mark, touched = [];
    function apply(list, quality) {
      if (!list) return;
      for (var j = 0; j < list.length; j++) {
        var v = list[j], i = Math.floor(v / SHIFT), packed = v - i * SHIFT, s = saturate(E, i, packed);
        if (!mark[i]) { mark[i] = 1; touched.push(i); Q[i] = 0; S[i] = 0; M[i] = 0; }
        if (quality * s > Q[i] * S[i]) { Q[i] = quality; S[i] = s; }
        M[i] |= fieldBits(packed);
      }
    }
    apply(E.post[t.stem], Q_EXACT);
    if (t.single) apply(E.post[t.single], Q_EXACT);
    if (t.joined) apply(E.post[t.joined], Q_JOINED);
    for (var k = 0; k < t.syns.length; k++) apply(E.post[t.syns[k]], Q_SYN);
    if (t.prefix || t.guess) {
      /* The commonest completions, not the first in the alphabet: "pro" should reach "provider". */
      var ext = [];
      for (var p = lowerBound(E.vocab, t.stem); p < E.vocab.length; p++) {
        var d = E.vocab[p];
        if (d.lastIndexOf(t.stem, 0) !== 0) break;
        if (d.length > t.stem.length) ext.push(d);
      }
      if (ext.length > PREFIX_MAX) {
        ext.sort(function (a, b) { return E.post[b].length - E.post[a].length; });
        ext.length = PREFIX_MAX;
      }
      for (var x = 0; x < ext.length; x++) apply(E.post[ext[x]], t.prefix ? Q_PREFIX : Q_GUESS);
    }
    /* Part of a run-together name ("jsonschema" for "schema"). */
    if (t.stem.length >= 5) {
      var sName = FW[0] / (K1 + FW[0]) * .8;
      for (var r = 0; r < E.n; r++) {
        if (E.recs[r].name.indexOf(t.stem) < 0) continue;
        if (!mark[r]) { mark[r] = 1; touched.push(r); Q[r] = 0; S[r] = 0; M[r] = 0; }
        if (Q_FRAGMENT * sName > Q[r] * S[r]) { Q[r] = Q_FRAGMENT; S[r] = sName; }
        M[r] |= 1;
      }
    }
    return touched;
  }

  /* Hits for a query term -> {recs, q:[], s:[]}. A hyphenated term needs every part
     (or the run-together form): "near" alone does not answer "near-duplicate". */
  function termHits(E, t) {
    var out = { recs: [], q: [], s: [], m: [] }, mark = E.mark, i, k;
    if (!t.parts) {
      var touched = wordHits(E, t);
      for (k = 0; k < touched.length; k++) {
        i = touched[k]; mark[i] = 0;
        out.recs.push(i); out.q.push(E.q[i]); out.s.push(E.s[i]); out.m.push(E.m[i]);
      }
      return out;
    }
    var acc = Object.create(null), need = t.parts.length;
    t.parts.forEach(function (ps) {
      var sub = { stem: ps, syns: synIndex[ps] || [], parts: null };
      var hits = wordHits(E, sub);
      for (var h = 0; h < hits.length; h++) {
        var r = hits[h]; mark[r] = 0;
        var a = acc[r] || (acc[r] = { n: 0, q: 1, s: 0, m: 63 });
        a.n++; a.q = Math.min(a.q, E.q[r]); a.s += E.s[r] / need; a.m &= E.m[r];
      }
    });
    var whole = wordHits(E, { stem: t.stem, syns: [], parts: null });
    for (k = 0; k < whole.length; k++) {
      i = whole[k]; mark[i] = 0;
      var a2 = acc[i] || (acc[i] = { n: 0, q: 0, s: 0, m: 0 });
      if (E.q[i] * E.s[i] >= a2.q * a2.s || a2.n < need) { a2.n = need; a2.q = E.q[i]; a2.s = E.s[i]; a2.m = E.m[i]; }
    }
    for (var key in acc) {
      var x = acc[key];
      if (x.n < need) continue;
      out.recs.push(+key); out.q.push(x.q); out.s.push(x.s); out.m.push(x.m);
    }
    return out;
  }

  /* Do the query's words appear in order, consecutively, in the name, epitaph or description? */
  function seq(text) { return words(text).filter(function (w) { return !STOP[w]; }).map(stem); }
  function hasPhrase(stems, r) {
    if (stems.length < 2) return false;
    return [seq(r.name), seq(r.epitaph), seq(r.description)].some(function (p) {
      outer:
      for (var i = 0; i + stems.length <= p.length; i++) {
        for (var k = 0; k < stems.length; k++) if (p[i + k] !== stems[k]) continue outer;
        return true;
      }
      return false;
    });
  }

  /* How many of n informative words a result must answer: all of one or two, most of more
     ("arbitrary precision math" needs two of three; one rare word out of three is luck). */
  function needed(n) { return n <= 2 ? n : Math.ceil(n * .6); }

  /* rank(query, {lang, live}) -> [{repo, score, cover, pct}] best first, at most 8.
     Score: BM25F per word, weighted by how rare the word is, times how much of the query
     is covered. Resonance: coverage first, then how strongly the fields say it; full
     marks only for a query answered in full, in the fields that matter. */
  function rank(query, opts) {
    opts = opts || {};
    var E = engine;
    var all = parseQuery(query, opts.live);
    if (!all.length || !E.n) return [];

    /* Language words lean; they only count as words to match when nothing else was asked. */
    var leanLang = null;
    var terms = all.filter(function (t) { if (t.lang) { leanLang = leanLang || t.lang; return false; } return true; });
    if (!terms.length) { terms = all; leanLang = null; }

    var hits = terms.map(function (t) { return termHits(E, t); });
    var idf = hits.map(function (h) { var df = h.recs.length; return Math.log(1 + (E.n - df + .5) / (df + .5)); });
    var totalW = 0;
    idf.forEach(function (w) { totalW += w; });
    /* A word nobody has ever written still counts against coverage, at the weight of the rarest. */
    var maxW = Math.log(1 + (E.n + .5) / .5);
    hits.forEach(function (h, ti) { if (!h.recs.length) { totalW += maxW - idf[ti]; idf[ti] = maxW; } });
    var need = needed(terms.length);
    var filter = opts.lang || '';

    var bm = E.bm, cov = E.cov, nhit = E.hits, both = E.and, seen = E.seen, cand = [];
    hits.forEach(function (h, ti) {
      var w = idf[ti];
      for (var k = 0; k < h.recs.length; k++) {
        var i = h.recs[k];
        if (!seen[i]) { seen[i] = 1; cand.push(i); bm[i] = 0; cov[i] = 0; nhit[i] = 0; both[i] = 63; }
        both[i] &= h.m[k];
        bm[i] += w * h.q[k] * h.s[k];
        cov[i] += w * h.q[k];
        if (h.q[k] >= Q_GUESS) nhit[i]++;
      }
    });

    var qName = compact(query);
    var scored = [];
    for (var c = 0; c < cand.length; c++) {
      var i = cand[c];
      seen[i] = 0;
      var rec = E.recs[i];
      if (filter && rec.lang !== filter) continue;
      var exact = qName.length >= 3 && (rec.name === qName || rec.full === qName);
      if (!exact && nhit[i] < need) continue;
      var cover = cov[i] / totalW;
      if (!exact && cover < .5) continue;
      var strength = cov[i] ? bm[i] / cov[i] : 0;          // 0..1, how loudly the fields say it
      var score = bm[i] * cover;
      var pct = 100 * Math.pow(Math.min(1, cover), 1.3) * (.42 + .58 * strength);
      /* Words found together in one field above the README belong together; one in the
         topics and another deep in the README may just be passing each other. */
      if (terms.length > 1 && !(both[i] & 31)) { score *= .85; pct *= .85; }
      if (leanLang) {
        if (rec.lang === leanLang) score *= 1.3;
        else if (LANG_KIN[leanLang] === rec.lang) score *= 1.1;
        else pct *= .92;
      }
      if (exact) { score = score * 3 + 1000; pct = 99; }
      scored.push({ repo: rec.repo, score: score, cover: cover, pct: pct });
    }

    function order(a, b) {
      return (b.score - a.score) || (b.cover - a.cover) ||
        String(a.repo.full_name).localeCompare(String(b.repo.full_name));
    }
    scored.sort(order);
    if (!scored.length) return [];

    /* The phrase bonus can only reorder near neighbours: check the leaders only. */
    if (terms.length > 1) {
      var stems = terms.filter(function (t) { return !t.parts; }).map(function (t) { return t.stem; });
      var head = scored.slice(0, PHRASE_CHECK);
      head.forEach(function (x) { if (hasPhrase(stems, x.repo)) { x.score *= 1.15; x.pct = Math.min(99, x.pct + 3); } });
      head.sort(order);
      scored = head.concat(scored.slice(PHRASE_CHECK));
    }

    var floor = scored[0].score * .2;
    var out = scored.filter(function (x) { return x.score >= floor && x.pct >= MIN_PCT; }).slice(0, MAX_RESULTS);
    out.forEach(function (x) { x.pct = Math.min(x.pct >= 99 ? 99 : 98, Math.round(x.pct)); });
    /* The list is ordered by score; keep the column from ever rising down the page. */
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
