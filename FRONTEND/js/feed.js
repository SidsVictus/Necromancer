/* ==========================================================================
   The Raising (#feed)
   The daily front page: a lead monument and five more stones, filterable by
   domain. Cards are .headstone buttons from core; clicking one opens the
   report drawer through core's delegated [data-repo-id] handler.
   ========================================================================== */
(function () {
  'use strict';

  var N = window.Necro;
  var section = document.getElementById('feed');
  if (!N || !section) return;

  var plot = section.querySelector('[data-feed-plot]');
  var chipsEl = section.querySelector('[data-feed-chips]');
  var scroller = section.querySelector('[data-feed-scroll]');
  var blurbEl = section.querySelector('[data-feed-blurb]');
  var dateEl = section.querySelector('[data-feed-date]');
  if (!plot) return;

  var esc = N.esc;
  var data = N.data;
  var feed = data.feed || {};
  var MAX = 6;
  var LEAVE_MS = 300;      // matches the .is-leaving transition in feed.css
  var current = 'all';
  var swapTimer = 0;
  var sizeTimer = 0;
  var growTimer = 0;

  /* ---------- Which repos ---------- */

  function valid(id) { return !!N.repo(id); }
  function unique(list) {
    var seen = Object.create(null);
    return list.filter(function (id) {
      if (id == null || seen[id]) return false;
      seen[id] = true;
      return true;
    });
  }

  /* Today's six: the lead, then the picks; if the feed is missing, the first repos on file. */
  function todayIds() {
    var ids = unique([feed.lead].concat(feed.picks || [])).filter(valid);
    if (!ids.length) ids = data.repos.map(function (r) { return r && r.id; }).filter(valid);
    return ids.slice(0, MAX);
  }

  /* A domain's six from feed.byDomain (first is the lead); falls back to repos tagged with it. */
  function domainIds(id) {
    var ids = unique((feed.byDomain && feed.byDomain[id]) || []).filter(valid);
    if (!ids.length) {
      ids = data.repos.filter(function (r) { return r && r.domain === id; })
        .map(function (r) { return r.id; }).filter(valid);
    }
    return ids.slice(0, MAX);
  }

  /* ---------- Markup ---------- */

  /* A sprig cut into a ring: the lead's tympanum ornament. */
  var ROUNDEL = '<svg viewBox="0 0 48 48" focusable="false">' +
    '<circle cx="24" cy="24" r="22.5" fill="none" stroke="currentColor" stroke-width="1"/>' +
    '<circle cx="24" cy="24" r="19" fill="none" stroke="currentColor" stroke-width=".6" opacity=".55"/>' +
    '<path d="M24 35V22.5" fill="none" stroke="currentColor" stroke-width="1.1" stroke-linecap="round"/>' +
    '<path d="M24 26.6C23.8 22 20.6 19.3 15.4 19.5 15.6 24.3 18.9 27 24 26.6Z" fill="currentColor" opacity=".9"/>' +
    '<path d="M24 22.9C24.2 18.3 27.3 15.2 32.7 15.2 32.5 20.2 29.2 23.1 24 22.9Z" fill="currentColor"/></svg>';

  function topicsHTML(r) {
    var t = Array.isArray(r.topics) ? r.topics.filter(Boolean) : [];
    if (!t.length) return '';
    var shown = t.slice(0, 5);
    return '<span class="feed-topics">' +
      shown.map(function (x) { return '<span class="feed-topic">' + esc(x) + '</span>'; }).join('') +
      (t.length > shown.length ? '<span class="feed-topic feed-topic--more">+' + (t.length - shown.length) + '</span>' : '') +
      '</span>';
  }

  function itemHTML(id, i) {
    var r = N.repo(id);
    var n = i + 1;
    var lead = i === 0;
    var stone = N.headstone(r, lead
      ? { size: 'l', vine: false, domain: true, className: 'feed-stone feed-stone--lead' }
      : { className: 'feed-stone' + (i >= 3 ? ' feed-stone--s' : ''), desc: i < 3 });
    if (!stone) return '';
    if (lead) {
      /* The lead carries a carved roundel in its arch, and its topics just above the foot. */
      stone = stone
        .replace('<span class="headstone__seal">', '<span class="feed-roundel" aria-hidden="true">' + ROUNDEL + '</span><span class="headstone__seal">')
        .replace('<span class="headstone__foot">', topicsHTML(r) + '<span class="headstone__foot">');
    }
    var seed = N.hash('feed-lead-' + (r.id || r.full_name));
    return '<li class="feed__item feed__item--' + n + (lead ? ' feed__item--lead' : '') + '" style="--i:' + i + '">' +
      '<span class="feed__no" aria-hidden="true">No. ' + n + '</span>' +
      (lead ? '<span class="feed__lead-vine" aria-hidden="true">' +
        N.vine({ height: 620, width: 78, side: 'left', seed: seed, leaves: 11, tendrils: 2, lean: 10, stroke: 2.2 }) +
        '</span>' : '') +
      stone +
      '</li>';
  }

  function plotHTML(ids) {
    if (!ids.length) {
      return '<li class="feed__empty">Nothing came up here today.</li>';
    }
    return ids.map(itemHTML).join('');
  }

  /* ---------- Lead vine: grows when the lead comes into view ---------- */

  var stopLeadWatch = null;
  function watchLead(immediate) {
    if (stopLeadWatch) { stopLeadWatch(); stopLeadWatch = null; }
    window.clearTimeout(growTimer);
    var vine = plot.querySelector('.feed__lead-vine');
    if (!vine) return;
    if (N.reduced) { vine.classList.add('is-grown'); return; }
    if (immediate) {
      growTimer = window.setTimeout(function () { vine.classList.add('is-grown'); }, 380);
      return;
    }
    stopLeadWatch = N.observe(vine.parentNode, function () {
      vine.classList.add('is-grown');
    }, { once: true, threshold: 0.3 });
  }

  /* ---------- Rendering and the crossfade ---------- */

  function idsFor(key) { return key === 'all' ? todayIds() : domainIds(key); }

  function firstRender() {
    plot.innerHTML = plotHTML(idsFor(current));
    Array.prototype.forEach.call(plot.children, function (li) { li.classList.add('reveal'); });
    watchLead(false);
  }

  /* Swap to a new set. Old stones fade down, the new ones rise in with a stagger.
     The plot's height is held during the swap and then eased to the new height,
     so the content below never jumps. */
  function swap(key) {
    var ids = idsFor(key);
    window.clearTimeout(swapTimer);
    window.clearTimeout(sizeTimer);

    if (N.reduced) {
      plot.style.height = '';
      plot.classList.remove('is-leaving', 'is-sizing');
      plot.innerHTML = plotHTML(ids);
      watchLead(true);
      return;
    }

    var h0 = plot.offsetHeight;
    plot.style.height = h0 + 'px';
    plot.classList.remove('is-sizing');
    plot.classList.add('is-leaving');

    swapTimer = window.setTimeout(function () {
      plot.innerHTML = plotHTML(ids);
      Array.prototype.forEach.call(plot.children, function (li) { li.classList.add('is-entering'); });
      plot.classList.remove('is-leaving');

      /* measure the natural height, then ease from the held height to it */
      plot.style.height = 'auto';
      var h1 = plot.offsetHeight;
      plot.style.height = h0 + 'px';
      void plot.offsetHeight;   // commit the start height before transitioning
      plot.classList.add('is-sizing');
      plot.style.height = h1 + 'px';
      sizeTimer = window.setTimeout(function () {
        plot.classList.remove('is-sizing');
        plot.style.height = '';
      }, 520);

      watchLead(true);
    }, LEAVE_MS);
  }

  /* ---------- Chips ---------- */

  function chipHTML(key, label, pressed) {
    return '<button type="button" class="chip feed__chip" data-domain="' + esc(key) + '" aria-pressed="' + (pressed ? 'true' : 'false') + '">' +
      esc(label) + '</button>';
  }

  function renderChips() {
    if (!chipsEl) return;
    var domains = data.domains.filter(function (d) { return d && d.id; });
    if (!domains.length) { chipsEl.parentNode.hidden = true; return; }
    chipsEl.innerHTML = chipHTML('all', 'All', true) + domains.map(function (d) {
      return chipHTML(d.id, d.name || d.id, false);
    }).join('');
  }

  function select(key) {
    if (key === current) return;
    current = key;
    Array.prototype.forEach.call(chipsEl.querySelectorAll('.feed__chip'), function (c) {
      c.setAttribute('aria-pressed', c.getAttribute('data-domain') === key ? 'true' : 'false');
    });
    var d = key === 'all' ? null : N.domain(key);
    if (blurbEl) {
      blurbEl.textContent = d && d.blurb ? d.blurb : '';
      blurbEl.classList.toggle('is-shown', !!(d && d.blurb));
    }
    plot.setAttribute('aria-label', d ? 'Picks from ' + (d.name || key) : "Today's picks");
    swap(key);
  }

  if (chipsEl) {
    chipsEl.addEventListener('click', function (e) {
      var c = e.target.closest('.feed__chip');
      if (!c) return;
      select(c.getAttribute('data-domain'));
      if (c.scrollIntoView && scroller && scroller.scrollWidth > scroller.clientWidth) {
        c.scrollIntoView({ behavior: N.reduced ? 'auto' : 'smooth', block: 'nearest', inline: 'nearest' });
      }
    });
  }

  /* Edge fades on the chip row when it scrolls sideways (narrow screens). */
  function updateFades() {
    if (!scroller) return;
    var max = scroller.scrollWidth - scroller.clientWidth;
    scroller.classList.toggle('is-fade-start', max > 2 && scroller.scrollLeft > 2);
    scroller.classList.toggle('is-fade-end', max > 2 && scroller.scrollLeft < max - 2);
  }
  if (scroller) {
    scroller.addEventListener('scroll', function () { window.requestAnimationFrame(updateFades); }, { passive: true });
    window.addEventListener('resize', updateFades);
  }

  /* ---------- Boot ---------- */

  if (dateEl) {
    dateEl.textContent = N.fmt.dateline();
    var now = new Date();
    dateEl.setAttribute('datetime', now.getFullYear() + '-' + ('0' + (now.getMonth() + 1)).slice(-2) + '-' + ('0' + now.getDate()).slice(-2));
  }
  renderChips();
  firstRender();
  updateFades();
})();
