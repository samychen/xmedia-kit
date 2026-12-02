import { $, log } from "./shared/dom.js";
import { refresh } from "./panels/status.js";
import { pvCmd, renderAudioBtn, seekTo, unlockPreviewAudio, updatePlayhead } from "./preview/driver.js";
import { phFrame } from "./preview/playhead.js";
import { fitPreview } from "./preview/zoom.js";
import { ICON } from "./shared/icons.js";
import { fps } from "./shared/time.js";
import { clearRange, pushRange, rangeOpen, syncRangeUI } from "./timeline/range.js";
import { renderTimeline, zoomTimeline } from "./timeline/render.js";
import { splitAtPlayhead } from "./timeline/trim.js";
import { tplRender } from "./panels/templates.js";
import { brandRender } from "./panels/brand.js";
import { projectsRender } from "./panels/projects.js";
import { drawInit } from "./preview/draw.js";
import { bindRightTabs, switchRightPanel } from "./panels/layers.js";

/* ---------------- 交互绑定 ---------------- */
$("btn-play").innerHTML = ICON.play;
renderAudioBtn();
phRaf = requestAnimationFrame(phFrame);  // 播放头自持的匀速视觉时钟
$("btn-play").onclick = function () { pvCmd("toggle"); };
$("btn-first").onclick = function () { pvCmd("goto", 0); };
$("btn-last").onclick = function () {
  pvCmd("goto", Math.max(0, state.duration - 1 / fps()));
};
$("btn-prev").onclick = function () { pvCmd("step", -1); };
$("btn-next").onclick = function () { pvCmd("step", 1); };
$("btn-loop").onclick = function () {
  loopOn = !loopOn;
  $("btn-loop").classList.toggle("on", loopOn);
  pvCmd("loop", loopOn);
};
$("rate").onchange = function () { pvCmd("rate", parseFloat(this.value)); };
$("btn-audio").onclick = function () {
  audioOn = !audioOn;
  pvCmd("setMuted", !audioOn);
  renderAudioBtn();
};
$("vol").addEventListener("input", function () {
  pvCmd("setVolume", parseFloat(this.value) / 100);
});
$("audio-hint").onclick = function () {
  audioBlocked = false;
  audioUnlocked = false;
  unlockPreviewAudio();
  pvCmd("enableAudio");
  renderAudioBtn();
};
/* 任意用户手势都尝试解锁一次 iframe 内音轨（自动播放策略）。 */
document.addEventListener("pointerdown", unlockPreviewAudio, true);
document.addEventListener("keydown", unlockPreviewAudio, true);
$("scrub").addEventListener("input", function () {
  pvCmd("goto", parseFloat(this.value) / fps());
});
$("zoom").onchange = fitPreview;
$("bg-mode").onchange = function () {
  $("pvwrap").className = this.value;
  if ($("btn-grid").classList.contains("on")) $("pvwrap").classList.add("grid");
  if ($("btn-safe").classList.contains("on")) $("pvwrap").classList.add("safe");
};
$("btn-grid").onclick = function () {
  this.classList.toggle("on");
  $("pvwrap").classList.toggle("grid", this.classList.contains("on"));
};
$("btn-safe").onclick = function () {
  this.classList.toggle("on");
  $("pvwrap").classList.toggle("safe", this.classList.contains("on"));
};
$("btn-full").onclick = function () {
  if (document.fullscreenElement) { document.exitFullscreen(); return; }
  if ($("pvwrap").requestFullscreen) {
    $("pvwrap").requestFullscreen().then(fitPreview, function () {});
  }
};
/* 时间轴工具栏：与预览传输条复用同一套驱动命令。 */
$("tl-first").onclick = function () { pvCmd("goto", 0); };
$("tl-last").onclick = function () {
  pvCmd("goto", Math.max(0, state.duration - 1 / fps()));
};
$("tl-prevf").onclick = function () { pvCmd("step", -1); };
$("tl-nextf").onclick = function () { pvCmd("step", 1); };
$("tl-play").onclick = function () { pvCmd("toggle"); };
$("tl-add-track").onclick = function () {
  var maxTrack = 0;
  (state.spec.scenes || []).forEach(function (sc) {
    maxTrack = Math.max(maxTrack, Number(sc.track) || 0);
  });
  tlDropTrack = maxTrack + 1;
  renderTimeline();
};
$("tl-zoom-in").onclick = function () { zoomTimeline(1.4); };
$("tl-zoom-out").onclick = function () { zoomTimeline(1 / 1.4); };
/* 缩放滑杆：百分比相对「适配窗口」基准（tlFitPPS），与 ± 按钮走同一条
   zoomTimeline 通道，钳制与 UI 回写都只有一处。 */
$("tl-zoom-slider").addEventListener("input", function () {
  var pct = Math.max(10, Math.min(1000, Number(this.value) || 100));
  zoomTimeline((tlFitPPS || tlPPS) * pct / 100 / tlPPS);
});
$("tl-split").onclick = function () { splitAtPlayhead(); };
/* 区间：拖拽框选 / 两端把手 / 区间内播放与循环。 */
$("tl-range-mode").onclick = function () {
  tlRangeMode = !tlRangeMode;
  if (tlRangeMode) tlMarqueeMode = false;
  syncRangeUI();
  $("tl-marquee-mode").classList.toggle("on", tlMarqueeMode);
  $("timeline").classList.toggle("marquee-mode", tlMarqueeMode);
};
$("tl-marquee-mode").onclick = function () {
  tlMarqueeMode = !tlMarqueeMode;
  if (tlMarqueeMode) tlRangeMode = false;
  syncRangeUI();
  $("timeline").classList.toggle("marquee-mode", tlMarqueeMode);
  this.classList.toggle("on", tlMarqueeMode);
};
$("tl-follow").onclick = function () {
  tlFollow = !tlFollow;
  this.classList.toggle("on", tlFollow);
  this.textContent = tlFollow ? "跟随" : "跟随已暂停";
  if (tlFollow && playing) updatePlayhead(phVisual, state.duration);
};
$("tl-range-play").onclick = function () {
  if (!rangeOpen()) return;
  seekTo(tlRange.a);
  pushRange();
  pvCmd("play");
};
$("tl-range-loop").onclick = function () {
  rangeLoop = !rangeLoop;
  syncRangeUI();
  pushRange();
  if (rangeLoop && rangeOpen()) {
    if (lastTime < tlRange.a - 0.02 || lastTime >= tlRange.b - 0.02) {
      seekTo(tlRange.a);
    }
  }
};
$("tl-range-clear").onclick = function () { clearRange(); };
$("tl-snap").onclick = function () {
  tlSnap = !tlSnap;
  this.classList.toggle("on", tlSnap);
  this.textContent = tlSnap ? "吸附 开" : "吸附 关";
};
$("btn-log").onclick = function () {
  var el = $("log");
  el.classList.toggle("open");
  this.classList.toggle("on", el.classList.contains("open"));
};
$("btn-timeline").onclick = function () {
  var dock = document.querySelector(".dock");
  var collapsed = dock.classList.toggle("collapsed");
  this.textContent = collapsed ? "展开" : "收起";
  this.title = collapsed ? "展开时间轴" : "收起时间轴";
  this.setAttribute("aria-label", this.title);
  this.setAttribute("aria-expanded", String(!collapsed));
  $("timeline").setAttribute("aria-hidden", String(collapsed));
  requestAnimationFrame(fitPreview);
};
/* 左栏四面板统一切换（项目/对话/模板/品牌）：面板互斥。
   切换入口是左侧 rail 图标（顶部 tabs 已移除，避免与 rail 重复）。 */
function switchLeftPanel(name) {
  var panels = { projects: "projects-panel", chat: "chat-panel",
                 templates: "templates-panel", brand: "brand-panel" };
  for (var k in panels) {
    $(panels[k]).style.display = k === name ? "flex" : "none";
  }
  if (name === "templates") tplRender();
  if (name === "brand") brandRender();
  if (name === "projects") projectsRender();
}
var pc = $("pvtool-comment");
if (pc) pc.onclick = function () {
  var ta = $("insp-comment");
  if (ta) {
    ta.scrollIntoView({ block: "center", behavior: "smooth" });
    ta.focus({ preventScroll: true });
    ta.classList.add("insp-flash");
    setTimeout(function () { ta.classList.remove("insp-flash"); }, 900);
  }
};
drawInit();
bindRightTabs();

/* ---------- 左右侧 rail：切换面板 + 点击当前项收展 ---------- */
var workspace = $("workspace");
var leftRailMap = { chat: "lrail-chat", projects: "lrail-projects",
                    templates: "lrail-templates", brand: "lrail-brand" };
var leftPanel = "chat";
function syncLeftRail() {
  for (var k in leftRailMap) {
    // 收起态仍高亮当前面板图标，提示点击可展开
    $(leftRailMap[k]).classList.toggle("active", k === leftPanel);
  }
}
function railLeft(name) {
  var collapsed = workspace.classList.contains("left-collapsed");
  if (!collapsed && name === leftPanel) {
    workspace.classList.add("left-collapsed");
  } else {
    workspace.classList.remove("left-collapsed");
    leftPanel = name;
    switchLeftPanel(name);
  }
  syncLeftRail();
  requestAnimationFrame(fitPreview);
}
for (var lk in leftRailMap) {
  (function (name, id) { $(id).onclick = function () { railLeft(name); }; })(lk, leftRailMap[lk]);
}

var rightRailMap = { insp: "rrail-insp", layers: "rrail-layers",
                     files: "rrail-files", settings: "rrail-settings" };
var rightPanel = "insp";
function syncRightRail() {
  for (var k in rightRailMap) {
    // 收起态仍高亮当前面板图标，提示点击可展开
    $(rightRailMap[k]).classList.toggle("active", k === rightPanel);
  }
}
function railRight(name) {
  var collapsed = workspace.classList.contains("right-collapsed");
  if (!collapsed && name === rightPanel) {
    workspace.classList.add("right-collapsed");
  } else {
    workspace.classList.remove("right-collapsed");
    rightPanel = name;
    switchRightPanel(name);
  }
  syncRightRail();
  requestAnimationFrame(fitPreview);
}
for (var rk in rightRailMap) {
  (function (name, id) { $(id).onclick = function () { railRight(name); }; })(rk, rightRailMap[rk]);
}

/* 顶栏「首页」不整页跳转（避免白屏突兀），改为在左栏内联打开项目面板。 */
if ($("crumb-home")) {
  $("crumb-home").onclick = function (ev) {
    ev.preventDefault();
    railLeft("projects");
  };
}

/* 收展左右面板时 center 尺寸连续变化：用 ResizeObserver 实时重算预览缩放，
   让画布随 grid 过渡平滑跟随，而不是收展后一次性跳到最终尺寸（跳变）。 */
if (window.ResizeObserver && $("pvwrap")) {
  var _fitRaf = 0;
  new ResizeObserver(function () {
    if (_fitRaf) return;
    _fitRaf = requestAnimationFrame(function () { _fitRaf = 0; fitPreview(); });
  }).observe($("pvwrap"));
}

/* ---------- 深色 / 浅色主题一键切换（localStorage 记忆） ---------- */
var THEME_KEY = "xmedia-studio-theme";
function applyTheme(t) {
  document.documentElement.dataset.theme = t;
  var b = $("btn-theme");
  if (b) {
    b.textContent = t === "dark" ? "☀️" : "🌙";
    b.title = t === "dark" ? "切换到浅色主题" : "切换到深色主题";
    b.setAttribute("aria-label", b.title);
  }
}
var savedTheme = "light";
try { savedTheme = localStorage.getItem(THEME_KEY) || "light"; } catch (e) { /* 隐私模式忽略 */ }
applyTheme(savedTheme);
if ($("btn-theme")) {
  $("btn-theme").onclick = function () {
    var next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    try { localStorage.setItem(THEME_KEY, next); } catch (e) { /* 忽略 */ }
    applyTheme(next);
  };
}

/* ---------- 导入网页（本地 html 文件 / 网址 → iframe 场景） ---------- */
function webStatus(t, c) {
  var el = $("web-status");
  if (el) { el.textContent = t || ""; el.className = t ? (c || "") : ""; }
}
if ($("btn-web")) {
  $("btn-web").onclick = function () {
    var d = $("web-panel");
    if (d) { try { d.showModal(); } catch (e) { d.classList.add("open"); } }
    webStatus("");
  };
  $("web-x").onclick = function () {
    var d = $("web-panel"); if (d && d.open) d.close();
  };
  $("web-go").onclick = function () {
    var btn = $("web-go");
    var url = ($("web-url").value || "").trim();
    var f = $("web-file").files && $("web-file").files[0];
    var dur = parseFloat($("web-dur").value) || 6;
    var payload = { duration: dur };
    var submit = function () {
      btn.disabled = true; webStatus("插入中…");
      fetch("/api/web-scene", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }).then(function (r) {
        return r.json().then(function (j) {
          if (!r.ok || j.error) throw new Error(j.error || ("HTTP " + r.status));
          return j;
        });
      }).then(function (j) {
        btn.disabled = false;
        webStatus("已插入场景 #" + (j.scene_index + 1), "ok");
        log("已导入网页场景：" + j.src, "ok");
        var d = $("web-panel"); if (d && d.open) d.close();
        refresh(true, j.scene_index);
      }).catch(function (e) {
        btn.disabled = false; webStatus("导入失败：" + e.message, "err");
      });
    };
    if (f) {
      var rd = new FileReader();
      rd.onload = function () { payload.data = rd.result; payload.name = f.name; submit(); };
      rd.onerror = function () { webStatus("读取文件失败", "err"); };
      rd.readAsDataURL(f);
    } else if (url) { payload.url = url; submit(); }
    else { webStatus("请填写网址或选择本地 html 文件", "err"); }
  };
}
