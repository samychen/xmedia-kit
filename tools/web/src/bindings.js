import { $ } from "./shared/dom.js";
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
import { bindRightTabs } from "./panels/layers.js";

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
/* 左栏四面板统一切换（项目/对话/模板/品牌）：tab 高亮 + 面板互斥。
   对话（chat）是主面板——HF 的 chat 左栏形态。 */
function switchLeftPanel(name) {
  var tabs = { projects: "tab-projects", chat: "tab-chat",
               templates: "tab-templates",
               brand: "tab-brand" };
  var panels = { projects: "projects-panel", chat: "chat-panel",
                 templates: "templates-panel", brand: "brand-panel" };
  for (var k in tabs) {
    $(tabs[k]).classList.toggle("active", k === name);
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
$("tab-chat").onclick = function () { switchLeftPanel("chat"); };
$("tab-projects").onclick = function () { switchLeftPanel("projects"); };
$("tab-templates").onclick = function () { switchLeftPanel("templates"); };
$("tab-brand").onclick = function () { switchLeftPanel("brand"); };
