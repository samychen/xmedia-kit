R"xmedia_rt((function () {
  if (window.__xmedia && window.__xmedia.__builtin) { return; }

  function parseJsonAttr(el, name) {
    if (!el) { return null; }
    var raw = el.getAttribute(name);
    if (!raw) { return null; }
    try { return JSON.parse(raw); } catch (e) { return null; }
  }

  function resolveVariables() {
    var out = {};
    var defs = parseJsonAttr(document.documentElement, 'data-composition-variables') ||
               parseJsonAttr(document.querySelector('[data-composition-variables]'), 'data-composition-variables');
    if (Array.isArray(defs)) {
      for (var i = 0; i < defs.length; i++) {
        var d = defs[i];
        if (d && typeof d.id === 'string' && d.default !== undefined) {
          out[d.id] = d.default;
        }
      }
    }
    var injected = window.__xmediaVariables;
    if (injected && typeof injected === 'object') {
      var keys = Object.keys(injected);
      for (var j = 0; j < keys.length; j++) {
        out[keys[j]] = injected[keys[j]];
      }
    }
    return out;
  }

  var nestedFrames = [];
  var pendingSeeks = [];

  function mountNestedCompositions() {
    var hosts = document.querySelectorAll('[data-composition-src]');
    for (var i = 0; i < hosts.length; i++) {
      var host = hosts[i];
      if (host.__xmediaMounted) { continue; }
      host.__xmediaMounted = true;
      var src = host.getAttribute('data-composition-src');
      if (!src) { continue; }
      var vars = parseJsonAttr(host, 'data-variable-values') || {};
      var iframe = document.createElement('iframe');
      iframe.setAttribute('frameborder', '0');
      iframe.style.cssText = 'width:100%;height:100%;border:0;display:block;background:transparent;';
      iframe.src = src;
      (function (fr, v) {
        fr.addEventListener('load', function () {
          try {
            if (fr.contentWindow) {
              fr.contentWindow.__xmediaVariables = v;
            }
          } catch (e) {}
        });
      })(iframe, vars);
      host.appendChild(iframe);
      nestedFrames.push({ host: host, iframe: iframe });
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mountNestedCompositions, { once: true });
  } else {
    mountNestedCompositions();
  }

  window.__xmedia = {
    __builtin: true,
    getVariables: resolveVariables,
    seek: function (seconds) {
      var t = Math.max(0, Number(seconds) || 0);
      pendingSeeks = [];
      try {
        var tls = window.__timelines || {};
        var keys = Object.keys(tls);
        for (var i = 0; i < keys.length; i++) {
          var tl = tls[keys[i]];
          if (!tl) { continue; }
          if (typeof tl.pause === 'function') { tl.pause(); }
          if (typeof tl.totalTime === 'function') {
            tl.totalTime(t + 1e-3, true);
          } else if (typeof tl.seek === 'function') {
            tl.seek(t);
          }
        }
      } catch (e) {}
      for (var j = 0; j < nestedFrames.length; j++) {
        try {
          var cw = nestedFrames[j].iframe.contentWindow;
          if (cw && cw.__xmedia && typeof cw.__xmedia.seek === 'function') {
            cw.__xmedia.seek(t);
          }
        } catch (e) {}
      }
    },
    waitForSeekCompletion: function () {
      return Promise.all(pendingSeeks);
    }
  };
})();)xmedia_rt"
