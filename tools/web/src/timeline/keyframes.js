/* 关键帧编辑器（HyperFrames 同款数据契约）。
 *
 * 数据源是 spec.scenes[i].keyframes：{percentage, properties, ease?}[]，
 * 与 HF 的 GsapPercentageKeyframe 同形。本模块只改 spec JSON 并触发
 * recompose()——渲染仍走 xmedia-kit 原有 compose → bake 管线。
 *
 * 之所以是独立模块而不是 inspector.js 的分片：studio_ui.html 是确定性
 * 构建产物，分片行号受 build-order.json 约束；独立模块经 hf_studio 的
 * </body> 注入点加载，不改产物、不破坏 freshness 校验。
 */

(function () {
"use strict";

var KF_EASES = [
  "none", "linear",
  "power1.in", "power1.out", "power1.inOut",
  "power2.in", "power2.out", "power2.inOut",
  "power3.in", "power3.out", "power3.inOut",
  "sine.in", "sine.out", "sine.inOut",
  "expo.in", "expo.out", "expo.inOut",
  "circ.in", "circ.out", "circ.inOut",
  "back.in", "back.out", "back.inOut",
  "elastic.in", "elastic.out", "elastic.inOut",
  "bounce.in", "bounce.out", "bounce.inOut"
];
var KF_CHANNELS = [
  ["opacity", "透明度", 0, 1, 0.01],
  ["x", "水平位移", -400, 400, 1],
  ["y", "垂直位移", -400, 400, 1],
  ["scale", "缩放", 0, 3, 0.01],
  ["rotation", "旋转", -360, 360, 1]
];

/* 贝塞尔路径采样（HF EaseCurveSection 同款 overshoot 留白）：
   用 GSAP 的 parseEase 取真实曲线，非单调 ease 也能如实画出。 */
function kfEasePath(ease, w, h) {
  var fn = (window.gsap && window.gsap.parseEase) ?
      window.gsap.parseEase(ease || "none") : null;
  var pts = [];
  var n = 48, pad = 6, head = 10;
  for (var i = 0; i <= n; i++) {
    var t = i / n;
    var v = fn ? fn(t) : t;
    var x = pad + t * (w - pad * 2);
    var y = pad + head + (1 - v) * (h - pad * 2 - head);
    pts.push((i ? "L" : "M") + x.toFixed(1) + "," + y.toFixed(1));
  }
  return pts.join(" ");
}

function kfScene() {
  return (selIdx >= 0 && state.spec && state.spec.scenes &&
          state.spec.scenes[selIdx]) ? state.spec.scenes[selIdx] : null;
}

/* 归一化：过滤非法帧、按百分比排序、首帧钉在 0%。返回 null = 无关键帧。 */
function kfNormalize(list) {
  if (!Array.isArray(list)) return null;
  var out = [];
  for (var i = 0; i < list.length; i++) {
    var k = list[i];
    if (!k || typeof k !== "object") continue;
    var pct = Number(k.percentage);
    if (!isFinite(pct) || pct < 0 || pct > 100) continue;
    var props = {};
    for (var j = 0; j < KF_CHANNELS.length; j++) {
      var ch = KF_CHANNELS[j][0];
      if (k.properties && k.properties[ch] != null &&
          isFinite(Number(k.properties[ch]))) props[ch] = Number(k.properties[ch]);
    }
    if (!Object.keys(props).length) continue;
    var row = { percentage: Math.round(pct * 100) / 100, properties: props };
    if (k.ease) row.ease = String(k.ease);
    out.push(row);
  }
  out.sort(function (a, b) { return a.percentage - b.percentage; });
  return out.length >= 2 && out[0].percentage === 0 ? out : null;
}

function kfCommit(list, easeEach) {
  var sc = kfScene();
  if (!sc) return;
  var norm = kfNormalize(list);
  if (norm) {
    sc.keyframes = norm;
    if (easeEach && easeEach !== "none") sc.keyframe_ease = easeEach;
    else delete sc.keyframe_ease;
  } else {
    delete sc.keyframes;
    delete sc.keyframe_ease;
  }
  if (norm && sc.animation === "none") sc.animation = "fade_in";
  document.getElementById("spec").value = JSON.stringify(state.spec, null, 2);
  log("关键帧 → 场景 " + selIdx + "，" + (norm ? norm.length + " 帧" : "清除") + "，重组合成…");
  recompose();
  window.dispatchEvent(new CustomEvent("hf-keyframes-changed"));
}

function kfEl(id) { return document.getElementById(id); }

/* spec 是本地文件，但仍可能由 agent 写入——所有进 innerHTML 的字符串
   都过一遍转义（与 shared/dom.js 的 escHtml 同语义，这里自带以免依赖注入顺序）。 */
function kfEsc(v) {
  return String(v == null ? "" : v).replace(/[&<>"']/g, function (c) {
    return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
  });
}

/* 在 Inspector 的「入场动画」后面插入一段容器（幂等）。 */
function kfEnsureHost() {
  var anchor = kfEl("insp-anim");
  if (!anchor) return null;
  var host = kfEl("kf-editor");
  if (host) return host;
  host = document.createElement("div");
  host.id = "kf-editor";
  host.className = "kf-editor";
  var sec = anchor.closest(".insp-section") || anchor.parentNode;
  sec.appendChild(host);
  return host;
}

function kfRender() {
  var host = kfEnsureHost();
  if (!host) return;
  var sc = kfScene();
  if (!sc) { host.innerHTML = ""; return; }
  var kfs = kfNormalize(sc.keyframes) || [
    { percentage: 0, properties: { opacity: 0 } },
    { percentage: 100, properties: { opacity: 1 } }
  ];
  var easeEach = KF_EASES.indexOf(sc.keyframe_ease) >= 0 ?
      sc.keyframe_ease : "none";
  var rows = kfs.map(function (k, i) {
    var pct = Math.round(k.percentage * 100) / 100;
    var ease = KF_EASES.indexOf(k.ease) >= 0 ? k.ease : "none";
    var channels = KF_CHANNELS.map(function (ch) {
      var key = ch[0], label = ch[1], v = k.properties[key];
      if (v == null) return "";
      return '<label class="kf-ch"><span>' + kfEsc(label) + '</span>' +
        '<input type="number" data-kf-row="' + i + '" data-kf-ch="' + key +
        '" value="' + kfEsc(v) + '" step="' + ch[4] + '"></label>';
    }).join("");
    return '<div class="kf-row" data-kf-row="' + i + '">' +
      '<div class="kf-row-head">' +
        '<span class="kf-num">' + (i + 1) + '</span>' +
        '<label class="kf-pct"><span>位置 %</span>' +
          '<input type="number" data-kf-row="' + i + '" data-kf-pct="1" ' +
          'min="0" max="100" step="0.5" value="' + pct + '"' +
          (i === 0 ? ' disabled' : '') + '></label>' +
        '<label class="kf-ease"><span>到达缓动</span><select data-kf-row="' + i +
          '" data-kf-ease="1">' + KF_EASES.map(function (e) {
            return '<option value="' + e + '"' + (e === ease ? ' selected' : '') +
              '>' + e + '</option>';
          }).join("") + '</select></label>' +
        (i > 0 ? '<button type="button" class="kf-del" data-kf-del="' + i +
          '" title="删除此帧">×</button>' : '') +
      '</div><div class="kf-channels">' + channels + '</div></div>';
  }).join("");
  host.innerHTML =
    '<div class="kf-head"><span class="kf-title">关键帧</span>' +
      '<span class="kf-sub">与 HyperFrames 同款契约 · 逐 seek 确定性</span></div>' +
    '<div class="kf-curve"><svg viewBox="0 0 220 64" preserveAspectRatio="none">' +
      '<path class="kf-grid" d="M6,6 H214 M6,58 H214"/>' +
      '<path class="kf-line" d="' + kfEasePath(easeEach, 220, 64) + '"/>' +
      '</svg><label class="kf-each"><span>easeEach</span><select id="kf-each">' +
      KF_EASES.map(function (e) {
        return '<option value="' + e + '"' + (e === easeEach ? ' selected' : '') +
          '>' + e + '</option>';
      }).join("") + '</select></label></div>' +
    '<div class="kf-rows">' + rows + '</div>' +
    '<div class="kf-actions">' +
      '<button type="button" id="kf-add">+ 添加关键帧</button>' +
      '<button type="button" id="kf-clear">清除（回到预设动画）</button>' +
    '</div>';

  kfEl("kf-each").onchange = function () {
    kfCommit(kfNormalize(sc.keyframes) || [], this.value);
  };
  kfEl("kf-add").onclick = function () {
    var list = kfNormalize(sc.keyframes) || [];
    if (!list.length) {
      kfCommit([
        { percentage: 0, properties: { opacity: 0 } },
        { percentage: 100, properties: { opacity: 1 } }
      ], kfEl("kf-each").value);
      return;
    }
    // 末帧固定是 100% 终点；新帧插在它之前，取倒数第二帧与末帧的中点，
    // 避免追加一个同样落在 100% 的重复帧（GSAP 会吞掉同百分比的后者）。
    var end = list[list.length - 1];
    var prev = list.length > 1 ? list[list.length - 2] : { percentage: 0 };
    var pct = Math.round(((prev.percentage + end.percentage) / 2) * 100) / 100;
    if (pct <= prev.percentage || pct >= end.percentage) {
      pct = Math.round((prev.percentage + (end.percentage - prev.percentage) / 3) * 100) / 100;
    }
    var props = {};
    Object.keys(prev.properties).forEach(function (k) {
      var v = Number(prev.properties[k]);
      props[k] = (k === "opacity") ? Math.min(1, v + 0.25) : v;
    });
    if (!Object.keys(props).length) props = { opacity: 1 };
    list.splice(list.length - 1, 0, { percentage: pct, properties: props });
    kfCommit(list, kfEl("kf-each").value);
  };
  kfEl("kf-clear").onclick = function () { kfCommit([], null); };
  host.querySelectorAll("[data-kf-del]").forEach(function (btn) {
    btn.onclick = function () {
      var idx = Number(btn.getAttribute("data-kf-del"));
      var list = kfNormalize(sc.keyframes) || [];
      list.splice(idx, 1);
      kfCommit(list, kfEl("kf-each").value);
    };
  });
  host.querySelectorAll("input[data-kf-row]").forEach(function (input) {
    input.onchange = function () {
      var list = kfNormalize(sc.keyframes) || [];
      var i = Number(input.getAttribute("data-kf-row"));
      if (!list[i]) return;
      if (input.hasAttribute("data-kf-pct")) {
        list[i].percentage = Math.max(0, Math.min(100,
          Number(input.value) || 0));
      } else {
        list[i].properties[input.getAttribute("data-kf-ch")] =
          Number(input.value) || 0;
      }
      kfCommit(list, kfEl("kf-each").value);
    };
  });
  host.querySelectorAll("select[data-kf-ease]").forEach(function (sel) {
    sel.onchange = function () {
      var list = kfNormalize(sc.keyframes) || [];
      var i = Number(sel.getAttribute("data-kf-row"));
      if (!list[i]) return;
      if (sel.value === "none") delete list[i].ease;
      else list[i].ease = sel.value;
      kfCommit(list, kfEl("kf-each").value);
    };
  });
}

window.addEventListener("hf-keyframes-changed", kfRender);
// 注入脚本在 </body> 前执行，DOM 已就绪。场景切换/属性刷新后重绘；
// 用轮询钩子避免侵入 inspector.js 分片（其行号受 build-order.json 约束）。
setInterval(function () {
  var host = kfEl("kf-editor");
  var sc = kfScene();
  var sig = sc ? (selIdx + ":" + JSON.stringify(sc.keyframes || []) +
    ":" + (sc.keyframe_ease || "")) : "";
  if (host && host._sig !== sig) { host._sig = sig; kfRender(); }
  else if (!host && sc) kfRender();
  else if (host && !sc) host.innerHTML = "";
}, 250);

})();
