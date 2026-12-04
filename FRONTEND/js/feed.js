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
  var DOMAIN_CHIPS = 7;    // shown before the "+N more" toggle
  var current = 'all';
  var shownKey = '';       // what the plot shows now, to skip identical re-renders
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

  /* The day on show: the schedule's entry for today (UTC), else the newest earlier one,
     else the feed's own lead and picks. -> {date, lead, picks} */
  function pickDay(f) {
    var today = N.todayUTC();
    var sched = f.schedule && typeof f.schedule === 'object' ? f.schedule : null;
    if (sched) {
      var best = null;
      Object.keys(sched).forEach(function (d) {
        if (!/^\d{4}-\d{2}-\d{2}$/.test(d) || d > today || !sched[d]) return;
        if (!best || d > best) best = d;
      });
      if (best) return { date: best, lead: sched[best].lead, picks: sched[best].picks || [] };
    }
    return { date: typeof f.date === 'string' ? f.date : '', lead: f.lead, picks: f.picks || [] };
  }
  var day = pickDay(feed);

  /* Today's six: the lead, then the picks; if the feed is missing, the first repos on file. */
  function todayIds() {
    var ids = unique([day.lead].concat(day.picks || [])).filter(valid);
    if (!ids.length) ids = unique([feed.lead].concat(feed.picks || [])).filter(valid);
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
    var ids = idsFor(current);
    shownKey = current + ':' + ids.join(',');
    plot.innerHTML = plotHTML(ids);
    Array.prototype.forEach.call(plot.children, function (li) { li.classList.add('reveal'); });
    watchLead(false);
  }

  /* Swap to a new set. Old stones fade down, the new ones rise in with a stagger.
     The plot's height is held during the swap and then eased to the new height,
     so the content below never jumps. */
  function swap(key) {
    var ids = idsFor(key);
    shownKey = key + ':' + ids.join(',');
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

  var chips = null;

  /* Domains with something to show, biggest first when the data says how big. */
  function chipItems() {
    var list = data.domains.filter(function (d) { return d && d.id && domainIds(d.id).length; });
    if (list.some(function (d) { return typeof d.count === 'number'; })) {
      list = list.slice().sort(function (a, b) { return (+b.count || 0) - (+a.count || 0); });
    }
    return [{ key: 'all', label: 'All' }].concat(list.map(function (d) { return { key: d.id, label: d.name || d.id }; }));
  }

  function renderChips() {
    if (!chipsEl) return;
    var items = chipItems();
    var box = scroller || chipsEl.parentNode;
    /* Zero or one domain: a filter with nothing to choose is just noise. */
    if (items.length < 3) {
      box.hidden = true;
      if (current !== 'all') select('all');
      return;
    }
    box.hidden = false;
    if (current !== 'all' && !items.some(function (it) { return it.key === current; })) select('all');
    if (!chips) {
      chips = N.chipRow(chipsEl, {
        items: items, selected: current, attr: 'data-domain', className: 'feed__chip', max: DOMAIN_CHIPS,
        onSelect: function (key, c) {
          select(key);
          if (c.scrollIntoView && scroller && scroller.scrollWidth > scroller.clientWidth) {
            c.scrollIntoView({ behavior: N.reduced ? 'auto' : 'smooth', block: 'nearest', inline: 'nearest' });
          }
        }
      });
      chipsEl.addEventListener('click', function (e) {
        if (e.target.closest('[data-chip-more]')) window.requestAnimationFrame(updateFades);
      });
    } else {
      chips.update(items);
      chips.select(current);
    }
  }

  function select(key) {
    if (key === current) return;
    current = key;
    if (chips) chips.select(key);
    var d = key === 'all' ? null : N.domain(key);
    if (blurbEl) {
      blurbEl.textContent = d && d.blurb ? d.blurb : '';
      blurbEl.classList.toggle('is-shown', !!(d && d.blurb));
    }
    plot.setAttribute('aria-label', d ? 'Picks from ' + (d.name || key) : "Today's picks");
    swap(key);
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

  /* ---------- The date of the picks ---------- */

  var DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

  /* "2026-12-05" -> "Saturday 5 December 2026", read as a calendar day (no time zone shift). */
  function dayline(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || '');
    if (!m) return '';
    var t = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
    return DAYS[t.getUTCDay()] + ' ' + t.getUTCDate() + ' ' + MONTHS[t.getUTCMonth()] + ' ' + t.getUTCFullYear();
  }

  function paintDate() {
    if (!dateEl) return;
    var iso = day.date && dayline(day.date) ? day.date : '';
    if (iso) {
      dateEl.textContent = dayline(iso);
      dateEl.setAttribute('datetime', iso);
    } else {
      /* No date in the data (the hand-made sample): today, as before. */
      dateEl.textContent = N.fmt.dateline();
      var now = new Date();
      dateEl.setAttribute('datetime', now.getFullYear() + '-' + ('0' + (now.getMonth() + 1)).slice(-2) + '-' + ('0' + now.getDate()).slice(-2));
    }
  }

  /* ---------- Refresh: new data after the first paint (the pool, the API) ---------- */

  function idsKey() { return current + ':' + idsFor(current).join(','); }

  /* Re-render only if what would be shown has changed. Before the reader has reached the
     section, quietly; after, with the usual crossfade. */
  function refresh() {
    renderChips();
    var key = idsKey();
    if (key === shownKey) return;
    shownKey = key;
    var unseen = plot.querySelector('.reveal:not(.is-in)') || !plot.firstElementChild;
    if (unseen) firstRender();
    else swap(current);
  }

  /* The API's feed: repo objects in place of ids. */
  function fromApiFeed(f) {
    if (!f || typeof f !== 'object' || !f.lead) return false;
    var lead = N.addRepos([f.lead])[0];
    var picks = N.addRepos(f.picks || []);
    if (!lead) return false;
    var byDomain = {};
    Object.keys(f.byDomain || {}).forEach(function (k) {
      var list = N.addRepos(f.byDomain[k] || []);
      if (list.length) byDomain[k] = list.map(function (r) { return r.id; });
    });
    day = { date: typeof f.date === 'string' ? f.date : day.date, lead: lead.id, picks: picks.map(function (r) { return r.id; }) };
    if (Object.keys(byDomain).length) feed.byDomain = byDomain;
    return true;
  }

  /* ---------- Boot ---------- */

  paintDate();
  renderChips();
  firstRender();
  updateFades();

  /* The sample note under the plot: the data file can say something truer. */
  var noteEl = section.querySelector('.feed__note');
  if (noteEl && typeof data.note === 'string' && data.note.trim()) noteEl.textContent = data.note.trim();

  /* A pick that only the pool knows about appears once the pool is in. */
  if (todayIds().length < MAX) N.pool.ready(function (list) { if (list) refresh(); });

  if (N.apiOn) {
    N.api('/domains').then(function (res) {
      if (res && Array.isArray(res.domains)) {
        data.domains = res.domains.filter(function (d) { return d && d.id; });
        refresh();
      }
    }).catch(function () {});
    N.api('/feed', { date: N.todayUTC() }).then(function (res) {
      if (fromApiFeed(res)) { paintDate(); refresh(); }
    }).catch(function () {});
  }

  N.feed = { refresh: refresh };
})();
