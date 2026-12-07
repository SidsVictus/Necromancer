/* ==========================================================================
   The Descent (#descent)
   One tall cross-section of earth drawn on a canvas: night sky and surface
   markers, four strata of soil, bone fragments (each a buried repo) that grow
   denser with depth, and a root system that grows down as the reader does.

   Pinned mode (wide screens, motion allowed): the stage is sticky for 450vh
   and scroll progress drives a camera through the world; the copy for each
   stratum crossfades over it; the pointer is a lantern; the depth gauge
   counts stars down on a log scale.

   Static mode (<= 720px or reduced motion): the copy flows as normal blocks
   and the whole world is painted once behind them, roots fully grown.

   Performance: everything is generated once per size (seeded, so it never
   reshuffles), stored in typed arrays and Path2D objects; a frame only
   blits. Redraws happen on scroll progress or lantern movement, never while
   the section is off-screen. DPR capped at 2.
   ========================================================================== */
(function () {
  'use strict';

  var Necro = window.Necro;
  var root = document.querySelector('[data-descent]');
  if (!Necro || !root) return;

  var win = window;
  var doc = document;
  var clamp = Necro.clamp;

  var stage = root.querySelector('.descent__stage');
  var canvas = root.querySelector('.descent__world');
  var ctx = canvas && canvas.getContext ? canvas.getContext('2d') : null;
  /* Without a canvas the static CSS layout (no .is-live) is already complete. */
  if (!stage || !ctx) return;

  var layer = root.querySelector('.descent__layer');
  var sprigEl = root.querySelector('.descent__sprig');
  var shadeEl = root.querySelector('.descent__shade');
  var veilEl = root.querySelector('.descent__veil');
  var fadeEl = root.querySelector('.descent__fade');
  var cta = root.querySelector('.descent__cta');

  var TAU = Math.PI * 2;
  var mq = win.matchMedia ? win.matchMedia('(min-width: 721px) and (prefers-reduced-motion: no-preference)') : null;
  var hoverless = win.matchMedia ? win.matchMedia('(hover: none)') : null;

  /* ------------------------------------------------------------------------
     Timeline (pinned mode). p = 0..1 across the pinned scroll length.
     ------------------------------------------------------------------------ */

  var KEY_P = [0, .15, .30, .445, .60, .755, .90, 1];
  /* Camera top, in stage heights. Each keyframe sits inside its stratum's text beat. */
  var KEY_CAM = [-.1, .1, .62, 1.62, 2.12, 2.62, 3.85, 3.85];
  /* log10(stars) shown on the depth gauge: 250,000 down to 10. */
  var KEY_LOG = [Math.log(250000) / Math.LN10, 5, 4, 3, 2.5, 2, 1, 1];
  var LOG_TOP = KEY_LOG[0];
  /* World edges in stage heights: horizon, topsoil|clay, clay|bedrock, bedrock|deep, bottom. */
  var WORLD = [.62, 1.62, 2.62, 3.62, 4.88];

  /* [beat, fade-in start, fade-in end, fade-out start, fade-out end] */
  var BEATS = [
    ['intro', -1, -1, .05, .085],
    ['surface', .085, .12, .2, .235],
    ['topsoil', .245, .28, .345, .38],
    ['clay', .39, .425, .48, .515],
    ['quotes', .525, .56, .655, .69],
    ['bedrock', .7, .735, .79, .825],
    ['deep', .835, .87, 9, 9]
  ];
  var QUOTE2_IN = [.575, .61];
  var CTA_IN = [.885, .92];

  /* Monotone cubic Hermite through keyframes. Tangents are a damped harmonic
     mean of the neighbouring slopes, so the camera slows on each beat
     without ever stopping or jolting. */
  function tangents(xs, ys, dwell) {
    var n = xs.length, d = [], m = [], i;
    for (i = 0; i < n - 1; i++) d.push((ys[i + 1] - ys[i]) / (xs[i + 1] - xs[i]));
    for (i = 0; i < n; i++) {
      if (i === 0) m.push(d[0] * .6);
      else if (i === n - 1) m.push(0);
      else {
        var a = d[i - 1], b = d[i];
        m.push(a * b <= 0 ? 0 : dwell * 2 * a * b / (a + b));
      }
    }
    return m;
  }
  function hermite(xs, ys, ms, x) {
    var n = xs.length;
    if (x <= xs[0]) return ys[0];
    if (x >= xs[n - 1]) return ys[n - 1];
    var i = 0;
    while (x > xs[i + 1]) i++;
    var h = xs[i + 1] - xs[i], t = (x - xs[i]) / h, t2 = t * t, t3 = t2 * t;
    return (2 * t3 - 3 * t2 + 1) * ys[i] + (t3 - 2 * t2 + t) * h * ms[i] +
      (-2 * t3 + 3 * t2) * ys[i + 1] + (t3 - t2) * h * ms[i + 1];
  }
  var M_CAM = tangents(KEY_P, KEY_CAM, .55);
  var M_LOG = tangents(KEY_P, KEY_LOG, .55);

  function smooth(a, b, x) {
    if (x <= a) return 0;
    if (x >= b) return 1;
    var t = (x - a) / (b - a);
    return t * t * (3 - 2 * t);
  }

  /* ------------------------------------------------------------------------
     Palette (inks and mosses for soil, bone for remains, leaf for life)
     ------------------------------------------------------------------------ */

  var STRATA = [
    { name: 'topsoil', top: '#152019', bot: '#111914', dens: .32 },
    { name: 'clay',    top: '#191c16', bot: '#121510', dens: .9 },
    { name: 'bedrock', top: '#111613', bot: '#0b0f0d', dens: 2.4 },
    { name: 'deep',    top: '#0a0f0c', bot: '#050806', dens: 11 }
  ];
  /* Top edge of each stratum: amplitude (px at 900px tall) and whether it is angular. */
  var EDGES = [
    { amp: 5, rough: .2, angular: false },
    { amp: 18, rough: .35, angular: false },
    { amp: 24, rough: .9, angular: true },
    { amp: 20, rough: .7, angular: true }
  ];
  var EDGE_N = 48;

  /* Surface markers: [x of width, height of stage, width px]. Bone monuments for the famous. */
  /* type 0 = obelisk (pointed), 1 = headstone (arched, like the site's cards). */
  var MARKERS_WIDE = [[.53, .085, 15, 1], [.585, .21, 10, 0], [.652, .07, 13, 1], [.885, .17, 9, 0], [.94, .095, 14, 1]];
  var MARKERS_NARROW = [[.1, .07, 12, 1], [.25, .16, 8, 0], [.45, .06, 11, 1], [.63, .12, 7.5, 0], [.93, .075, 12, 1]];
  var ROOT_X_WIDE = .8;
  var ROOT_X_NARROW = .8;

  /* Where labelled fragments sit in the final view: [x of width, y of view]. */
  var SLOTS_WIDE = [[.6, .44], [.77, .57], [.67, .28], [.87, .38], [.63, .71], [.9, .79], [.53, .8]];
  var SLOTS_NARROW = [[.14, .24], [.84, .5], [.22, .8]];

  var FONT_NAME = '500 11.5px "JetBrains Mono", ui-monospace, "Cascadia Mono", Consolas, monospace';
  var FONT_META = '400 10.5px "JetBrains Mono", ui-monospace, "Cascadia Mono", Consolas, monospace';

  /* ------------------------------------------------------------------------
     State
     ------------------------------------------------------------------------ */

  var mode = '';               // 'pinned' | 'static'
  var W = 0, H = 0, VH = 0;    // canvas size in CSS px; VH = stage height (pinned) or reference unit (static)
  var dpr = 1, spriteDpr = 0;
  var sc = 1;                  // scale for strokes and sizes, ~1 at 900px tall
  var trackTop = 0, trackLen = 1;
  var progress = -1, cam = 0, growFront = Infinity;
  var visible = false, dirty = true;
  var lastY = 0, depthOn = false;
  var builtKey = '';

  var bounds = [0, 0, 0, 0, 0, 0];   // sky top, horizon, b1, b2, b3, bottom (world px)
  var edges = [];
  var strata = [];
  var skyGrad = null, glowGrad = null, grass = null;
  var stars = null;
  var markers = [];
  var labels = [];
  var branches = [];
  var tiles = [];
  var fragSprites = [];
  var glowLeaf = null, glowBone = null, glowDeep = null;

  /* Fragments, sorted by y, in parallel typed arrays. */
  var F = { n: 0, x: null, y: null, sp: null, sc: null, c: null, s: null, a: null, lab: null };

  /* The lantern, in stage (screen) coordinates. */
  var lan = { x: 0, y: 0, tx: 0, ty: 0, a: 0, ta: .8, r: 240, hx: 0, hy: 0, inside: false };
  var LAN_IDLE = .6;
  var raf = 0;

  /* ------------------------------------------------------------------------
     Helpers
     ------------------------------------------------------------------------ */

  function makeCanvas(w, h) {
    var c = doc.createElement('canvas');
    c.width = Math.max(1, Math.ceil(w));
    c.height = Math.max(1, Math.ceil(h));
    return c;
  }

  function radial(size, stops) {
    var c = makeCanvas(size, size);
    var g = c.getContext('2d');
    var gr = g.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2);
    for (var i = 0; i < stops.length; i++) gr.addColorStop(stops[i][0], stops[i][1]);
    g.fillStyle = gr;
    g.fillRect(0, 0, size, size);
    return c;
  }

  function edgeY(k, x) {
    var e = edges[k];
    var f = (x - e.x0) / e.dx;
    var i = clamp(Math.floor(f), 0, EDGE_N - 1);
    var t = clamp(f - i, 0, 1);
    return e.ys[i] + (e.ys[i + 1] - e.ys[i]) * t;
  }

  function traceEdge(path, e, move) {
    var ys = e.ys, n = EDGE_N, i;
    if (move) path.moveTo(e.x0, ys[0]); else path.lineTo(e.x0, ys[0]);
    if (e.angular) {
      for (i = 1; i <= n; i++) path.lineTo(e.x0 + i * e.dx, ys[i]);
    } else {
      for (i = 1; i < n; i++) {
        path.quadraticCurveTo(e.x0 + i * e.dx, ys[i], e.x0 + (i + .5) * e.dx, (ys[i] + ys[i + 1]) / 2);
      }
      path.lineTo(e.x0 + n * e.dx, ys[n]);
    }
  }

  /* ------------------------------------------------------------------------
     Sprites and textures (depend on DPR only)
     ------------------------------------------------------------------------ */

  function makeSprites() {
    glowLeaf = radial(256, [[0, 'rgba(200,236,204,.13)'], [.2, 'rgba(155,219,166,.075)'], [.5, 'rgba(116,173,128,.03)'], [1, 'rgba(116,173,128,0)']]);
    glowBone = radial(128, [[0, 'rgba(244,234,215,.34)'], [.25, 'rgba(244,234,215,.12)'], [.6, 'rgba(190,210,190,.035)'], [1, 'rgba(190,210,190,0)']]);
    glowDeep = radial(128, [[0, 'rgba(52,86,62,.34)'], [.5, 'rgba(44,70,52,.14)'], [1, 'rgba(44,70,52,0)']]);

    var rand = Necro.rng('descent-bones');
    fragSprites = [];
    /* 0..6 flecks, 7..16 shards, 17..21 broken bones */
    for (var k = 0; k < 22; k++) {
      if (k < 7) fragSprites.push(bake(polyShape(rand, 1 + rand() * 1.1, .7 + rand() * .3, 5), 2.4));
      else if (k < 17) {
        var rx = 2.6 + rand() * 4.4;
        fragSprites.push(bake(polyShape(rand, rx, .26 + rand() * .26, 5 + Math.floor(rand() * 3)), rx * 1.12));
      } else {
        var L = 11 + rand() * 7, t = 1.3 + rand() * .5;
        fragSprites.push(bake(boneShape(L, t, k > 18, [rand() * 1.4, rand() * 1.6, rand() * 1.4]), L / 2 + t * 1.6));
      }
    }
  }

  /* Irregular polygon: rx = long radius, squash = short/long ratio. */
  function polyShape(rand, rx, squash, n) {
    var pts = [];
    for (var i = 0; i < n; i++) {
      var a = (i + (rand() - .5) * .7) / n * TAU;
      var r = .62 + rand() * .45;
      pts.push(Math.cos(a) * rx * r, Math.sin(a) * rx * squash * r);
    }
    return function (g) {
      g.beginPath();
      g.moveTo(pts[0], pts[1]);
      for (var j = 2; j < pts.length; j += 2) g.lineTo(pts[j], pts[j + 1]);
      g.closePath();
      g.fill();
    };
  }

  /* A small bone: a two-lobed joint on the left; on the right either a second
     joint or a jagged break. The shaft pinches a little in the middle. */
  function boneShape(L, t, whole, jag) {
    var h = L / 2, s = t / 2;
    function joint(g, x) {
      g.beginPath();
      g.arc(x, -t * .62, t * .78, 0, TAU);
      g.fill();
      g.beginPath();
      g.arc(x, t * .62, t * .78, 0, TAU);
      g.fill();
    }
    return function (g) {
      g.beginPath();
      g.moveTo(-h, -s);
      g.quadraticCurveTo(0, -s * .55, h - (whole ? 0 : jag[0]), -s);
      if (whole) g.lineTo(h, s);
      else {
        g.lineTo(h + jag[1], -s * .2);
        g.lineTo(h - jag[2], s * .3);
        g.lineTo(h + jag[0] * .4, s);
      }
      g.quadraticCurveTo(0, s * .55, -h, s);
      g.closePath();
      g.fill();
      joint(g, -h);
      if (whole) joint(g, h);
    };
  }

  /* Bake a shape twice: bone (lit from the upper left) and lantern-lit leaf with a glow. */
  function bake(shape, r) {
    var SS = 2;                          // supersample so scaled-up fragments stay crisp
    var size = Math.ceil((r + 1.5) * 2);
    var px = Math.ceil(size * dpr * SS);
    var c = makeCanvas(px, px);
    var g = c.getContext('2d');
    var k = px / size;
    g.setTransform(k, 0, 0, k, px / 2, px / 2);
    var gr = g.createLinearGradient(-r * .5, -r, r * .5, r);
    gr.addColorStop(0, '#FBF5E8');
    gr.addColorStop(.5, '#E9E0CB');
    gr.addColorStop(1, '#9F998A');
    g.fillStyle = gr;
    shape(g);

    var pad = 8;
    var lsize = Math.ceil((r + pad) * 2);
    var lpx = Math.ceil(lsize * dpr * 1.5);
    var l = makeCanvas(lpx, lpx);
    var lg = l.getContext('2d');
    var lk = lpx / lsize;
    lg.setTransform(lk, 0, 0, lk, lpx / 2, lpx / 2);
    lg.shadowColor = 'rgba(155,219,166,.95)';
    lg.shadowBlur = 7 * lk;
    lg.fillStyle = '#BFEBC6';
    shape(lg);
    lg.shadowBlur = 0;
    var lgr = lg.createLinearGradient(-r * .5, -r, r * .5, r);
    lgr.addColorStop(0, '#E4FBE7');
    lgr.addColorStop(1, '#8FD29B');
    lg.fillStyle = lgr;
    shape(lg);

    return { img: c, w: size, lit: l, lw: lsize };
  }

  /* Repeating soil textures, one per stratum, at device resolution. */
  function makeTiles() {
    tiles = [
      tile(300, 'soil-top', function (g, rand, s) {          // fine stipple
        for (var i = 0; i < 2000; i++) {
          var r = .5 + Math.pow(rand(), 3) * 1.2;
          g.fillStyle = rand() < .45 ? 'rgba(236,228,206,' + (.05 + rand() * .09).toFixed(3) + ')' : 'rgba(0,0,0,' + (.3 + rand() * .35).toFixed(3) + ')';
          g.fillRect(rand() * s, rand() * s, r, r);
        }
      }),
      tile(320, 'soil-clay', function (g, rand, s) {         // short horizontal streaks
        for (var i = 0; i < 340; i++) {
          g.fillStyle = rand() < .5 ? 'rgba(244,234,215,' + (.02 + rand() * .04).toFixed(3) + ')' : 'rgba(0,0,0,' + (.14 + rand() * .2).toFixed(3) + ')';
          g.fillRect(rand() * s, rand() * s, 4 + rand() * 26, .5 + rand() * .7);
        }
        for (var j = 0; j < 400; j++) {
          g.fillStyle = 'rgba(0,0,0,' + (.15 + rand() * .2).toFixed(3) + ')';
          g.fillRect(rand() * s, rand() * s, .8, .8);
        }
      }),
      tile(340, 'soil-rock', function (g, rand, s) {         // coarse grit
        for (var i = 0; i < 700; i++) {
          var r = .5 + Math.pow(rand(), 4) * 2.4;
          g.fillStyle = rand() < .35 ? 'rgba(220,226,214,' + (.025 + rand() * .045).toFixed(3) + ')' : 'rgba(0,0,0,' + (.22 + rand() * .3).toFixed(3) + ')';
          g.fillRect(rand() * s, rand() * s, r, r * (.6 + rand() * .5));
        }
      }),
      tile(320, 'soil-deep', function (g, rand, s) {         // dark grain with the odd green spore
        for (var i = 0; i < 900; i++) {
          g.fillStyle = 'rgba(0,0,0,' + (.2 + rand() * .3).toFixed(3) + ')';
          g.fillRect(rand() * s, rand() * s, .7, .7);
        }
        for (var j = 0; j < 90; j++) {
          g.fillStyle = 'rgba(155,219,166,' + (.035 + rand() * .07).toFixed(3) + ')';
          var r = .6 + rand() * .9;
          g.fillRect(rand() * s, rand() * s, r, r);
        }
      })
    ];
  }

  function tile(size, seed, paint) {
    var c = makeCanvas(size * dpr, size * dpr);
    var g = c.getContext('2d');
    g.scale(dpr, dpr);
    paint(g, Necro.rng(seed), size);
    var pat = ctx.createPattern(c, 'repeat');
    if (pat && pat.setTransform && win.DOMMatrix) pat.setTransform(new DOMMatrix([1 / dpr, 0, 0, 1 / dpr, 0, 0]));
    return pat;
  }

  /* ------------------------------------------------------------------------
     World generation (per size and mode). Seeded: same size, same world.
     ------------------------------------------------------------------------ */

  function makeEdges() {
    var rand = Necro.rng('descent-edges');
    edges = [];
    for (var k = 0; k < 4; k++) {
      var spec = EDGES[k];
      var amp = spec.amp * sc;
      var ys = new Float32Array(EDGE_N + 1);
      var p1 = rand() * TAU, p2 = rand() * TAU, p3 = rand() * TAU;
      var f1 = .7 + rand() * 1.1, f2 = 2.2 + rand() * 2, f3 = 6 + rand() * 5;
      for (var i = 0; i <= EDGE_N; i++) {
        var t = i / EDGE_N;
        var v = Math.sin(p1 + t * f1 * TAU) * .58 + Math.sin(p2 + t * f2 * TAU) * .3 +
          Math.sin(p3 + t * f3 * TAU) * .22 * spec.rough + (rand() - .5) * spec.rough * .55;
        ys[i] = bounds[k + 1] + v * amp;
      }
      var e = { ys: ys, x0: -20, dx: (W + 40) / EDGE_N, angular: spec.angular, amp: amp, path: null };
      e.path = new Path2D();
      traceEdge(e.path, e, true);
      edges.push(e);
    }
  }

  function makeStrata() {
    strata = [];
    for (var s = 0; s < 4; s++) {
      var top = edges[s];
      var bottom = s < 3 ? bounds[s + 2] + edges[s + 1].amp + 30 : bounds[5] + 80;
      var path = new Path2D();
      traceEdge(path, top, true);
      path.lineTo(W + 20, bottom);
      path.lineTo(-20, bottom);
      path.closePath();
      var g = ctx.createLinearGradient(0, bounds[s + 1], 0, bounds[s + 2]);
      g.addColorStop(0, STRATA[s].top);
      g.addColorStop(1, STRATA[s].bot);
      strata.push({ path: path, grad: g, seam: top.path, minY: bounds[s + 1] - top.amp - 24, maxY: bottom, extra: null });
    }
    strata[0].extra = makeTopsoil();
    strata[1].extra = makeClay();
    strata[2].extra = makeBedrock();
    strata[3].extra = makeDeep();
  }

  /* Topsoil: a fibrous mat of grass roots under the surface, and small pebbles. */
  function makeTopsoil() {
    var rand = Necro.rng('descent-topsoil');
    var hairs = new Path2D(), pebbles = new Path2D(), shadows = new Path2D();
    var x = 0;
    while (x < W) {
      var y = edgeY(0, x) + 2;
      var len = (4 + Math.pow(rand(), 2.2) * 46) * sc;
      var bend = (rand() - .5) * 8;
      hairs.moveTo(x, y);
      hairs.quadraticCurveTo(x + bend, y + len * .5, x + bend * .4 + (rand() - .5) * 4, y + len);
      x += 2 + rand() * 5;
    }
    var h = bounds[2] - bounds[1];
    var n = Math.round(W * h / 9000);
    for (var i = 0; i < n; i++) {
      var px = rand() * W;
      var py = edgeY(0, px) + 30 * sc + rand() * (h - 40 * sc);
      var rx = (1.5 + Math.pow(rand(), 2) * 5) * sc, ry = rx * (.55 + rand() * .3);
      pebbles.moveTo(px + rx, py);
      pebbles.ellipse(px, py, rx, ry, 0, 0, TAU);
      shadows.moveTo(px + rx, py + ry * .55);
      shadows.ellipse(px, py + ry * .55, rx, ry * .55, 0, 0, Math.PI);
    }
    return function () {
      ctx.strokeStyle = 'rgba(79,138,93,.22)';
      ctx.lineWidth = .7;
      ctx.stroke(hairs);
      ctx.fillStyle = 'rgba(214,206,184,.055)';
      ctx.fill(pebbles);
      ctx.fillStyle = 'rgba(0,0,0,.35)';
      ctx.fill(shadows);
    };
  }

  /* Clay: bands that follow the undulation of the strata around them. */
  function makeClay() {
    var rand = Necro.rng('descent-clay');
    var bands = [];
    var N = 14, seg = 64;
    for (var j = 0; j < N; j++) {
      var u = (j + .25 + rand() * .5) / N;
      var p = new Path2D();
      var ph = rand() * TAU, fr = 1 + rand() * 2.5, am = (1.5 + rand() * 5) * sc;
      for (var i = 0; i <= seg; i++) {
        var x = -20 + i * (W + 40) / seg;
        var yt = edgeY(1, x), yb = edgeY(2, x);
        var y = yt + (yb - yt) * u + Math.sin(ph + i / seg * fr * TAU) * am;
        if (i) p.lineTo(x, y); else p.moveTo(x, y);
      }
      var light = rand() < .5;
      bands.push({
        path: p,
        w: (.8 + rand() * rand() * 9) * sc,
        c: light ? 'rgba(232,226,204,' + (.016 + rand() * .026).toFixed(3) + ')' : 'rgba(0,0,0,' + (.14 + rand() * .2).toFixed(3) + ')'
      });
    }
    return function () {
      for (var b = 0; b < bands.length; b++) {
        ctx.strokeStyle = bands[b].c;
        ctx.lineWidth = bands[b].w;
        ctx.stroke(bands[b].path);
      }
    };
  }

  /* Bedrock: angular stones with lit upper faces, and cracks. */
  function makeBedrock() {
    var rand = Necro.rng('descent-rock');
    var stones = new Path2D(), lit = new Path2D(), cracks = new Path2D();
    var h = bounds[3] - bounds[2];
    var n = Math.round(W * h / 13000);
    for (var i = 0; i < n; i++) {
      var cx = rand() * W;
      var u = .07 + rand() * .86;
      var cy = edgeY(2, cx) + (edgeY(3, cx) - edgeY(2, cx)) * u;
      var r = (6 + Math.pow(rand(), 2.2) * 36) * sc;
      var k = 5 + Math.floor(rand() * 3);
      var squash = .45 + rand() * .3, rot = (rand() - .5) * .6;
      var cs = Math.cos(rot), sn = Math.sin(rot);
      var px = [], py = [];
      for (var v = 0; v < k; v++) {
        var a = (v + (rand() - .5) * .6) / k * TAU;
        var rr = r * (.7 + rand() * .35);
        var lx = Math.cos(a) * rr, ly = Math.sin(a) * rr * squash;
        px.push(cx + lx * cs - ly * sn);
        py.push(cy + lx * sn + ly * cs);
      }
      stones.moveTo(px[0], py[0]);
      for (v = 1; v < k; v++) stones.lineTo(px[v], py[v]);
      stones.closePath();
      for (v = 0; v < k; v++) {
        var w2 = (v + 1) % k;
        if ((py[v] + py[w2]) / 2 < cy - r * .1) { lit.moveTo(px[v], py[v]); lit.lineTo(px[w2], py[w2]); }
      }
    }
    var nc = Math.round(W * h / 52000);
    for (var c = 0; c < nc; c++) {
      var x = rand() * W;
      var y = edgeY(2, x) + (edgeY(3, x) - edgeY(2, x)) * (.1 + rand() * .8);
      var ang = (rand() - .5) * .7 + (rand() < .5 ? 0 : Math.PI);
      cracks.moveTo(x, y);
      var segs = 4 + Math.floor(rand() * 9);
      for (var s = 0; s < segs; s++) {
        ang += (rand() - .5) * 1.1;
        var len = (7 + rand() * 22) * sc;
        x += Math.cos(ang) * len;
        y += Math.sin(ang) * len * .55;
        cracks.lineTo(x, y);
        if (rand() < .18) {
          var ba = ang + (rand() < .5 ? 1 : -1) * (.7 + rand() * .6);
          cracks.lineTo(x + Math.cos(ba) * len * .7, y + Math.sin(ba) * len * .5);
          cracks.moveTo(x, y);
        }
      }
    }
    return function () {
      ctx.fillStyle = 'rgba(214,222,206,.035)';
      ctx.fill(stones);
      ctx.strokeStyle = 'rgba(0,0,0,.5)';
      ctx.lineWidth = 1.2;
      ctx.stroke(stones);
      ctx.strokeStyle = 'rgba(244,234,215,.08)';
      ctx.lineWidth = 1;
      ctx.stroke(lit);
      ctx.strokeStyle = 'rgba(0,0,0,.62)';
      ctx.lineWidth = 1.3;
      ctx.stroke(cracks);
      ctx.translate(0, 1.2);
      ctx.strokeStyle = 'rgba(244,234,215,.035)';
      ctx.lineWidth = .8;
      ctx.stroke(cracks);
      ctx.translate(0, -1.2);
    };
  }

  /* The deep: a faint green cast in soft pools, and threads of mycelium. */
  function makeDeep() {
    var rand = Necro.rng('descent-deep');
    var top = bounds[4], h = bounds[5] - bounds[4];
    var pools = [];
    var np = Math.max(5, Math.round(W * h / 160000));
    for (var i = 0; i < np; i++) {
      var s = (180 + rand() * 360) * sc;
      pools.push(rand() * W, top + (.1 + Math.sqrt(rand()) * .9) * h, s, .45 + rand() * .5);
    }
    var threads = new Path2D();
    var nt = Math.round(W * h / 26000);
    for (var t = 0; t < nt; t++) {
      var x = rand() * W, y = top + (.08 + Math.sqrt(rand()) * .92) * h;
      var a = rand() * TAU, da = 0;
      threads.moveTo(x, y);
      var steps = 6 + Math.floor(rand() * 14);
      for (var k = 0; k < steps; k++) {
        da += (rand() - .5) * .5;
        da *= .85;
        a += da;
        var nx = x + Math.cos(a) * 9 * sc, ny = y + Math.sin(a) * 6 * sc;
        threads.quadraticCurveTo(x + Math.cos(a + .4) * 5 * sc, y + Math.sin(a + .4) * 4 * sc, nx, ny);
        x = nx; y = ny;
      }
    }
    return function () {
      for (var i = 0; i < pools.length; i += 4) {
        var s = pools[i + 2];
        ctx.globalAlpha = pools[i + 3];
        ctx.drawImage(glowDeep, pools[i] - s, pools[i + 1] - s * .55, s * 2, s * 1.1);
      }
      ctx.globalAlpha = 1;
      ctx.strokeStyle = 'rgba(116,173,128,.075)';
      ctx.lineWidth = .7;
      ctx.stroke(threads);
    };
  }

  function makeSky() {
    var rand = Necro.rng('descent-sky');
    var hz = bounds[1];
    var skyTop = bounds[0];
    skyGrad = ctx.createLinearGradient(0, skyTop, 0, hz);
    skyGrad.addColorStop(0, '#0B100E');
    skyGrad.addColorStop(.7, '#0C120F');
    skyGrad.addColorStop(1, '#101813');
    glowGrad = ctx.createLinearGradient(0, hz - 170 * sc, 0, hz);
    glowGrad.addColorStop(0, 'rgba(116,173,128,0)');
    glowGrad.addColorStop(1, 'rgba(116,173,128,.05)');

    var n = Math.round(W * (hz - skyTop) / 12000);
    stars = new Float32Array(n * 4);
    for (var i = 0; i < n; i++) {
      var y = skyTop + rand() * (hz - skyTop - 40);
      var near = (hz - y) / (hz - skyTop);
      stars[i * 4] = rand() * W;
      stars[i * 4 + 1] = y;
      stars[i * 4 + 2] = .6 + Math.pow(rand(), 3) * 1.1;
      stars[i * 4 + 3] = (.12 + rand() * .5) * Math.min(1, near * 2.2);
    }

    /* Grass along the horizon: short blades, a little taller near the markers. */
    grass = new Path2D();
    var x = 0;
    while (x < W) {
      var gy = edgeY(0, x) + 1;
      var hgt = (1.5 + rand() * rand() * 7) * sc;
      grass.moveTo(x, gy);
      grass.lineTo(x + (rand() - .5) * 3, gy - hgt);
      x += 1.5 + rand() * 4;
    }
  }

  function makeMarkers() {
    markers = [];
    var list = W < 720 ? MARKERS_NARROW : MARKERS_WIDE;
    for (var i = 0; i < list.length; i++) {
      var x = list[i][0] * W;
      var base = edgeY(0, x) + 3;
      var h = list[i][1] * VH;
      var w = list[i][2] * clamp(sc, .8, 1.25);
      var top = base - h;
      var p = new Path2D();
      if (list[i][3] === 0) {
        /* obelisk: a slim taper and a pyramidion */
        var tw = w * .62, cap = w * 1.1;
        p.moveTo(x - w / 2, base);
        p.lineTo(x - tw / 2, top + cap);
        p.lineTo(x, top);
        p.lineTo(x + tw / 2, top + cap);
        p.lineTo(x + w / 2, base);
      } else {
        /* headstone: straight sides, a round arch, a plinth */
        var r = w / 2;
        p.moveTo(x - w / 2 - 2, base);
        p.lineTo(x - w / 2 - 2, base - 3);
        p.lineTo(x - r, base - 3);
        p.lineTo(x - r, top + r);
        p.arc(x, top + r, r, Math.PI, 0);
        p.lineTo(x + r, base - 3);
        p.lineTo(x + w / 2 + 2, base - 3);
        p.lineTo(x + w / 2 + 2, base);
      }
      p.closePath();
      var g = ctx.createLinearGradient(0, top, 0, base);
      g.addColorStop(0, 'rgba(250,244,230,1)');
      g.addColorStop(.5, 'rgba(232,223,204,.94)');
      g.addColorStop(1, 'rgba(170,163,146,.82)');
      markers.push({ x: x, base: base, top: top, w: w, h: h, path: p, grad: g });
    }
  }

  /* The lowest-starred repos in the sample become labelled fragments in the deep.
     Ones the Archivist passed (tended or finished) come first, the fewest stars
     nearest the lantern; unexamined ones only fill slots that are left over. */
  function makeLabels() {
    labels = [];
    var narrow = W < 720;
    var slots = narrow ? SLOTS_NARROW : SLOTS_WIDE;
    var pool = (Necro.data.repos || []).filter(function (r) {
      return r && r.full_name && typeof r.stars === 'number' && isFinite(r.stars);
    }).sort(function (a, b) {
      var ea = Necro.stateOf(a) === 'unexamined' ? 1 : 0;
      var eb = Necro.stateOf(b) === 'unexamined' ? 1 : 0;
      return ea - eb || a.stars - b.stars || (a.full_name < b.full_name ? -1 : 1);
    }).slice(0, slots.length);

    var rTop, rH;
    if (mode === 'pinned') { rTop = KEY_CAM[KEY_CAM.length - 1] * VH; rH = VH; }
    else {
      rH = narrow ? 320 : Math.min(760, bounds[5] - bounds[4]);
      rTop = bounds[5] - rH - (narrow ? 44 : 40);
    }

    ctx.setTransform(1, 0, 0, 1, 0, 0);
    for (var i = 0; i < pool.length; i++) {
      var r = pool[i];
      var x = slots[i][0] * W, y = rTop + slots[i][1] * rH;
      var name = r.full_name;
      var meta = Necro.fmt.stars(r.stars) + ' stars' + (r.language ? '  ·  ' + r.language : '');
      ctx.font = FONT_NAME;
      var wn = ctx.measureText(name).width;
      ctx.font = FONT_META;
      var wm = ctx.measureText(meta).width;
      var tw = Math.max(wn, wm);
      var dir = slots[i][0] > .76 ? -1 : 1;
      if (dir > 0 && x + 36 + tw > W - 10) dir = -1;
      if (dir < 0 && x - 36 - tw < 10) dir = 1;
      /* the same box drawLabels() makes clickable, in world coordinates */
      var px = dir > 0 ? x + dir * 36 - 5 : x + dir * 36 - tw - 5;
      var box = [Math.min(x - 10, px), y - 32, Math.max(x + 10, px + tw + 10), y + 12];
      var said = name + ', ' + Necro.fmt.num(r.stars) + (r.stars === 1 ? ' star' : ' stars') + (r.language ? ', ' + r.language : '');
      labels.push({ id: r.id || r.full_name, name: name, meta: meta, said: said, x: x, y: y, dir: dir, tw: tw, box: box, v: 0, hit: [0, 0, 0, 0] });
    }
    syncFinds();

    /* Lantern home: pinned, a resting spot right of centre; static, over the labelled cluster. */
    if (mode === 'pinned') { lan.hx = W * .7; lan.hy = VH * .52; }
    else { lan.hx = narrow ? W * .5 : W * .7; lan.hy = rTop + rH * .5; }
    lan.r = mode === 'pinned' ? clamp(Math.min(W, VH) * .3, 170, 320) : (narrow ? 230 : 300);
  }

  /* ------------------------------------------------------------------------
     Keyboard and screen readers: every labelled fragment is also a real button,
     laid exactly over its drawn label (world coordinates, moved with the camera).
     Focus one in the pinned scene and the camera goes to the deep and the
     lantern settles on it; Enter opens its report like a click does.
     ------------------------------------------------------------------------ */

  var finds = doc.createElement('ul');
  finds.className = 'descent__finds';
  finds.setAttribute('aria-label', 'Found in the deep');
  stage.appendChild(finds);
  var focusedFind = -1;

  function syncFinds() {
    var btns = finds.children;
    while (btns.length > labels.length) finds.removeChild(finds.lastChild);
    while (btns.length < labels.length) {
      var li = doc.createElement('li');
      li.innerHTML = '<button type="button" class="descent__find" aria-haspopup="dialog"></button>';
      finds.appendChild(li);
    }
    finds.hidden = !labels.length;
    labels.forEach(function (L, i) {
      var b = btns[i].firstChild;
      b.setAttribute('data-repo-id', L.id);
      b.setAttribute('data-find', i);
      b.textContent = L.said;
      b.style.left = L.box[0].toFixed(1) + 'px';
      b.style.top = L.box[1].toFixed(1) + 'px';
      b.style.width = (L.box[2] - L.box[0]).toFixed(1) + 'px';
      b.style.height = (L.box[3] - L.box[1]).toFixed(1) + 'px';
    });
  }

  function moveFinds() {
    var y = mode === 'pinned' ? -cam : 0;
    finds.style.transform = y ? 'translate3d(0,' + y.toFixed(1) + 'px,0)' : '';
  }

  /* Light the lantern over label i, from the final view where the labels live. */
  function lightFind(i) {
    var L = labels[i];
    if (!L || mode !== 'pinned') return;
    var camEnd = KEY_CAM[KEY_CAM.length - 1] * VH;
    lan.inside = true;
    lan.tx = L.x;
    lan.ty = L.y - camEnd;
    lan.ta = 1;
    kick();
  }

  finds.addEventListener('focusin', function (e) {
    var b = e.target.closest('[data-find]');
    if (!b) return;
    focusedFind = +b.getAttribute('data-find');
    if (mode === 'pinned' && progress < .9) {
      try { win.scrollTo({ top: trackTop + trackLen * .97, behavior: 'instant' }); }
      catch (err) { win.scrollTo(0, trackTop + trackLen * .97); }
    }
    lightFind(focusedFind);
  });
  finds.addEventListener('focusout', function () {
    focusedFind = -1;
    if (mode !== 'pinned') return;
    lan.inside = false;
    lan.tx = lan.hx;
    lan.ty = lan.hy;
    lan.ta = LAN_IDLE;
    kick();
  });
  /* The stage clips; it must never be scrolled by a focused child, or the scene slides. */
  stage.addEventListener('scroll', function () {
    if (stage.scrollTop || stage.scrollLeft) { stage.scrollTop = 0; stage.scrollLeft = 0; }
  });

  function makeFragments() {
    var rand = Necro.rng('descent-fragments');
    var tmp = [];
    for (var s = 0; s < 4; s++) {
      var top = bounds[s + 1], bot = bounds[s + 2], h = bot - top;
      var n = Math.round(W * h / 10000 * STRATA[s].dens);
      var bones = .02 + s * .02;
      for (var i = 0; i < n; i++) {
        /* Within a stratum, density also rises toward its floor. */
        var u = rand() < .45 ? rand() : Math.sqrt(rand());
        var x = rand() * (W + 20) - 10;
        var y = top + (s === 0 ? 18 : 10) + u * (h - 10);
        var roll = rand();
        var flecks = s === 3 ? .55 : .42;
        var sp = roll < bones ? 17 + Math.floor(rand() * 5) : roll < flecks ? Math.floor(rand() * 7) : 7 + Math.floor(rand() * 10);
        var scale = (rand() < .05 ? 1.35 + rand() * .4 : .72 + rand() * .55) * (s === 3 ? .86 : 1);
        var alpha = rand() < .07 ? .92 : .26 + rand() * .42 + s * .04;
        tmp.push([y, x, sp, scale, rand() * TAU, alpha, -1]);
      }
    }
    /* The labelled ones: a little larger, a little brighter. */
    for (var l = 0; l < labels.length; l++) {
      tmp.push([labels[l].y, labels[l].x, 19 + (l % 3), 1.3, rand() * TAU, .95, l]);
    }
    tmp.sort(function (a, b) { return a[0] - b[0]; });

    var N = tmp.length;
    F.n = N;
    F.x = new Float32Array(N); F.y = new Float32Array(N);
    F.sp = new Uint8Array(N); F.sc = new Float32Array(N);
    F.c = new Float32Array(N); F.s = new Float32Array(N);
    F.a = new Float32Array(N); F.lab = new Int8Array(N);
    for (var j = 0; j < N; j++) {
      var f = tmp[j];
      F.y[j] = f[0]; F.x[j] = f[1]; F.sp[j] = f[2]; F.sc[j] = f[3];
      F.c[j] = Math.cos(f[4]); F.s[j] = Math.sin(f[4]);
      F.a[j] = Math.min(1, f[5]); F.lab[j] = f[6];
    }
  }

  /* Roots: a taproot from the surface sprig, laterals that branch and curl,
     and in the deep, branches that reach for the labelled fragments. Each
     branch carries an "arrival" value per point so the system can be grown
     as a single front moves down the world. */
  function makeRoots() {
    var rand = Necro.rng('descent-roots');
    branches = [];
    var narrow = W < 720;
    var x0 = (narrow ? ROOT_X_NARROW : ROOT_X_WIDE) * W;
    var y0 = edgeY(0, x0) + 1;
    var depth = bounds[5] - y0;
    var main = walk(rand, {
      x: x0, y: y0, ang: .05, len: depth * 1.08, step: 6, wig: .04,
      toward: { x: x0 - W * .07, y: bounds[5] + VH * .3 }, pull: .03,
      w0: 6.2 * sc, w1: 2 * sc, a0: y0, f: 1, cls: 0, curl: 0
    });
    branches.push(main);

    /* Laterals off the taproot. */
    var at = 26 * sc, side = rand() < .5 ? 1 : -1;
    while (at < main.len - 30) {
      var j = indexAt(main, at);
      var df = clamp((main.y[j] - y0) / depth, 0, 1);
      var len = (40 + rand() * 90 + df * rand() * 230) * sc;
      if (narrow) len *= .75;
      var a0 = main.ang[j] + side * (.7 + rand() * .7);
      var lat = walk(rand, {
        x: main.x[j], y: main.y[j], ang: a0, len: len, step: 5, wig: .09,
        target: side * (.35 + rand() * .3), pull: .035,
        w0: widthAt(main, j) * (.42 + rand() * .15), w1: .45, a0: arrival(main, j), f: .8, cls: 1,
        curl: rand() < .4 ? side : 0
      });
      branches.push(lat);
      /* Sub-branches. */
      var sat = 14 + rand() * 20;
      while (sat < lat.len - 10) {
        if (rand() < .55) {
          var k = indexAt(lat, sat);
          var sside = rand() < .5 ? 1 : -1;
          branches.push(walk(rand, {
            x: lat.x[k], y: lat.y[k], ang: lat.ang[k] + sside * (.5 + rand() * .6),
            len: (12 + rand() * 50 * (1 + df)) * sc, step: 4, wig: .14,
            target: lat.ang[k] * .5, pull: .03,
            w0: widthAt(lat, k) * .65, w1: .3, a0: arrival(lat, k), f: .8, cls: 2,
            curl: rand() < .3 ? sside : 0
          }));
        }
        sat += 18 + rand() * 34;
      }
      side = rand() < .7 ? -side : side;
      at += (34 + rand() * 56) * sc * (1 - df * .35);
    }

    /* Reaching branches, one per labelled fragment. */
    for (var l = 0; l < labels.length; l++) {
      var L = labels[l];
      var jj = 0;
      while (jj < main.n - 1 && main.y[jj] < L.y) jj++;
      var want = L.y - Math.max(110 * sc, Math.abs(L.x - main.x[jj]) * .7) - rand() * 60 * sc;
      jj = 0;
      while (jj < main.n - 1 && main.y[jj] < want) jj++;
      var dist = Math.hypot(L.x - main.x[jj], L.y - main.y[jj]);
      branches.push(walk(rand, {
        x: main.x[jj], y: main.y[jj], ang: Math.atan2(L.x - main.x[jj], L.y - main.y[jj]) + (L.x < main.x[jj] ? -.55 : .55),
        len: dist * 1.6, step: 5, wig: .06,
        toward: { x: L.x, y: L.y }, pull: .11, stopAt: true,
        w0: widthAt(main, jj) * .5, w1: .7, a0: arrival(main, jj), f: .8, cls: 1, curl: 0
      }));
    }
    branches.sort(function (a, b) { return a.cls - b.cls; });
  }

  function indexAt(b, len) {
    var i = 0;
    while (i < b.n - 1 && b.cum[i + 1] < len) i++;
    return i;
  }
  function widthAt(b, i) { return b.w0 + (b.w1 - b.w0) * Math.pow(b.cum[i] / b.len, .8); }
  function arrival(b, i) { return b.a0 + b.cum[i] * b.f; }

  function angDiff(a, b) {
    var d = a - b;
    while (d > Math.PI) d -= TAU;
    while (d < -Math.PI) d += TAU;
    return d;
  }

  /* Random walk with smoothed angular velocity: an organic, tapering root.
     Angle 0 points straight down; positive turns toward +x. */
  function walk(rand, o) {
    var xs = [o.x], ys = [o.y];
    var x = o.x, y = o.y, a = o.ang, drift = 0;
    var steps = Math.max(2, Math.ceil(o.len / o.step));
    var floor = bounds[1] + 4;
    for (var i = 0; i < steps; i++) {
      drift = (drift + (rand() - .5) * o.wig) * .88;
      a += drift;
      if (o.toward) {
        /* Reaching branches steer harder as they close in, so they arrive instead of orbiting. */
        var dT = Math.hypot(o.toward.x - x, o.toward.y - y);
        var k = o.stopAt ? Math.min(1, o.pull + 14 / Math.max(dT, 1)) : o.pull;
        a += angDiff(Math.atan2(o.toward.x - x, o.toward.y - y), a) * k;
      }
      else a += (o.target - a) * o.pull;
      x += Math.sin(a) * o.step;
      y += Math.cos(a) * o.step;
      if (y < floor) y = floor;
      xs.push(x);
      ys.push(y);
      if (o.stopAt && Math.hypot(o.toward.x - x, o.toward.y - y) < o.step * 1.2) {
        xs.push(o.toward.x);
        ys.push(o.toward.y);
        break;
      }
    }
    /* A terminal curl, like the tip of the site's vines. */
    if (o.curl) {
      var n0 = xs.length - 1;
      var hx = xs[n0] - xs[n0 - 1], hy = ys[n0] - ys[n0 - 1], hl = Math.hypot(hx, hy) || 1;
      hx /= hl; hy /= hl;
      var rad = (3 + rand() * 2.5) * sc, dir = o.curl;
      var cx = xs[n0] - hy * dir * rad, cy = ys[n0] + hx * dir * rad;
      var s0 = Math.atan2(ys[n0] - cy, xs[n0] - cx);
      for (var k = 1; k <= 9; k++) {
        var t = k / 9;
        var ang = s0 - dir * t * TAU * .95;
        var rr = rad * (1 - .7 * t);
        xs.push(cx + Math.cos(ang) * rr);
        ys.push(cy + Math.sin(ang) * rr);
      }
    }
    return branch(xs, ys, o);
  }

  function branch(xs, ys, o) {
    var n = xs.length;
    var b = {
      n: n, x: new Float32Array(xs), y: new Float32Array(ys),
      cum: new Float32Array(n), nx: new Float32Array(n), ny: new Float32Array(n), ang: new Float32Array(n),
      len: 0, w0: o.w0, w1: o.w1, a0: o.a0, f: o.f, cls: o.cls, minY: Infinity, maxY: -Infinity
    };
    for (var i = 0; i < n; i++) {
      if (i) b.cum[i] = b.cum[i - 1] + Math.hypot(xs[i] - xs[i - 1], ys[i] - ys[i - 1]);
      var p = Math.max(0, i - 1), q = Math.min(n - 1, i + 1);
      var tx = xs[q] - xs[p], ty = ys[q] - ys[p], tl = Math.hypot(tx, ty) || 1;
      b.nx[i] = -ty / tl;
      b.ny[i] = tx / tl;
      b.ang[i] = Math.atan2(tx, ty);
      if (ys[i] < b.minY) b.minY = ys[i];
      if (ys[i] > b.maxY) b.maxY = ys[i];
    }
    b.len = b.cum[n - 1] || 1;
    b.minY -= 8;
    b.maxY += 8;
    return b;
  }

  /* The surface sprig: a real Necro.vine, standing where the taproot begins. */
  function placeSprig() {
    if (!sprigEl) return;
    var narrow = W < 720;
    var x0 = (narrow ? ROOT_X_NARROW : ROOT_X_WIDE) * W;
    var base = edgeY(0, x0) + 2;
    var h = Math.round((mode === 'pinned' ? .14 * VH : 104) * (narrow ? .9 : 1));
    if (!sprigEl.firstChild) {
      sprigEl.innerHTML = Necro.vine({ height: 150, width: 46, side: 'right', leaves: 5, seed: 'descent-sprig', lean: 7, tendrils: 1, stroke: 2 });
    }
    var svg = sprigEl.firstChild;
    var vb = (svg.getAttribute('viewBox') || '0 0 1 1').split(/\s+/).map(Number);
    var w = h * vb[2] / vb[3];
    /* The stem's base is vine-space (0, 150); find it inside the tight viewBox. */
    var fx = (0 - vb[0]) / vb[2], fy = (150 - vb[1]) / vb[3];
    sprigEl.style.width = w.toFixed(1) + 'px';
    sprigEl.style.height = h + 'px';
    sprigEl.style.left = (x0 - fx * w).toFixed(1) + 'px';
    sprigEl.style.top = (base - fy * h).toFixed(1) + 'px';
  }

  /* ------------------------------------------------------------------------
     Measure and build
     ------------------------------------------------------------------------ */

  function measure() {
    var y = win.pageYOffset || 0;
    trackTop = root.getBoundingClientRect().top + y;
    W = Math.max(1, stage.clientWidth);
    var devDpr = win.devicePixelRatio || 1;
    if (mode === 'pinned') {
      VH = H = Math.max(1, stage.clientHeight);
      trackLen = Math.max(1, root.offsetHeight - VH);
      sc = clamp(VH / 900, .78, 1.3);
      dpr = Math.min(devDpr, 2);
      bounds[0] = KEY_CAM[0] * VH - 40;
      for (var i = 0; i < 5; i++) bounds[i + 1] = WORLD[i] * VH;
    } else {
      H = Math.max(1, stage.offsetHeight);
      VH = W < 720 ? 640 : 780;        // fixed reference: mobile toolbars must not reshuffle the world
      sc = W < 720 ? .85 : 1;
      /* One tall canvas: keep it under ~8M device pixels and 16k tall. */
      dpr = Math.min(devDpr, 2, Math.sqrt(8e6 / (W * H)), 16000 / H);
      var top = stage.getBoundingClientRect().top;
      var bottomOf = function (sel) { var el = root.querySelector(sel); return el ? el.getBoundingClientRect().bottom - top : 0; };
      var q = root.querySelector('[data-beat="quotes"]');
      var qr = q ? q.getBoundingClientRect() : { top: top, bottom: top };
      bounds[0] = 0;
      bounds[1] = bottomOf('[data-beat="surface"]') - 6;
      bounds[2] = bottomOf('[data-beat="topsoil"]');
      bounds[3] = (qr.top + qr.bottom) / 2 - top;
      bounds[4] = bottomOf('[data-beat="bedrock"]');
      bounds[5] = H;
    }
  }

  function build() {
    if (spriteDpr !== dpr) { makeSprites(); makeTiles(); spriteDpr = dpr; }
    canvas.width = Math.max(1, Math.round(W * dpr));
    canvas.height = Math.max(1, Math.round(H * dpr));
    makeEdges();
    makeStrata();
    makeSky();
    makeMarkers();
    makeLabels();
    makeFragments();
    makeRoots();
    placeSprig();
    lan.x = lan.tx = lan.hx;
    lan.y = lan.ty = lan.hy;
    lan.a = lan.ta = mode === 'pinned' ? LAN_IDLE : 1;
  }

  /* ------------------------------------------------------------------------
     Render
     ------------------------------------------------------------------------ */

  function render() {
    var top = cam, bot = cam + H;
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = 'source-over';
    ctx.setTransform(dpr, 0, 0, dpr, 0, -cam * dpr);

    /* Sky, stars, the glow over the horizon. */
    var hz = bounds[1];
    if (top < hz + edges[0].amp + 4) {
      ctx.fillStyle = skyGrad;
      ctx.fillRect(0, top, W, hz + 40 - top);
      ctx.fillStyle = '#F4EAD7';
      for (var i = 0; i < stars.length; i += 4) {
        var sy = stars[i + 1];
        if (sy < top || sy > bot) continue;
        ctx.globalAlpha = stars[i + 3];
        var ss = stars[i + 2];
        ctx.fillRect(stars[i] - ss / 2, sy - ss / 2, ss, ss);
      }
      ctx.globalAlpha = 1;
      ctx.fillStyle = glowGrad;
      ctx.fillRect(0, hz - 170 * sc, W, 172 * sc);
    }

    /* Strata, top to bottom; each feathers over the one above it. */
    for (var s = 0; s < 4; s++) {
      var S = strata[s];
      if (S.maxY < top || S.minY > bot) continue;
      ctx.fillStyle = S.grad;
      ctx.fill(S.path);
      ctx.fillStyle = tiles[s];
      ctx.fill(S.path);
      if (S.extra) S.extra();
      if (s > 0) {
        ctx.strokeStyle = STRATA[s].top;
        ctx.globalAlpha = .35;
        ctx.lineWidth = 20 * sc;
        ctx.stroke(S.seam);
        ctx.globalAlpha = .55;
        ctx.lineWidth = 8 * sc;
        ctx.stroke(S.seam);
        ctx.globalAlpha = 1;
        ctx.strokeStyle = 'rgba(0,0,0,.28)';
        ctx.lineWidth = 3;
        ctx.translate(0, 3);
        ctx.stroke(S.seam);
        ctx.translate(0, -3);
        ctx.strokeStyle = 'rgba(232,226,204,.045)';
        ctx.lineWidth = 1;
        ctx.stroke(S.seam);
      }
    }

    /* The surface: horizon line, grass, and the bone monuments of the famous. */
    if (top < hz + 40 && bot > hz - VH * .3) {
      ctx.strokeStyle = 'rgba(244,234,215,.2)';
      ctx.lineWidth = 1;
      ctx.stroke(edges[0].path);
      ctx.strokeStyle = 'rgba(79,138,93,.6)';
      ctx.lineWidth = .9;
      ctx.stroke(grass);
      for (var m = 0; m < markers.length; m++) {
        var mk = markers[m];
        ctx.globalAlpha = .9;
        ctx.drawImage(glowBone, mk.x - mk.w * 5 - 20, mk.top - mk.h * .3 - 16, mk.w * 10 + 40, mk.h * 1.5 + 32);
        ctx.globalAlpha = 1;
        ctx.fillStyle = 'rgba(244,234,215,.07)';
        ctx.fillRect(mk.x - mk.w * 2.4, mk.base - 1, mk.w * 4.8, 2);
        ctx.fillStyle = mk.grad;
        ctx.fill(mk.path);
      }
    }

    /* Lantern light on the soil. */
    var la = lan.a;
    var lx = lan.x, ly = lan.y + cam, R = lan.r, R2 = R * R;
    if (la > .01) {
      ctx.globalCompositeOperation = 'lighter';
      ctx.globalAlpha = la;
      ctx.drawImage(glowLeaf, lx - R * 1.4, ly - R * 1.4, R * 2.8, R * 2.8);
      ctx.globalCompositeOperation = 'source-over';
    }

    /* Fragments in view (binary search for the first). */
    var lo = 0, hi = F.n;
    while (lo < hi) { var mid = (lo + hi) >> 1; if (F.y[mid] < top - 30) lo = mid + 1; else hi = mid; }
    for (var f = lo; f < F.n; f++) {
      var fy = F.y[f];
      if (fy > bot + 30) break;
      var fx = F.x[f], spr = fragSprites[F.sp[f]], k = F.sc[f];
      var c = F.c[f] * k * dpr, sn = F.s[f] * k * dpr;
      ctx.setTransform(c, sn, -sn, c, fx * dpr, (fy - cam) * dpr);
      ctx.globalAlpha = F.a[f];
      ctx.drawImage(spr.img, -spr.w / 2, -spr.w / 2, spr.w, spr.w);
      if (la > .01) {
        var dx = fx - lx, dy = fy - ly, d2 = dx * dx + dy * dy;
        if (d2 < R2) {
          var kk = 1 - Math.sqrt(d2) / R;
          kk = kk * Math.sqrt(kk) * la * 1.9;
          ctx.globalAlpha = kk > 1 ? 1 : kk;
          ctx.drawImage(spr.lit, -spr.lw / 2, -spr.lw / 2, spr.lw, spr.lw);
        }
      }
    }
    ctx.globalAlpha = 1;
    ctx.setTransform(dpr, 0, 0, dpr, 0, -cam * dpr);

    /* Roots, grown to the front. */
    var G = growFront;
    for (var b = 0; b < branches.length; b++) {
      var br = branches[b];
      if (br.maxY < top || br.minY > bot || br.a0 >= G) continue;
      ctx.fillStyle = br.cls === 0 ? 'rgba(79,138,93,.92)' : br.cls === 1 ? 'rgba(79,138,93,.8)' : 'rgba(94,154,107,.62)';
      drawBranch(br, G);
    }

    /* Labels on the lit fragments in the deep. */
    if (labels.length) drawLabels(top, bot, lx, ly, R);
    ctx.globalAlpha = 1;
  }

  var TIP = 26;
  function branchW(b, i, L) {
    var base = (b.w0 + (b.w1 - b.w0) * Math.pow(b.cum[i] / b.len, .8)) * .5;
    var t = (L - b.cum[i]) / TIP;
    return t < 1 ? base * Math.sqrt(t > 0 ? t : 0) : base;
  }

  /* Fill the revealed part of a branch as one tapered polygon ending in a point. */
  function drawBranch(b, G) {
    var L = (G - b.a0) / b.f;
    if (L <= 0) return;
    if (L > b.len) L = b.len;
    var xs = b.x, ys = b.y, nx = b.nx, ny = b.ny, cum = b.cum, n = b.n;
    var k = 0;
    while (k < n - 1 && cum[k + 1] <= L) k++;
    var tx = xs[k], ty = ys[k];
    if (k < n - 1) {
      var t = (L - cum[k]) / ((cum[k + 1] - cum[k]) || 1);
      tx += (xs[k + 1] - xs[k]) * t;
      ty += (ys[k + 1] - ys[k]) * t;
    }
    ctx.beginPath();
    var w = branchW(b, 0, L);
    ctx.moveTo(xs[0] + nx[0] * w, ys[0] + ny[0] * w);
    for (var i = 1; i <= k; i++) {
      w = branchW(b, i, L);
      ctx.lineTo(xs[i] + nx[i] * w, ys[i] + ny[i] * w);
    }
    ctx.lineTo(tx, ty);
    for (i = k; i >= 0; i--) {
      w = branchW(b, i, L);
      ctx.lineTo(xs[i] - nx[i] * w, ys[i] - ny[i] * w);
    }
    ctx.closePath();
    ctx.fill();
  }

  function drawLabels(top, bot, lx, ly, R) {
    var pinned = mode === 'pinned';
    for (var i = 0; i < labels.length; i++) {
      var L = labels[i];
      L.v = 0;
      if (L.y < top - 20 || L.y > bot + 20) continue;
      var v;
      if (pinned) {
        var d = Math.hypot(L.x - lx, L.y - ly);
        v = smooth(.12, .42, 1 - d / R) * Math.min(1, lan.a / LAN_IDLE);
      } else v = 1;
      if (v < .02) continue;
      L.v = v;
      var dir = L.dir, x = L.x, y = L.y;
      var ex = x + dir * 30, ey = y - 18;
      var tx = x + dir * 36;
      /* a plate of ink so the name reads over the dense soil */
      ctx.globalAlpha = v * .78;
      ctx.fillStyle = '#060907';
      var px = dir > 0 ? tx - 5 : tx - L.tw - 5;
      ctx.fillRect(px, ey - 13, L.tw + 10, 33);
      ctx.globalAlpha = v;
      ctx.strokeStyle = 'rgba(155,219,166,.85)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(x, y, 7.5 + (1 - v) * 5, 0, TAU);
      ctx.moveTo(x + dir * 6, y - 4.5);
      ctx.lineTo(x + dir * 18, ey);
      ctx.lineTo(ex, ey);
      ctx.stroke();
      ctx.textAlign = dir > 0 ? 'left' : 'right';
      ctx.textBaseline = 'middle';
      ctx.font = FONT_NAME;
      ctx.fillStyle = '#F4EAD7';
      ctx.fillText(L.name, tx, ey - 1);
      ctx.font = FONT_META;
      ctx.fillStyle = '#9BDBA6';
      ctx.fillText(L.meta, tx, ey + 13);
      /* hit box in stage coordinates, for click-to-open */
      L.hit[0] = Math.min(x - 10, px);
      L.hit[1] = ey - 14 - cam;
      L.hit[2] = Math.max(x + 10, px + L.tw + 10);
      L.hit[3] = y + 12 - cam;
    }
  }

  /* ------------------------------------------------------------------------
     Progress (pinned): camera, copy, gauge
     ------------------------------------------------------------------------ */

  var recs = BEATS.map(function (b) {
    return { el: root.querySelector('[data-beat="' + b[0] + '"]'), w: b, o: -1, y: NaN };
  }).filter(function (r) { return r.el; });
  var quote2Rec = { el: root.querySelector('.descent__quote--2'), o: -1, y: NaN };
  var ruleRec = { el: root.querySelector('.descent__quote-rule'), o: -1, y: NaN };
  var ctaRec = { el: cta, o: -1, y: NaN };
  var shadeRec = { el: shadeEl, o: -1, y: 0 };
  var veilRec = { el: veilEl, o: -1, y: 0 };
  var fadeRec = { el: fadeEl, o: -1, y: 0 };
  var layerY = NaN;
  var quotesO = 0;

  function paint(rec, o, y, toggle) {
    if (!rec.el) return;
    if (Math.abs(o - rec.o) < .002 && Math.abs(y - rec.y) < .05) return;
    rec.o = o;
    rec.y = y;
    rec.el.style.opacity = o < .002 ? '0' : o > .998 ? '1' : o.toFixed(3);
    if (y || y === 0) rec.el.style.transform = Math.abs(y) < .05 ? 'none' : 'translate3d(0,' + y.toFixed(1) + 'px,0)';
    if (toggle) rec.el.classList.toggle('is-on', o > .5);
  }

  function applyProgress() {
    var p = progress;
    cam = hermite(KEY_P, KEY_CAM, M_CAM, p) * VH;
    growFront = cam + VH * .76 + smooth(.84, 1, p) * VH * 1.8;

    for (var i = 0; i < recs.length; i++) {
      var w = recs[i].w;
      var oin = smooth(w[1], w[2], p), oout = 1 - smooth(w[3], w[4], p);
      var o = Math.min(oin, oout);
      var y = p < w[3] ? (1 - oin) * 22 : -(1 - oout) * 22;
      paint(recs[i], o, y, true);
      if (w[0] === 'quotes') quotesO = o;
    }
    var q2 = smooth(QUOTE2_IN[0], QUOTE2_IN[1], p);
    paint(quote2Rec, q2, (1 - q2) * 14);
    paint(ruleRec, q2, 0);
    var ct = smooth(CTA_IN[0], CTA_IN[1], p);
    paint(ctaRec, ct, (1 - ct) * 10);
    paint(shadeRec, 1 - .7 * quotesO, null);
    paint(veilRec, quotesO, null);
    paint(fadeRec, smooth(.93, 1, p), null);

    if (layer && !(Math.abs(cam - layerY) <= .05)) {
      layerY = cam;
      layer.style.transform = 'translate3d(0,' + (-cam).toFixed(1) + 'px,0)';
    }
    moveFinds();
  }

  function gauge(p) {
    var lg = hermite(KEY_P, KEY_LOG, M_LOG, p);
    var v = Math.pow(10, lg);
    var m = Math.pow(10, Math.max(0, Math.floor(lg) - 1));   // two significant figures
    Necro.depth.set(Necro.fmt.num(Math.round(v / m) * m) + ' stars', (LOG_TOP - lg) / (LOG_TOP - 1));
  }

  function onScroll(s) {
    lastY = s.y;
    if (mode !== 'pinned') return;
    var p = clamp((s.y - trackTop) / trackLen, 0, 1);
    var active = s.y > trackTop - s.vh * .4 && s.y < trackTop + trackLen + s.vh * .3;
    if (active) { gauge(p); depthOn = true; }
    else if (depthOn) { depthOn = false; Necro.depth.reset(); }
    if (p === progress && !dirty) return;
    progress = p;
    applyProgress();
    if (visible) { dirty = false; render(); }
  }

  /* ------------------------------------------------------------------------
     Lantern
     ------------------------------------------------------------------------ */

  function stageTop() {
    if (lastY < trackTop) return trackTop - lastY;
    if (lastY > trackTop + trackLen) return trackTop + trackLen - lastY;
    return 0;
  }

  function kick() { if (!raf && visible && mode === 'pinned') raf = win.requestAnimationFrame(tick); }

  function tick(t) {
    raf = 0;
    if (!visible || mode !== 'pinned') return;
    var drifting = hoverless && hoverless.matches && !lan.inside;
    if (drifting) {
      /* No pointer to follow: the light drifts gently around the middle. */
      lan.tx = W * .62 + Math.sin(t * .00021) * W * .06;
      lan.ty = VH * .55 + Math.sin(t * .00029 + 1.3) * VH * .07;
    }
    lan.x += (lan.tx - lan.x) * .2;
    lan.y += (lan.ty - lan.y) * .2;
    lan.a += (lan.ta - lan.a) * .12;
    render();
    if (drifting || Math.abs(lan.tx - lan.x) > .3 || Math.abs(lan.ty - lan.y) > .3 || Math.abs(lan.ta - lan.a) > .004) kick();
  }

  function labelAt(x, y) {
    for (var i = 0; i < labels.length; i++) {
      var L = labels[i], h = L.hit;
      if (L.v > .5 && x >= h[0] && x <= h[2] && y >= h[1] && y <= h[3]) return L;
    }
    return null;
  }

  var cursorOn = false;
  stage.addEventListener('pointermove', function (e) {
    if (mode !== 'pinned' || e.pointerType === 'touch') return;
    lan.inside = true;
    lan.tx = e.clientX;
    lan.ty = e.clientY - stageTop();
    lan.ta = 1;
    var over = !!labelAt(lan.tx, lan.ty) && !e.target.closest('a, button');
    if (over !== cursorOn) { cursorOn = over; stage.style.cursor = over ? 'pointer' : ''; }
    kick();
  });
  stage.addEventListener('pointerleave', function () {
    if (mode !== 'pinned') return;
    lan.inside = false;
    lan.tx = lan.hx;
    lan.ty = lan.hy;
    lan.ta = LAN_IDLE;
    kick();
  });
  /* A lit label opens that repo's exhumation report. */
  stage.addEventListener('click', function (e) {
    if (mode !== 'pinned' || e.target.closest('a, button')) return;
    var L = labelAt(e.clientX, e.clientY - stageTop());
    if (L) Necro.openReport(L.id);
  });

  /* Keyboard users reaching the button mid-scene are taken to the end, where it is visible. */
  if (cta) {
    cta.addEventListener('focus', function () {
      /* Instant: the page scrolls smoothly, and a slow glide would show the button half-faded. */
      if (mode !== 'pinned' || progress >= .9) return;
      try { win.scrollTo({ top: trackTop + trackLen * .97, behavior: 'instant' }); }
      catch (err) { win.scrollTo(0, trackTop + trackLen * .97); }
    });
  }

  /* ------------------------------------------------------------------------
     Setup, resize, visibility
     ------------------------------------------------------------------------ */

  function clearInline() {
    [].concat(recs, [quote2Rec, ruleRec, ctaRec, shadeRec, veilRec, fadeRec]).forEach(function (r) {
      if (!r.el) return;
      r.el.style.opacity = '';
      r.el.style.transform = '';
      r.el.classList.remove('is-on');
      r.o = -1;
      r.y = NaN;
    });
    if (layer) layer.style.transform = '';
    finds.style.transform = '';
    layerY = NaN;
    stage.style.cursor = '';
    cursorOn = false;
  }

  function refresh(force) {
    var want = mq && mq.matches ? 'pinned' : 'static';
    if (want !== mode) {
      mode = want;
      root.classList.toggle('is-live', mode === 'pinned');
      clearInline();
      if (depthOn) { depthOn = false; Necro.depth.reset(); }
      force = true;
    }
    measure();
    var key = mode + W + 'x' + H + '@' + dpr.toFixed(3) + ':' + bounds.map(Math.round).join(',');
    if (force || key !== builtKey) {
      builtKey = key;
      build();
      dirty = true;
    }
    if (mode === 'pinned') {
      progress = -1;
      onScroll({ y: win.pageYOffset || 0, vh: win.innerHeight, vw: win.innerWidth });
    } else if (dirty) {
      cam = 0;
      growFront = Infinity;
      render();
      dirty = false;
    }
  }

  var queued = false;
  function queueRefresh() {
    if (queued) return;
    queued = true;
    win.requestAnimationFrame(function () { queued = false; refresh(false); });
  }

  refresh(true);
  Necro.onScroll(onScroll);
  win.addEventListener('resize', queueRefresh);
  win.addEventListener('load', queueRefresh);
  if ('ResizeObserver' in win) {
    var ro = new ResizeObserver(queueRefresh);
    ro.observe(doc.body);
    ro.observe(root);
  }
  if (mq) {
    if (mq.addEventListener) mq.addEventListener('change', queueRefresh);
    else if (mq.addListener) mq.addListener(queueRefresh);
  }
  /* Label widths depend on the mono face; rebuild once it has loaded. */
  if (doc.fonts && doc.fonts.ready) doc.fonts.ready.then(function () { builtKey = ''; queueRefresh(); });

  Necro.observe(root, function (e) {
    visible = e.isIntersecting;
    if (visible) {
      if (sprigEl) sprigEl.classList.add('is-grown');
      dirty = true;
      if (mode === 'pinned') onScroll({ y: win.pageYOffset || 0, vh: win.innerHeight, vw: win.innerWidth });
      kick();
    }
  }, { rootMargin: '160px 0px' });
})();
