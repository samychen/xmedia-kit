import { selectScene } from "./panels/scenes.js";
import { persistRecompose, refresh } from "./panels/status.js";
import { handleState, pvCmd, renderAudioBtn } from "./preview/driver.js";
import { fitPreview, zoomStep } from "./preview/zoom.js";
import { log, $ } from "./shared/dom.js";
import { fps } from "./shared/time.js";
import { snapTime } from "./timeline/model.js";
import { applyRangeGeom, clearRange, ensureRangeOverlay, pushRange, syncRangeUI, tlTotal } from "./timeline/range.js";
import { deleteCaptionSegment, splitAtPlayhead } from "./timeline/trim.js";

export function shortcut(code, shift, meta, ctrl, editable) {
  if ((meta || ctrl) && code === "Enter") { recompose(); return true; }
  if (editable) return false;
  if (code === "Space") { pvCmd("toggle"); return true; }
  // 切割：S 在播放头处下刀（⌘/Ctrl+S 留给浏览器保存，不拦）
  if (code === "KeyS" && !meta && !ctrl) { splitAtPlayhead(); return true; }
  if (code === "KeyM") {
    audioOn = !audioOn;
    pvCmd("setMuted", !audioOn);
    renderAudioBtn();
    return true;
  }
  if (code === "ArrowLeft") { pvCmd("step", shift ? -10 : -1); return true; }
  if (code === "ArrowRight") { pvCmd("step", shift ? 10 : 1); return true; }
  if (code === "Home") { pvCmd("goto", 0); return true; }
  if (code === "End") {
    pvCmd("goto", Math.max(0, state.duration - 1 / fps())); return true;
  }
  // 区间打点：I = in，O = out（以播放头为基准，遵守吸附）。
  if (code === "KeyI" || code === "KeyO") {
    var at = snapTime(Math.max(0, Math.min(tlTotal(), lastTime)));
    var gap = 1 / fps();
    if (code === "KeyI") {
      if (!tlRange) tlRange = { a: at, b: Math.min(tlTotal(), at + gap) };
      else tlRange.a = at;
      if (tlRange.b <= tlRange.a) {
        tlRange.b = Math.min(tlTotal(), tlRange.a + gap);
      }
    } else {
      if (!tlRange) tlRange = { a: Math.max(0, at - gap), b: at };
      else tlRange.b = at;
      if (tlRange.b <= tlRange.a) tlRange.a = Math.max(0, tlRange.b - gap);
    }
    ensureRangeOverlay();
    applyRangeGeom();
    syncRangeUI();
    pushRange();
    return true;
  }
  if (code === "Escape") {
    if (capSelected) {
      capSelected = null;
      document.querySelectorAll(".clip.caption.sel").forEach(function (x) {
        x.classList.remove("sel");
      });
      return true;
    }
    if (tlRange) { clearRange(); return true; }
  }
  // 字幕段删除：先在字幕轨点选一段，再按 Delete/Backspace
  if ((code === "Delete" || code === "Backspace") && capSelected) {
    deleteCaptionSegment(capSelected);
    return true;
  }
  if (code === "Equal" || code === "NumpadAdd") { zoomStep(1); return true; }
  if (code === "Minus" || code === "NumpadSubtract") {
    zoomStep(-1); return true;
  }
  return false;
}
document.addEventListener("keydown", function (ev) {
  var tag = (ev.target.tagName || "").toLowerCase();
  var editable = tag === "input" || tag === "textarea" || tag === "select" || !!ev.target.isContentEditable;
  if (shortcut(ev.code, ev.shiftKey, ev.metaKey, ev.ctrlKey, editable)) {
    ev.preventDefault();
  }
});
/* 快捷键帮助浮层：?（Shift+/）切换，Esc/× 关闭 */
function toggleKbdHelp(on) {
  var el = $("kbd-help");
  if (el) el.style.display = on ? "grid" : "none";
}
document.addEventListener("keydown", function (ev) {
  if (ev.key === "?" ) {
    var el = $("kbd-help");
    toggleKbdHelp(el && el.style.display !== "grid");
  }
  if (ev.key === "Escape") toggleKbdHelp(false);
});
(function () {
  var x = $("kbd-close");
  if (x) x.onclick = function () { toggleKbdHelp(false); };
})();
window.addEventListener("resize", fitPreview);
window.addEventListener("message", function (ev) {
  /* 预览 iframe 与本页同源（/preview 注入）；跨源消息一律丢弃。 */
  if (ev.origin !== location.origin) return;
  var d = ev.data || {};
  /* 重组重载后旧 iframe 的迟到状态消息必须丢弃：否则它会抢在新文档
     首帧之前消费 pendingApplied/pendingPlayback，把 seek/起播作用在
     即将销毁的旧页上，新预览停在旧位置且不恢复播放（Safari 高发）。
     按重载代际 token（URL t=）判新旧——WebKit 同源导航复用 Window
     对象，ev.source / contentWindow 身份都不可靠。 */
  if (d.mcStudioToken !== pvToken) return;
  if (d.mcStudioState || typeof d.mcStudioTime === "number") {
    handleState(d);
  }
  if (typeof d.mcStudioSelect === "number" &&
      d.mcStudioSelect < ((state.spec.scenes || []).length)) {
    selectScene(d.mcStudioSelect, false);
    /* 元素级画布：预览里点中的元素 → Inspector 定位对应字段并短暂
       高亮（HF 的"点画面直接改"闭环）。字段可能不存在（类型不同/
       自定义模板），静默忽略。 */
    var f = d.mcStudioField;
    if (f) {
      var el = $("insp-f-" + f);
      if (el && f !== "narration") {
        el.scrollIntoView({ block: "center", behavior: "smooth" });
        el.focus({ preventScroll: true });
        el.classList.add("insp-flash");
        setTimeout(function () { el.classList.remove("insp-flash"); }, 900);
      }
    }
  }
  if (d.mcStudioKey) {
    shortcut(d.mcStudioKey, d.shiftKey, d.metaKey, d.ctrlKey, false);
  }
  var pos = d.mcStudioLottiePosition;
  if (pos && Number.isInteger(pos.idx) && state.spec.scenes &&
      pos.idx >= 0 && pos.idx < state.spec.scenes.length) {
    var scene = state.spec.scenes[pos.idx];
    if (scene.type === "lottie" && isFinite(pos.x) && isFinite(pos.y)) {
      scene.x = Math.round(Math.max(0, Math.min(1, pos.x)) * 10000) / 10000;
      scene.y = Math.round(Math.max(0, Math.min(1, pos.y)) * 10000) / 10000;
      $("spec").value = JSON.stringify(state.spec, null, 2);
      selectScene(pos.idx, false);
      persistRecompose();
    }
  }
  var elementPos = d.mcStudioElementPosition;
  if (elementPos && Number.isInteger(elementPos.idx) && state.spec.scenes &&
      elementPos.idx >= 0 && elementPos.idx < state.spec.scenes.length) {
    var elementScene = state.spec.scenes[elementPos.idx];
    if (elementScene.type !== "lottie" && isFinite(elementPos.offsetX) &&
        isFinite(elementPos.offsetY)) {
      var htmlElementKey = typeof elementPos.key === "string" &&
          /^html-\d+-\d+$/.test(elementPos.key) ? elementPos.key : "";
      if (elementScene.type === "html") {
        if (!htmlElementKey) return;
        var offsets = elementScene.element_offsets;
        if (!offsets || typeof offsets !== "object" || Array.isArray(offsets)) {
          offsets = elementScene.element_offsets = {};
        }
        offsets[htmlElementKey] = {
          x: Math.round(elementPos.offsetX * 100) / 100,
          y: Math.round(elementPos.offsetY * 100) / 100,
        };
      } else {
        elementScene.offset_x = Math.round(elementPos.offsetX * 100) / 100;
        elementScene.offset_y = Math.round(elementPos.offsetY * 100) / 100;
      }
      $("spec").value = JSON.stringify(state.spec, null, 2);
      selectScene(elementPos.idx, false);
      persistRecompose();
    }
  }
});
$("pv").addEventListener("load", function () { fitPreview(); pushRange(); });
refresh().then(function () {
  if (window.ResizeObserver) {
    new ResizeObserver(function () { fitPreview(); }).observe($("pvwrap"));
  }
  /* docking 入场：Home 创建流（?fresh=1）跳进编辑器的一次性仪式感。 */
  if (location.search.indexOf("fresh=1") >= 0) {
    document.body.classList.add("docking");
    setTimeout(function () { document.body.classList.remove("docking"); },
               1400);
    history.replaceState(null, "", location.pathname);
  }
}).catch(function (e) {
  log("状态加载失败：" + e.message, "err");
  log((e.stack || "").split(String.fromCharCode(10)).slice(0, 4).join(String.fromCharCode(10)), "err");
});
