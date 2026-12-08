/* Degaf console maps.
   Street map: OpenFreeMap vector tiles drawn with MapLibre GL (free, no API key, no card, commercial use allowed).
   Satellite: Esri World Imagery with place labels. Place search: Photon (komoot), which allows search-as-you-type.
   If OpenFreeMap cannot be reached, the map falls back to Esri street tiles so it never stays blank. */
(function () {
  'use strict';
  var ADDIS = { lat: 9.0108, lng: 38.7613 };
  var ETHIOPIA_BBOX = '32.9,3.3,48.1,15.0';
  var ESRI = 'https://server.arcgisonline.com/ArcGIS/rest/services/';

  function raster(urls, attribution) {
    var style = { version: 8, sources: {}, layers: [] };
    urls.forEach(function (u, i) {
      style.sources['r' + i] = { type: 'raster', tiles: [u], tileSize: 256, maxzoom: 19, attribution: i === 0 ? attribution : '' };
      style.layers.push({ id: 'r' + i, type: 'raster', source: 'r' + i });
    });
    return style;
  }

  var STYLES = {
    street: 'https://tiles.openfreemap.org/styles/liberty',
    satellite: raster([ESRI + 'World_Imagery/MapServer/tile/{z}/{y}/{x}',
      ESRI + 'Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}'], 'Imagery &copy; Esri, Maxar, Earthstar Geographics'),
    fallback: raster([ESRI + 'World_Street_Map/MapServer/tile/{z}/{y}/{x}'], '&copy; Esri &middot; &copy; OpenStreetMap contributors')
  };

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  /** A circle polygon (GeoJSON) around a point. */
  function circle(lat, lng, km, steps) {
    steps = steps || 72;
    var coords = [], R = 6371, d = km / R;
    for (var i = 0; i <= steps; i++) {
      var a = (i / steps) * 2 * Math.PI;
      coords.push([lng + (d * Math.sin(a) * 180 / Math.PI) / Math.cos(lat * Math.PI / 180), lat + d * Math.cos(a) * 180 / Math.PI]);
    }
    return { type: 'Feature', properties: {}, geometry: { type: 'Polygon', coordinates: [coords] } };
  }

  function bounds(points) {
    var b = new maplibregl.LngLatBounds();
    points.forEach(function (p) { b.extend([p[1], p[0]]); });
    return b;
  }

  /** Create a map with zoom buttons, street / satellite switching, shapes that survive style changes and a fallback. */
  function base(el, center, zoom, opts) {
    opts = opts || {};
    var c = center || ADDIS;
    var map = new maplibregl.Map({
      container: el, style: STYLES.street, center: [c.lng, c.lat], zoom: zoom || 12, maxZoom: 19,
      attributionControl: { compact: true }, cooperativeGestures: !!opts.cooperative,
      dragRotate: false, pitchWithRotate: false, touchPitch: false
    });
    map.touchZoomRotate.disableRotation();
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'bottom-right');

    var shapes = {}, ready = false, layer = 'street', fellBack = false;
    function draw(id) {
      if (!ready) return;
      var s = shapes[id], src = map.getSource(id);
      if (!s) {
        ['-fill', '-line', '-casing'].forEach(function (x) { if (map.getLayer(id + x)) map.removeLayer(id + x); });
        if (src) map.removeSource(id);
        return;
      }
      if (src) { src.setData(s.feature); return; }
      map.addSource(id, { type: 'geojson', data: s.feature });
      if (s.line) {
        map.addLayer({ id: id + '-casing', type: 'line', source: id, layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: { 'line-color': '#ffffff', 'line-width': 8, 'line-opacity': 0.9 } });
        map.addLayer({ id: id + '-line', type: 'line', source: id, layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: { 'line-color': s.color, 'line-width': 5 } });
        return;
      }
      map.addLayer({ id: id + '-fill', type: 'fill', source: id, paint: { 'fill-color': s.color, 'fill-opacity': s.opacity } });
      map.addLayer({ id: id + '-line', type: 'line', source: id, paint: { 'line-color': s.color, 'line-width': 1.5, 'line-opacity': 0.6 } });
    }
    function setStyle(style) { ready = false; map.setStyle(style); }
    function fallback() {
      if (fellBack || layer !== 'street' || ready) return;
      fellBack = true;
      setStyle(STYLES.fallback);
    }
    map.on('style.load', function () { ready = true; Object.keys(shapes).forEach(draw); });
    map.on('error', function () { fallback(); });
    setTimeout(fallback, 9000);

    /** Draw, update or remove (feature = null) a filled circle / polygon. */
    map.degafShape = function (id, feature, color, opacity) {
      if (feature) shapes[id] = { feature: feature, color: color || '#0F1D40', opacity: opacity == null ? 0.08 : opacity };
      else delete shapes[id];
      draw(id);
    };
    /** Draw or update a route line from [[lng, lat], ...] (null removes it). */
    map.degafLine = function (id, coords, color) {
      if (coords && coords.length > 1) {
        shapes[id] = { line: true, color: color || '#1C7ED6',
          feature: { type: 'Feature', properties: {}, geometry: { type: 'LineString', coordinates: coords } } };
      } else delete shapes[id];
      draw(id);
    };
    map.degafLayer = function (name) {
      layer = name;
      setStyle(name === 'satellite' ? STYLES.satellite : (fellBack ? STYLES.fallback : STYLES.street));
    };
    return map;
  }

  /** Round photo pin for professionals, rounded-square logo pin for agencies. Returns a DOM element. */
  function pinEl(p) {
    var kind = p.kind || 'worker';
    var el = document.createElement('div');
    el.className = 'dm-pin dm-' + kind + (p.selected ? ' dm-on' : '');
    el.style.setProperty('--c', p.color || '#0F1D40');
    var inner = p.photo ? '<img src="' + esc(p.photo) + '" alt="" draggable="false">' : '<span>' + esc(p.initials || '?') + '</span>';
    var badge = kind === 'agency'
      ? '<i class="dm-badge dm-badge-agency"><ion-icon name="business"></ion-icon></i>'
      : (p.verified ? '<i class="dm-badge"><ion-icon name="checkmark"></ion-icon></i>' : '');
    el.innerHTML = '<div class="dm-face">' + inner + '</div>' + badge + (p.label ? '<div class="dm-label">' + esc(p.label) + '</div>' : '');
    var img = el.querySelector('img');
    if (img) img.addEventListener('error', function () {
      var span = document.createElement('span');
      span.textContent = p.initials || '?';
      img.replaceWith(span);
    });
    return el;
  }

  function marker(p, opts) {
    // The photo circle (not the name label under it) sits exactly on the point.
    return new maplibregl.Marker(Object.assign({ element: pinEl(p), anchor: 'top', offset: [0, -26] }, opts || {}));
  }

  /** Small map: one pin and the service radius. */
  function preview(el, o) {
    if (!el || o.lat == null) return;
    var map = base(el, { lat: o.lat, lng: o.lng }, o.zoom || 14, { cooperative: true });
    marker(o).setLngLat([o.lng, o.lat]).addTo(map);
    if (o.radiusKm) {
      var ring = circle(o.lat, o.lng, o.radiusKm);
      map.degafShape('radius', ring, '#0F1D40', 0.06);
      map.fitBounds(bounds(ring.geometry.coordinates[0].map(function (c) { return [c[1], c[0]]; })), { padding: 18, animate: false, maxZoom: 15 });
    }
    return map;
  }

  /**
   * Location picker for forms. Writes to the latitude / longitude / location_source inputs.
   * o: {lat, lng, source, latInput, lngInput, sourceInput, statusId, presets:{name:[lat,lng]}, agency:[lat,lng]|null, labels, ...pin}
   */
  function picker(el, o) {
    var latIn = document.getElementById(o.latInput), lngIn = document.getElementById(o.lngInput),
        srcIn = document.getElementById(o.sourceInput), status = document.getElementById(o.statusId);
    var T = Object.assign({ gps: 'Current location', map: 'Pinned on map', agency: 'Agency location', area: 'Area default',
      denied: 'Location access is blocked in this browser.', locating: 'Finding your location…', none: 'No places found.' }, o.labels || {});
    var root = el.closest('.loc-picker') || document;
    var has = o.lat != null;
    var start = has ? { lat: o.lat, lng: o.lng } : ADDIS;
    var map = base(el, start, has ? 16 : 12, { cooperative: true });
    var pin = marker(Object.assign({}, o, { label: null }), { draggable: true }).setLngLat([start.lng, start.lat]).addTo(map);
    var icons = { gps: 'navigate', map: 'pin', agency: 'business', area: 'location' };

    function set(lat, lng, source, fly, extra) {
      lat = Math.round(lat * 1e6) / 1e6; lng = Math.round(lng * 1e6) / 1e6;
      latIn.value = lat; lngIn.value = lng; if (srcIn) srcIn.value = source;
      pin.setLngLat([lng, lat]);
      if (source !== 'gps') map.degafShape('accuracy', null);
      if (fly) map.flyTo({ center: [lng, lat], zoom: Math.max(map.getZoom(), 16), duration: 800, essential: true });
      root.querySelectorAll('.lp-chip').forEach(function (c) { c.classList.toggle('on', source === 'area' && c.dataset.area === (extra && extra.area)); });
      if (status) status.innerHTML = '<span class="loc-src loc-' + source + '"><ion-icon name="' + icons[source] + '"></ion-icon>' + esc(T[source] || source) + '</span>' +
        (extra && extra.place ? ' <span class="lp-place">' + esc(extra.place) + '</span>' : '') +
        ' <span class="mono small subtle">' + lat.toFixed(5) + ', ' + lng.toFixed(5) + '</span>' +
        (extra && extra.acc ? ' <span class="small subtle">± ' + Math.round(extra.acc) + ' m</span>' : '');
      el.dispatchEvent(new CustomEvent('degaf:location', { detail: { lat: lat, lng: lng, source: source } }));
    }
    if (has) set(o.lat, o.lng, o.source || 'map', false);

    map.on('click', function (e) { set(e.lngLat.lat, e.lngLat.lng, 'map', false); });
    pin.on('dragend', function () { var p = pin.getLngLat(); set(p.lat, p.lng, 'map', false); });

    // Street / satellite
    root.querySelectorAll('[data-layer]').forEach(function (b) {
      b.addEventListener('click', function () {
        root.querySelectorAll('[data-layer]').forEach(function (x) { x.classList.toggle('on', x === b); });
        map.degafLayer(b.dataset.layer);
      });
    });

    // Sub-city chips
    root.querySelectorAll('.lp-chip').forEach(function (c) {
      c.addEventListener('click', function () {
        var p = o.presets && o.presets[c.dataset.area];
        if (p) set(p[0], p[1], 'area', true, { area: c.dataset.area, place: c.dataset.area });
      });
    });

    // Agency location
    root.querySelectorAll('[data-loc="agency"]').forEach(function (b) {
      b.addEventListener('click', function () { if (o.agency) set(o.agency[0], o.agency[1], 'agency', true); });
    });

    // My current location (browser GPS) with an accuracy circle
    var meBtns = root.querySelectorAll('[data-loc="me"]');
    function busy(on) { meBtns.forEach(function (x) { x.classList.toggle('busy', on); x.disabled = on; }); }
    meBtns.forEach(function (b) {
      b.addEventListener('click', function () {
        if (!navigator.geolocation) { if (status) status.innerHTML = '<span class="err">' + esc(T.denied) + '</span>'; return; }
        busy(true);
        if (status) status.innerHTML = '<span class="subtle">' + esc(T.locating) + '</span>';
        navigator.geolocation.getCurrentPosition(function (pos) {
          busy(false);
          var c = pos.coords;
          map.degafShape('accuracy', circle(c.latitude, c.longitude, Math.min(c.accuracy, 2000) / 1000), '#1C7ED6', 0.12);
          set(c.latitude, c.longitude, 'gps', true, { acc: c.accuracy });
        }, function () {
          busy(false);
          if (status) status.innerHTML = '<span class="err">' + esc(T.denied) + '</span>';
        }, { enableHighAccuracy: true, timeout: 12000, maximumAge: 30000 });
      });
    });

    // Place search (Photon, Ethiopia, biased to the map centre)
    var input = root.querySelector('[data-loc="search"]'), box = root.querySelector('.lp-results'), spin = root.querySelector('.lp-spin');
    var timer = null, seq = 0;
    function hide() { if (box) { box.hidden = true; box.innerHTML = ''; } }
    function search(q) {
      var my = ++seq; spin.hidden = false;
      var c = map.getCenter(), lang = (document.documentElement.lang || 'en').slice(0, 2);
      var url = 'https://photon.komoot.io/api/?limit=6&q=' + encodeURIComponent(q) + '&lat=' + c.lat.toFixed(4) + '&lon=' + c.lng.toFixed(4) +
        '&bbox=' + ETHIOPIA_BBOX + (['en', 'de', 'fr'].indexOf(lang) >= 0 ? '&lang=' + lang : '');
      fetch(url, { referrerPolicy: 'strict-origin-when-cross-origin' }).then(function (r) { return r.json(); }).then(function (data) {
        if (my !== seq) return;
        spin.hidden = true;
        var rows = (data.features || []).map(function (f) {
          var p = f.properties || {};
          var title = p.name || [p.street, p.housenumber].filter(Boolean).join(' ') || p.city || p.state || '';
          var sub = [p.district, p.city || p.county, p.state].filter(function (v, i, a) { return v && v !== title && a.indexOf(v) === i; }).join(', ');
          return { lat: f.geometry.coordinates[1], lng: f.geometry.coordinates[0], title: title, sub: sub };
        });
        box.innerHTML = rows.length ? rows.map(function (r, i) {
          return '<button type="button" data-i="' + i + '"><ion-icon name="location-outline"></ion-icon><span><strong>' + esc(r.title) +
            '</strong><small>' + esc(r.sub) + '</small></span></button>';
        }).join('') : '<div class="lp-empty">' + esc(T.none) + '</div>';
        box.hidden = false;
        box.querySelectorAll('button').forEach(function (b) {
          b.addEventListener('click', function () {
            var r = rows[+b.dataset.i];
            set(r.lat, r.lng, 'map', true, { place: r.title });
            input.value = r.title; hide();
          });
        });
      }).catch(function () { if (my === seq) spin.hidden = true; });
    }
    if (input) {
      input.addEventListener('input', function () {
        clearTimeout(timer);
        var q = input.value.trim();
        // Coordinates typed or pasted still work: "9.01, 38.76"
        var m = q.match(/^(-?\d{1,2}(?:\.\d+)?)\s*[, ]\s*(-?\d{1,3}(?:\.\d+)?)$/);
        if (m) { hide(); timer = setTimeout(function () { set(parseFloat(m[1]), parseFloat(m[2]), 'map', true); }, 400); return; }
        if (q.length < 3) { hide(); return; }
        timer = setTimeout(function () { search(q); }, 350);
      });
      input.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); var first = box.querySelector('button'); if (first) first.click(); }
        if (e.key === 'Escape') hide();
      });
      document.addEventListener('click', function (e) { if (!e.target.closest('.lp-search')) hide(); });
    }
    return map;
  }

  /** Live map of professionals and agencies with filters and rich popups. */
  function live(el, data, controls) {
    var map = base(el, ADDIS, 12);
    var markers = [];
    function popup(p) {
      var img = p.photo ? '<img src="' + esc(p.photo) + '" alt="">' : '<span>' + esc(p.initials) + '</span>';
      return '<div class="dm-pop">' +
        '<div class="dm-pop-head"><div class="dm-pop-face dm-' + p.kind + '" style="--c:' + esc(p.color) + '">' + img + '</div>' +
        '<div><strong>' + esc(p.name) + (p.verified ? ' <ion-icon name="checkmark-circle" style="color:#1C7ED6"></ion-icon>' : '') + '</strong>' +
        '<div class="small subtle">' + esc(p.sub) + '</div></div></div>' +
        '<div class="dm-pop-stats"><span>★ ' + esc(p.rating) + '</span><span>' + esc(p.extra) + '</span><span class="loc-src loc-' + esc(p.source) + '">' + esc(p.sourceLabel) + '</span></div>' +
        '<a class="btn btn-primary btn-sm btn-block" href="' + esc(p.url) + '">' + esc(controls.openLabel || 'Open profile') + '</a></div>';
    }
    function render() {
      markers.forEach(function (m) { m.remove(); });
      markers = [];
      var kind = controls.kind(), cat = controls.category(), verified = controls.verified(), pts = [];
      data.forEach(function (p) {
        if (kind !== 'all' && p.kind !== kind) return;
        if (cat && p.kind === 'worker' && p.category !== cat) return;
        if (cat && p.kind === 'agency' && (p.categories || []).indexOf(cat) < 0) return;
        if (verified && !p.verified) return;
        var m = marker({ photo: p.photo, initials: p.initials, color: p.color, kind: p.kind, verified: p.verified, label: p.short })
          .setLngLat([p.lng, p.lat])
          .setPopup(new maplibregl.Popup({ offset: 30, maxWidth: '290px', closeButton: true }).setHTML(popup(p)))
          .addTo(map);
        markers.push(m); pts.push([p.lat, p.lng]);
      });
      controls.count(pts.length);
      if (pts.length) map.fitBounds(bounds(pts), { padding: 70, maxZoom: 15, duration: 600 });
    }
    controls.onChange(render);
    render();
    return map;
  }

  /** Booking page: the job location and, while the professional travels, their live position and route. */
  function trip(el, o) {
    var map = base(el, o.job, 15, { cooperative: true });
    var home = document.createElement('div');
    home.className = 'dm-home';
    home.innerHTML = '<ion-icon name="home"></ion-icon>';
    new maplibregl.Marker({ element: home }).setLngLat([o.job.lng, o.job.lat]).addTo(map);
    var pro = null, fitted = false, T = o.labels || {};
    function update(d) {
      var w = d.worker || {};
      if (w.latitude != null) {
        var ll = [w.longitude, w.latitude];
        if (!pro) {
          pro = marker({ photo: o.pro.photo, initials: o.pro.initials, color: o.pro.color, kind: 'worker', label: o.pro.name })
            .setLngLat(ll).addTo(map);
        } else pro.setLngLat(ll);
        if (!fitted) {
          map.fitBounds(bounds([[o.job.lat, o.job.lng], [w.latitude, w.longitude]]), { padding: 70, maxZoom: 16, duration: 0 });
          fitted = true;
        }
      }
      if (d.route && d.route.geometry) map.degafLine('route', d.route.geometry, '#1C7ED6');
      else if (d.trail && d.trail.length > 1) map.degafLine('route', d.trail, '#8A97AD');
      if (o.statusEl && d.distance_km != null) {
        o.statusEl.textContent = d.distance_km.toFixed(1) + ' km ' + (T.left || 'left') +
          (d.duration_min ? ' · ' + d.duration_min + ' ' + (T.min || 'min') : '');
      }
    }
    function poll() {
      fetch(o.url, { credentials: 'same-origin' }).then(function (r) { return r.json(); }).then(function (d) {
        update(d);
        if (d.tracking) setTimeout(poll, 8000);
      }).catch(function () { if (o.live) setTimeout(poll, 15000); });
    }
    poll();
    return map;
  }

  window.DegafMap = { base: base, photoIcon: pinEl, preview: preview, picker: picker, live: live, trip: trip, circle: circle };
})();
