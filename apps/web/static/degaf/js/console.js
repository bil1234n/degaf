/*
 * Degaf console: search as you type.
 *
 * 1. List pages (users, professionals, agencies, bookings, payments): the table filters while you type,
 *    with no Enter and no page reload. Filters (selects) apply at once. The address bar keeps the search,
 *    so Back, refresh and shared links show the same results.
 * 2. Top bar: quick search across bookings, professionals, agencies, users and payments, with keyboard
 *    navigation (↑ ↓ Enter Esc). Press "/" anywhere to jump into search.
 *
 * Pages opt in with <form data-live-search> and mark the parts that change with data-live-region="…".
 */
(function () {
  'use strict';

  var TYPE_DELAY = 220; // ms after the last key press
  var MAX_WORDS = 6;

  function debounce(fn, ms) {
    var timer = null;
    var wrapped = function () {
      var args = arguments, self = this;
      clearTimeout(timer);
      timer = setTimeout(function () { fn.apply(self, args); }, ms);
    };
    wrapped.cancel = function () { clearTimeout(timer); };
    return wrapped;
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function escapeRe(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }

  /** National part of a phone number typed in any format: 0911… / +251911… / 251911… → 911… */
  function phoneDigits(text) {
    var d = String(text || '').replace(/\D/g, '');
    if (d.indexOf('251') === 0 && d.length > 3) return d.slice(3);
    if (d.charAt(0) === '0' && d.length > 1) return d.slice(1);
    return d;
  }

  /** Words to highlight: what was typed, plus the phone-number form of numbers ("0911" → "911"). */
  function terms(q) {
    var out = [];
    String(q || '').trim().split(/\s+/).slice(0, MAX_WORDS).forEach(function (w) {
      if (!w) return;
      if (w.length >= 2 || /\d/.test(w)) out.push(w);
      var digits = phoneDigits(w);
      if (digits.length >= 3 && digits !== w) out.push(digits);
    });
    var whole = phoneDigits(q);
    if (/^[\d\s+\-().]+$/.test(String(q || '').trim()) && whole.length >= 3) out.push(whole);
    return out.sort(function (a, b) { return b.length - a.length; });
  }

  /** Wrap the typed words in <mark> inside table cells and result rows (never inside buttons or badges). */
  function highlight(root, q) {
    var list = terms(q);
    if (!root || !list.length) return;
    var re = new RegExp('(' + list.map(escapeRe).join('|') + ')', 'gi');
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: function (node) {
        var p = node.parentNode;
        if (!node.nodeValue.trim() || !p || !p.closest) return NodeFilter.FILTER_REJECT;
        if (p.closest('button, select, option, script, style, mark, .badge, form, .pagination, .tabs')) return NodeFilter.FILTER_REJECT;
        return p.closest('td, .qs-hl') ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
      }
    });
    var nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach(function (node) {
      var text = node.nodeValue;
      re.lastIndex = 0;
      if (!re.test(text)) return;
      re.lastIndex = 0;
      var frag = document.createDocumentFragment(), last = 0, m;
      while ((m = re.exec(text))) {
        if (!m[0]) { re.lastIndex++; continue; }
        if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)));
        var mark = document.createElement('mark');
        mark.className = 'hl';
        mark.textContent = m[0];
        frag.appendChild(mark);
        last = m.index + m[0].length;
      }
      if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
      node.parentNode.replaceChild(frag, node);
    });
  }

  function paramsOf(form) {
    var params = new URLSearchParams();
    new FormData(form).forEach(function (value, key) {
      value = String(value).trim();
      if (value) params.append(key, value);
    });
    return params;
  }

  function addClearButton(box, input, label, onClear) {
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'search-clear';
    btn.title = label;
    btn.setAttribute('aria-label', label);
    btn.innerHTML = '<ion-icon name="close"></ion-icon>';
    btn.addEventListener('mousedown', function (e) { e.preventDefault(); }); // keep focus in the field
    btn.addEventListener('click', onClear);
    box.appendChild(btn);
    var sync = function () { box.classList.toggle('has-value', !!input.value); };
    input.addEventListener('input', sync);
    sync();
    return sync;
  }

  /* ------------------------------------------------------------------ list pages */
  function liveList(form) {
    var input = form.querySelector('input[name="q"]');
    var box = input ? input.closest('.input-icon') : null;
    var controller = null, seq = 0, composing = false;
    var clearLabel = form.getAttribute('data-clear-label') || 'Clear';
    var syncClear = function () {};

    function updateClearLinks() {
      var any = Array.prototype.some.call(form.elements, function (el) {
        return el.name && el.type !== 'hidden' && String(el.value || '').trim() && !(el.tagName === 'SELECT' && el.selectedIndex === 0);
      });
      form.querySelectorAll('[data-live-clear]').forEach(function (a) { a.hidden = !any; });
    }

    function run() {
      typed.cancel();
      var params = paramsOf(form);
      var query = params.toString();
      var url = location.pathname + (query ? '?' + query : '');
      if (controller) controller.abort();
      controller = window.AbortController ? new AbortController() : null;
      var mine = ++seq;
      document.body.classList.add('live-loading');
      if (box) { box.classList.add('loading'); box.classList.remove('failed'); }
      fetch(url, {
        credentials: 'same-origin',
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
        signal: controller ? controller.signal : undefined
      }).then(function (res) {
        if (res.redirected && res.url.indexOf('/login') !== -1) { location.href = res.url; throw new Error('signed out'); }
        if (!res.ok) throw new Error('HTTP ' + res.status);
        return res.text();
      }).then(function (html) {
        if (mine !== seq) return;
        var doc = new DOMParser().parseFromString(html, 'text/html');
        document.querySelectorAll('[data-live-region]').forEach(function (el) {
          var fresh = doc.querySelector('[data-live-region="' + el.getAttribute('data-live-region') + '"]');
          if (fresh) el.innerHTML = fresh.innerHTML;
        });
        if (input && input.value.trim()) {
          document.querySelectorAll('[data-live-region="results"]').forEach(function (el) { highlight(el, input.value); });
        }
        history.replaceState(history.state, '', url);
        updateClearLinks();
      }).catch(function (err) {
        if (err && err.name === 'AbortError') return;
        if (mine === seq && box) box.classList.add('failed');
      }).then(function () {
        if (mine !== seq) return;
        document.body.classList.remove('live-loading');
        if (box) box.classList.remove('loading');
      });
    }

    var typed = debounce(run, TYPE_DELAY);

    if (input) {
      input.setAttribute('autocomplete', 'off');
      input.setAttribute('spellcheck', 'false');
      if (box) {
        syncClear = addClearButton(box, input, clearLabel, function () {
          input.value = '';
          syncClear();
          run();
          input.focus();
        });
      }
      // Amharic and other input methods: wait until the letter is finished.
      input.addEventListener('compositionstart', function () { composing = true; });
      input.addEventListener('compositionend', function () { composing = false; typed(); });
      input.addEventListener('input', function () { if (!composing) typed(); });
      input.addEventListener('keydown', function (e) {
        if (e.key === 'Escape' && input.value) { e.preventDefault(); input.value = ''; syncClear(); run(); }
      });
      // Highlight matches already on the page (opened from a link with ?q=…).
      if (input.value.trim()) {
        document.querySelectorAll('[data-live-region="results"]').forEach(function (el) { highlight(el, input.value); });
      }
    }
    form.addEventListener('change', function (e) { if (e.target && e.target.tagName === 'SELECT') run(); });
    form.addEventListener('submit', function (e) { e.preventDefault(); run(); });
    form.querySelectorAll('[data-live-clear]').forEach(function (a) {
      a.addEventListener('click', function (e) {
        e.preventDefault();
        Array.prototype.forEach.call(form.elements, function (el) {
          if (!el.name || el.type === 'hidden') return;
          if (el.tagName === 'SELECT') el.selectedIndex = 0; else el.value = '';
        });
        syncClear();
        run();
      });
    });
    updateClearLinks();
  }

  /* ------------------------------------------------------------------ top bar quick search */
  function quickSearch(form) {
    var input = form.querySelector('input[name="q"]');
    var endpoint = form.getAttribute('data-quick-search');
    if (!input || !endpoint) return;
    var text = {
      all: form.getAttribute('data-text-all') || 'See all',
      empty: form.getAttribute('data-text-empty') || 'No matches for',
      hint: form.getAttribute('data-text-hint') || '',
      clear: form.getAttribute('data-clear-label') || 'Clear'
    };
    var box = form;
    var panel = document.createElement('div');
    panel.className = 'qs-panel';
    panel.hidden = true;
    panel.setAttribute('role', 'listbox');
    form.appendChild(panel);
    var links = [], active = -1, controller = null, seq = 0, last = null, composing = false;

    function open() { if (panel.innerHTML) panel.hidden = false; form.classList.add('open'); }
    function close() { panel.hidden = true; form.classList.remove('open'); setActive(-1); }
    function setActive(i) {
      if (active >= 0 && links[active]) links[active].classList.remove('on');
      active = i;
      if (active >= 0 && links[active]) {
        links[active].classList.add('on');
        links[active].scrollIntoView({ block: 'nearest' });
      }
    }

    function render(data) {
      last = data;
      if (!data.q) { panel.innerHTML = ''; links = []; close(); return; }
      if (!data.groups.length) {
        panel.innerHTML = '<div class="qs-empty"><ion-icon name="search-outline"></ion-icon><span>' +
          escapeHtml(text.empty) + ' “' + escapeHtml(data.q) + '”</span></div>';
      } else {
        panel.innerHTML = data.groups.map(function (g) {
          return '<div class="qs-group"><div class="qs-head"><span>' + escapeHtml(g.label) + ' <b>' + g.total + '</b></span>' +
            '<a class="qs-more" href="' + escapeHtml(g.more) + '">' + escapeHtml(text.all) + ' →</a></div>' +
            g.items.map(function (it) {
              return '<a class="qs-item" role="option" href="' + escapeHtml(it.url) + '">' +
                '<span class="qs-ico"><ion-icon name="' + escapeHtml(it.icon || 'search-outline') + '"></ion-icon></span>' +
                '<span class="qs-txt"><strong class="qs-hl">' + escapeHtml(it.title) + '</strong>' +
                '<span class="qs-sub qs-hl">' + escapeHtml(it.subtitle || '') + '</span></span>' +
                (it.badge ? '<span class="badge badge-' + escapeHtml(it.badge.tone) + '">' + escapeHtml(it.badge.text) + '</span>' : '') +
                '</a>';
            }).join('') + '</div>';
        }).join('') + (text.hint ? '<div class="qs-hint">' + escapeHtml(text.hint) + '</div>' : '');
        highlight(panel, data.q);
      }
      links = Array.prototype.slice.call(panel.querySelectorAll('.qs-item'));
      active = -1;
      if (document.activeElement === input) open();
    }

    function lookup() {
      var q = input.value.trim();
      if (!q) { render({ q: '', groups: [] }); return; }
      if (controller) controller.abort();
      controller = window.AbortController ? new AbortController() : null;
      var mine = ++seq;
      box.classList.add('loading');
      fetch(endpoint + '?q=' + encodeURIComponent(q), {
        credentials: 'same-origin',
        headers: { 'X-Requested-With': 'XMLHttpRequest', Accept: 'application/json' },
        signal: controller ? controller.signal : undefined
      }).then(function (res) {
        if (!res.ok) throw new Error('HTTP ' + res.status);
        return res.json();
      }).then(function (data) {
        if (mine === seq) render(data);
      }).catch(function () { /* keep the last results */ }).then(function () {
        if (mine === seq) box.classList.remove('loading');
      });
    }

    var typed = debounce(lookup, TYPE_DELAY);
    input.setAttribute('autocomplete', 'off');
    input.setAttribute('spellcheck', 'false');
    var syncClear = addClearButton(box, input, text.clear, function () {
      input.value = '';
      syncClear();
      render({ q: '', groups: [] });
      input.focus();
    });
    input.addEventListener('compositionstart', function () { composing = true; });
    input.addEventListener('compositionend', function () { composing = false; typed(); });
    input.addEventListener('input', function () { if (!composing) typed(); });
    input.addEventListener('focus', function () { if (input.value.trim() && last && last.q) open(); });
    input.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowDown') { e.preventDefault(); if (panel.hidden) open(); setActive(Math.min(links.length - 1, active + 1)); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(Math.max(-1, active - 1)); }
      else if (e.key === 'Escape') {
        if (!panel.hidden) { e.preventDefault(); close(); }
        else if (input.value) { e.preventDefault(); input.value = ''; syncClear(); render({ q: '', groups: [] }); }
        else input.blur();
      }
    });
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var q = input.value.trim();
      if (!q) return;
      if (active >= 0 && links[active]) { location.href = links[active].href; return; }
      // Enter: the only match opens directly; otherwise the first list that has matches.
      if (last && last.q === q && last.groups.length) {
        if (last.total === 1) { location.href = last.groups[0].items[0].url; return; }
        location.href = last.groups[0].more;
        return;
      }
      location.href = form.getAttribute('action') + '?q=' + encodeURIComponent(q);
    });
    document.addEventListener('click', function (e) { if (!form.contains(e.target)) close(); });
  }

  /* ------------------------------------------------------------------ "/" to search */
  function focusShortcut() {
    document.addEventListener('keydown', function (e) {
      if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return;
      var t = e.target;
      if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
      var field = document.querySelector('form[data-live-search] input[name="q"]') ||
        document.querySelector('form[data-quick-search] input[name="q"]');
      if (!field || field.offsetParent === null) return;
      e.preventDefault();
      field.focus();
      field.select();
    });
  }

  function init() {
    document.querySelectorAll('form[data-live-search]').forEach(liveList);
    document.querySelectorAll('form[data-quick-search]').forEach(quickSearch);
    focusShortcut();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
