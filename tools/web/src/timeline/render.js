import { selectScene, selectScenes, addSceneAfter } from "../panels/scenes.js";
import { seekTo, updatePlayhead } from "../preview/driver.js";
import { startPhAnim } from "../preview/playhead.js";
import { log, notice, $ } from "../shared/dom.js";
import { HEAD_W, sceneTypeName } from "../shared/state.js";
import { fmtTime, fps } from "../shared/time.js";
import {
  TRACKS, capSegments, capTrackSub, hashSeed, loadThumbsForClip,
  loadWaveForClip, mk, sceneTexts, snapDetail, snapRangeDetail,
  snapTime, stripHTML, timelineOverlaps, waveSVG
} from "./model.js";
import { applyRangeGeom, ensureRangeOverlay, startRangeDrag, syncRangeUI } from "./range.js";
import {
  deleteCaptionSegment, moveClipToTrack, moveGroupToTrack, reorderGroupTo,
  reorderTo, splitScene, trimCommit, trimLeftCommit
} from "./trim.js";

/* ---------------- 视觉辅助：磁吸线 / 浮动 HUD / 自动滚屏 / iframe 隔离 ---------------- */
/*  lane 尾部留白：容纳轨尾「+ 新增场景」按钮，fit 时不产生横向滚动。 */
var TL_TAIL = 26;

/* 轨道画布宽度始终至少铺满可视视口，避免短项目或缩小时右侧出现大块空白断层。 */
function timelineLaneWidth(totalSec) {
  var tlEl = $("timeline");
  var viewW = Math.max(220, (tlEl ? tlEl.clientWidth : 800) - HEAD_W);
  return Math.max(viewW, Math.round(totalSec * tlPPS) + TL_TAIL);
}

function dragShield(on) {
  document.body.classList.toggle("tl-dragging", !!on);
}

function getSnapGuide() {
  var g = $("tl-grid");
  if (!g) return null;
  var el = $("tl-snap-guide");
  if (!el || el.parentNode !== g) {
    el = mk("div", "");
    el.id = "tl-snap-guide";
    g.appendChild(el);
  }
  return el;
}

function showSnapGuide(timeSec, kind) {
  var el = getSnapGuide();
  if (!el) return;
  if (timeSec == null || !isFinite(timeSec)) {
    el.style.display = "none";
    el.classList.remove("playhead");
    return;
  }
  el.style.display = "block";
  el.style.left = (HEAD_W + Math.max(0, timeSec) * tlPPS) + "px";
  el.classList.toggle("playhead", kind === "playhead");
}

function showDragHud(clientX, clientY, text) {
  var hud = $("tl-drag-hud");
  if (!hud) {
    hud = mk("div", "");
    hud.id = "tl-drag-hud";
    document.body.appendChild(hud);
  }
  if (!text) { hud.style.display = "none"; return; }
  hud.textContent = text;
  hud.style.display = "block";
  hud.style.left = Math.max(60, Math.min(window.innerWidth - 60, clientX)) + "px";
  hud.style.top = Math.max(28, clientY - 14) + "px";
}

function hideDragOverlays() {
  dragShield(false);
  showSnapGuide(null, null);
  showDragHud(0, 0, "");
  document.querySelectorAll(".tl-row.drop-target").forEach(function (r) {
    r.classList.remove("drop-target");
  });
}

/* 当前最大场景轨号（含待投放空轨 tlDropTrack）——新轨道插入位 = 此值 + 1。 */
function maxSceneTrack() {
  var m = 0;
  (state.spec.scenes || []).forEach(function (sc) {
    m = Math.max(m, Number(sc.track) || 0);
  });
  if (tlDropTrack != null) m = Math.max(m, Number(tlDropTrack) || 0);
  return m;
}

function makeAutoScroller(onScrollTick, canExpandRight) {
  var raf = 0;
  var vx = 0;
  var lastEv = null;
  function step() {
    raf = 0;
    var sc = $("tl-scroll");
    if (!sc || !vx) return;
    if (vx > 0 && canExpandRight) {
      var gridEl = $("tl-grid");
      var needW = sc.scrollLeft + sc.clientWidth + vx + 40;
      if (gridEl && parseFloat(gridEl.style.width || "0") < needW) {
        gridEl.style.width = needW + "px";
      }
    }
    var next = Math.max(0, Math.min(sc.scrollWidth - sc.clientWidth, sc.scrollLeft + vx));
    if (next !== sc.scrollLeft) {
      sc.scrollLeft = next;
      if (onScrollTick && lastEv) onScrollTick(lastEv);
    }
    raf = requestAnimationFrame(step);
  }
  return {
    update: function (ev) {
      lastEv = ev;
      var sc = $("tl-scroll");
      if (!sc) return;
      var rect = sc.getBoundingClientRect();
      var leftEdge = rect.left + HEAD_W + 32;
      var rightEdge = rect.right - 32;
      if (ev.clientX < leftEdge && sc.scrollLeft > 0) {
        vx = -Math.max(4, Math.min(18, (leftEdge - ev.clientX) * 0.45));
      } else if (ev.clientX > rightEdge &&
                 (canExpandRight || sc.scrollLeft < sc.scrollWidth - sc.clientWidth)) {
        vx = Math.max(4, Math.min(18, (ev.clientX - rightEdge) * 0.45));
      } else {
        vx = 0;
      }
      if (vx && !raf) raf = requestAnimationFrame(step);
    },
    stop: function () {
      vx = 0;
      lastEv = null;
      if (raf) { cancelAnimationFrame(raf); raf = 0; }
    }
  };
}

/* 主轨（track 0 顺序流）拖拽插入位判定：仅统计顺序主轨片段，忽略叠加轨。 */
function dropInfoTrack0(t, dragIdx) {
  var specs = (state.spec && state.spec.scenes) || [];
  var sc = state.scenes || [];
  var seq = [];
  for (var i = 0; i < sc.length; i++) {
    var sp = specs[i] || {};
    if ((Number(sp.track) || 0) !== 0 || sp.start !== undefined) continue;
    seq.push({ idx: i, start: sc[i].start || 0, dur: sc[i].dur || 0 });
  }
  var ord = 0;
  for (var j = 0; j < seq.length; j++) {
    var item = seq[j];
    if (item.idx === dragIdx) continue;
    if (t < item.start + item.dur / 2) {
      return { target: item.idx, ord: ord + 1, lineX: item.start * tlPPS };
    }
    ord++;
  }
  var last = seq.length ? seq[seq.length - 1] : null;
  return {
    target: specs.length,
    ord: ord + 1,
    lineX: last ? (last.start + last.dur) * tlPPS : 0
  };
}

function dropInfoTrack0Group(t, indices) {
  var specs = (state.spec && state.spec.scenes) || [];
  var sc = state.scenes || [];
  var excluded = new Set(indices);
  var seq = [];
  for (var i = 0; i < sc.length; i++) {
    var sp = specs[i] || {};
    if (excluded.has(i) || (Number(sp.track) || 0) !== 0 || sp.start !== undefined) continue;
    seq.push({ idx: i, start: sc[i].start || 0, dur: sc[i].dur || 0 });
  }
  var ord = 0;
  for (var j = 0; j < seq.length; j++) {
    var item = seq[j];
    if (t < item.start + item.dur / 2) {
      return { target: item.idx, ord: ord + 1, lineX: item.start * tlPPS };
    }
    ord++;
  }
  var last = seq.length ? seq[seq.length - 1] : null;
  return {
    target: specs.length,
    ord: ord + 1,
    lineX: last ? (last.start + last.dur) * tlPPS : 0
  };
}

/* 单个场景 clip 构建（多轨各行共用）。 */
function buildSceneClip(idx, lane, tr) {
  var spec = (state.spec.scenes || [])[idx] || {};
  var locked = !!spec.narration;
  var s = state.scenes[idx] ||
      { start: 0, dur: Number(spec.duration) || 3 };
  var rawLabel = spec.name || spec.text || spec.quote || spec.value ||
      sceneTypeName(spec.type || "text");
  var clipLabel = String(rawLabel).replace(/<[^>]+>/g, " ")
      .replace(/\s+/g, " ").trim().slice(0, 24) || sceneTypeName(spec.type || "text");
  var total = Math.max(state.duration || (s.start + s.dur), 0.1);
  var w = Math.max(14, s.dur * tlPPS);
  var b = mk("div", "clip scene" + (locked ? " locked" : "") +
             (tlSelected.has(idx) || (!tlSelected.size && idx === selIdx) ? " sel" : ""));
  b.dataset.idx = String(idx);
  b.dataset.seq = ((Number(spec.track) || 0) === 0 && spec.start === undefined) ? "1" : "0";
  b.style.left = (s.start * tlPPS) + "px";
  b.style.width = w + "px";
  b.title = (locked ? "旁白锁定：可拖动重排或跨轨 · 右键切割禁用"
                    : "点选 · 拖动重排/跨轨 · 拖左右缘裁剪 · 右键播放头切割") +
            " · " + clipLabel;
  b.innerHTML = '<div class="cap">' + (idx + 1) + " · " + clipLabel +
    '<span class="dur">' + s.dur.toFixed(2) + "s</span></div>" +
    stripHTML(s, idx, w);
  if (spec.video) {
    var _strip = b.querySelector(".strip");
    if (_strip) {
      loadThumbsForClip(_strip, spec.video, spec.video_from || 0, s.dur);
    }
  }

  b.addEventListener("dblclick", function (ev) {
    if (ev.target.closest(".trim")) return;
    selectScene(idx, false);
  });

  // 右键 = 在播放头处切开这一段
  b.addEventListener("contextmenu", function (ev) {
    ev.preventDefault();
    if (locked) {
      var msg = "「" + clipLabel + "」旁白锁定，不能切割——" +
                "请先删除该场景旁白或改用无旁白场景";
      log(msg, "err");
      notice(msg, "warn");
      return;
    }
    selectScene(idx, false);
    splitScene(idx, lastTime);
  });

  /* ---------- 1. 片段主体拖动（水平重排 / 自由平移 / 跨轨投放） ---------- */
  b.addEventListener("pointerdown", function (e) {
    if (e.button !== 0) return;
    if (e.target.closest(".trim") || e.target.closest(".cmt-badge")) return;
    e.stopPropagation();
    if (tlRangeMode) { startRangeDrag(e); return; }
    if (e.altKey || e.shiftKey || e.metaKey || e.ctrlKey) {
      e.preventDefault();
      var nextSel = new Set(tlSelected.size ? tlSelected : [selIdx]);
      if (e.altKey) nextSel.delete(idx); else nextSel.add(idx);
      selectScenes(Array.from(nextSel), nextSel.has(idx) ? idx : selIdx, false);
      return;
    }

    var pid = e.pointerId;
    var px0 = e.clientX, py0 = e.clientY;
    var scEl = $("tl-scroll");
    var scroll0 = scEl ? scEl.scrollLeft : 0;
    var grabOffPx = e.clientX - b.getBoundingClientRect().left;
    var dragging = false;
    var cancelled = false;
    var dropLine = null;
    var ghost = null;
    var activeLane = null;
    var curTargetTrack = Number(tr);
    var curDropInfo = null;
    var curOverlayStart = s.start;
    var groupIndices = tlSelected.size > 1 && tlSelected.has(idx)
      ? Array.from(tlSelected).sort(function (a, b2) { return a - b2; }) : null;
    var groupEls = [];
    if (groupIndices) {
      var groupTrack = Number(tr);
      var groupKind = null;
      var groupUniform = groupIndices.every(function (i) {
        var sp = (state.spec.scenes || [])[i] || {};
        var kind = sp.start !== undefined ? "positioned" : "sequential";
        if (groupKind === null) groupKind = kind;
        return Number(sp.track || 0) === groupTrack && kind === groupKind;
      });
      if (!groupUniform) groupIndices = null;
      else {
        groupEls = groupIndices.map(function (i) {
          return lane.querySelector('.clip.scene[data-idx="' + i + '"]');
        }).filter(Boolean);
      }
    }

    // 主轨显式 start 的单片段：同轨拖拽是自由时间移动（保留空隙），不走顺序重排。
    var mainFreeDrag = !groupIndices && Number(tr) === 0 && spec.start !== undefined;

    if (b.setPointerCapture && pid !== undefined) {
      try { b.setPointerCapture(pid); } catch { /* ignore */ }
    }

    function clearVisualTargets() {
      if (dropLine) { dropLine.remove(); dropLine = null; }
      if (ghost) { ghost.remove(); ghost = null; }
      document.querySelectorAll(".tl-row.drop-target").forEach(function (r) {
        r.classList.remove("drop-target");
      });
    }

    function evaluatePointer(e2) {
      var dx = e2.clientX - px0;
      var dy = e2.clientY - py0;
      var dScroll = scEl ? (scEl.scrollLeft - scroll0) : 0;
      if (!dragging && Math.hypot(dx, dy) < 5) return;
      if (!dragging) {
        dragging = true;
        b.classList.add("dragging");
        if (groupEls.length) groupEls.forEach(function (el) { el.classList.add("dragging"); });
        dragShield(true);
      }
      if (groupEls.length) {
        groupEls.forEach(function (el) {
          el.style.transform = "translate3d(" + (dx + dScroll) + "px, " + dy + "px, 0)";
        });
      } else {
        b.style.transform = "translate3d(" + (dx + dScroll) + "px, " + dy + "px, 0)";
      }

      var over = document.elementFromPoint(e2.clientX, e2.clientY);
      var lane2 = over && over.closest ? over.closest(".tl-lane[data-kind='scene']") : null;
      var zone = over && over.closest ? over.closest(".tl-lane[data-newtrack='1']") : null;
      if (!lane2 && !zone) {
        // 向下拖过最后一条场景轨（进入字幕/音频区）→ 新轨道插入位，对齐 "+ New track"
        var lastBottom = -Infinity;
        document.querySelectorAll(".tl-lane[data-kind='scene']").forEach(function (el) {
          lastBottom = Math.max(lastBottom, el.getBoundingClientRect().bottom);
        });
        var z = document.querySelector(".tl-lane[data-newtrack='1']");
        if (z && e2.clientY > lastBottom) zone = z;
      }
      var newTrack = null;
      if (zone) { newTrack = maxSceneTrack() + 1; lane2 = zone; }
      if (!lane2) lane2 = activeLane || lane;
      activeLane = lane2;
      var t2 = newTrack != null ? newTrack
        : (lane2 && lane2.dataset.track !== undefined ? Number(lane2.dataset.track) : Number(tr));
      curTargetTrack = t2;

      clearVisualTargets();
      if (lane2 && lane2.parentNode) lane2.parentNode.classList.add("drop-target");

      var laneRect = lane2.getBoundingClientRect();
      var cursorT = (e2.clientX - laneRect.left) / tlPPS;
      if (t2 === 0 && !mainFreeDrag) {
        showSnapGuide(null, null);
        curDropInfo = groupIndices
          ? dropInfoTrack0Group(cursorT, groupIndices)
          : dropInfoTrack0(cursorT, idx);
        dropLine = mk("div", "drop-line");
        dropLine.style.left = curDropInfo.lineX + "px";
        lane2.appendChild(dropLine);
        showDragHud(e2.clientX, laneRect.top,
          (groupIndices ? "组移动 " + groupIndices.length + " 个 · " : "主轨 · ") +
          "移至第 " + curDropInfo.ord + " 位 (" + s.dur.toFixed(2) + "s)");
      } else {
        var rawStart = Math.max(0, (e2.clientX - laneRect.left - grabOffPx) / tlPPS);
        var res = e2.altKey
          ? { start: rawStart, snapTime: null, snapType: null }
          : snapRangeDetail(rawStart, s.dur, idx);
        curOverlayStart = res.start;
        ghost = mk("div", "clip-ghost");
        ghost.style.left = (res.start * tlPPS) + "px";
        ghost.style.width = Math.max(14, s.dur * tlPPS) + "px";
        lane2.appendChild(ghost);
        showSnapGuide(res.snapTime, res.snapType);
        showDragHud(e2.clientX, laneRect.top,
          (groupIndices ? "组移动 " + groupIndices.length + " 个 · "
            : (mainFreeDrag && t2 === 0) ? "主轨 · "
            : (newTrack != null ? "新叠加轨 " : "叠加轨 ") + t2 + " · ") +
          "@" + res.start.toFixed(2) + "s" +
          (res.snapType === "playhead" ? " [吸附播放头]" : res.snapType === "edge" ? " [吸附边]" : ""));
      }
    }

    var scroller = makeAutoScroller(evaluatePointer);

    function onKey(kev) {
      if (kev.key === "Escape") {
        kev.preventDefault();
        cancelled = true;
        cleanup();
      }
    }

    function cleanup() {
      scroller.stop();
      window.removeEventListener("pointermove", mv);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", cancel);
      window.removeEventListener("keydown", onKey, true);
      b.classList.remove("dragging");
      b.style.transform = "";
      groupEls.forEach(function (el) {
        el.classList.remove("dragging");
        el.style.transform = "";
      });
      clearVisualTargets();
      hideDragOverlays();
    }

    function mv(e2) {
      if (pid !== undefined && e2.pointerId !== undefined && e2.pointerId !== pid) return;
      evaluatePointer(e2);
      if (dragging) scroller.update(e2);
    }

    function cancel(e2) {
      if (pid !== undefined && e2.pointerId !== undefined && e2.pointerId !== pid) return;
      cancelled = true;
      cleanup();
    }

    function up(e2) {
      if (pid !== undefined && e2.pointerId !== undefined && e2.pointerId !== pid) return;
      var wasDragging = dragging;
      cleanup();
      if (cancelled) return;
      if (!wasDragging) {
        if (selIdx !== idx) selectScene(idx, false);
        return;
      }
      if (curTargetTrack === 0) {
        if (mainFreeDrag) moveClipToTrack(idx, 0, curOverlayStart);
        else if (curDropInfo) {
          if (groupIndices) reorderGroupTo(groupIndices, curDropInfo.target, idx);
          else reorderTo(idx, curDropInfo.target);
        }
      } else if (groupIndices) {
        moveGroupToTrack(groupIndices, curTargetTrack, curOverlayStart - s.start);
      } else {
        moveClipToTrack(idx, curTargetTrack, curOverlayStart);
      }
    }

    window.addEventListener("pointermove", mv);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", cancel);
    window.addEventListener("keydown", onKey, true);
  });

  /* ---------- 2. 左右双缘裁剪（左缘调整起点/入点 · 右缘自由延长并波纹推开后续） ---------- */
  if (!locked) {
    var trimL = mk("div", "trim left");
    trimL.title = "拖左缘裁剪起点" + (spec.video ? "（同步顺延视频入点）" : "");
    var trimR = mk("div", "trim right");
    trimR.title = "拖右缘裁剪或延长时长（Alt 临时关闭吸附 · Esc 取消）";

    // 2a. 右缘裁剪：突破原 total - s.start 封顶，顺序主轨实时波纹平移后续片段
    trimR.addEventListener("pointerdown", function (e) {
      if (e.button !== 0) return;
      e.stopPropagation();
      e.preventDefault();

      var pid = e.pointerId;
      var px0 = e.clientX;
      var scEl = $("tl-scroll");
      var scroll0 = scEl ? scEl.scrollLeft : 0;
      var d0 = s.dur;
      var curDur = d0;
      var cancelled = false;
      var isSeq = ((Number(spec.track) || 0) === 0 && spec.start === undefined);
      var durLabel = b.querySelector(".dur");
      var gridEl = $("tl-grid");
      var rulerEl = gridEl ? gridEl.querySelector(".tl-ruler") : null;
      var laneEls = gridEl ? Array.from(gridEl.querySelectorAll(".tl-lane")) : [];
      var downstream = [];
      if (isSeq) {
        lane.querySelectorAll('.clip.scene[data-seq="1"]').forEach(function (el) {
          if (Number(el.dataset.idx) > idx) downstream.push(el);
        });
      }

      trimR.classList.add("active");
      dragShield(true);
      if (trimR.setPointerCapture && pid !== undefined) {
        try { trimR.setPointerCapture(pid); } catch { /* ignore */ }
      }

      function evalRight(e2) {
        var dScroll = scEl ? (scEl.scrollLeft - scroll0) : 0;
        var rawDur = Math.max(0.3, Math.min(300, d0 + (e2.clientX - px0 + dScroll) / tlPPS));
        var endCandidate = s.start + rawDur;
        var res = e2.altKey
          ? { time: endCandidate, snapped: false, type: null }
          : snapDetail(endCandidate, idx, s.start + 300);
        curDur = Math.max(0.3, res.time - s.start);
        var dd = curDur - d0;

        b.style.width = Math.max(14, curDur * tlPPS) + "px";
        if (durLabel) durLabel.textContent = curDur.toFixed(2) + "s";

        if (isSeq) {
          downstream.forEach(function (el) {
            el.style.transform = "translateX(" + (dd * tlPPS) + "px)";
          });
          var expTotal = Math.max(total, total + dd);
          var expCw = timelineLaneWidth(expTotal);
          if (gridEl) gridEl.style.width = (HEAD_W + expCw) + "px";
          if (rulerEl) rulerEl.style.width = expCw + "px";
          laneEls.forEach(function (ln) { ln.style.width = expCw + "px"; });
        }

        showSnapGuide(res.snapped ? s.start + curDur : null, res.type);
        var deltaSign = dd >= 0 ? "+" : "";
        var bRect = b.getBoundingClientRect();
        showDragHud(bRect.right, bRect.top,
          curDur.toFixed(2) + "s (" + deltaSign + dd.toFixed(2) + "s)" +
          (res.snapped ? (res.type === "playhead" ? " [播放头]" : " [对齐]") : ""));
      }

      var scroller = makeAutoScroller(evalRight, true);

      function restore() {
        b.style.width = w + "px";
        if (durLabel) durLabel.textContent = d0.toFixed(2) + "s";
        downstream.forEach(function (el) { el.style.transform = ""; });
        var baseCw = timelineLaneWidth(total);
        if (gridEl) gridEl.style.width = (HEAD_W + baseCw) + "px";
        if (rulerEl) rulerEl.style.width = baseCw + "px";
        laneEls.forEach(function (ln) { ln.style.width = baseCw + "px"; });
      }

      function onKey(kev) {
        if (kev.key === "Escape") {
          kev.preventDefault();
          cancelled = true;
          restore();
          cleanup();
        }
      }

      function cleanup() {
        scroller.stop();
        trimR.classList.remove("active");
        hideDragOverlays();
        window.removeEventListener("pointermove", mv);
        window.removeEventListener("pointerup", up);
        window.removeEventListener("pointercancel", cancel);
        window.removeEventListener("keydown", onKey, true);
      }

      function mv(e2) {
        if (pid !== undefined && e2.pointerId !== undefined && e2.pointerId !== pid) return;
        evalRight(e2);
        scroller.update(e2);
      }

      function cancel(e2) {
        if (pid !== undefined && e2.pointerId !== undefined && e2.pointerId !== pid) return;
        cancelled = true;
        restore();
        cleanup();
      }

      function up(e2) {
        if (pid !== undefined && e2.pointerId !== undefined && e2.pointerId !== pid) return;
        cleanup();
        if (cancelled) return;
        if (Math.abs(curDur - d0) > 0.03) {
          trimCommit(idx, curDur);
        } else {
          restore();
        }
      }

      window.addEventListener("pointermove", mv);
      window.addEventListener("pointerup", up);
      window.addEventListener("pointercancel", cancel);
      window.addEventListener("keydown", onKey, true);
    });

    // 2b. 左缘裁剪：叠加轨调整 start + duration（并顺延 video_from）；顺序主轨裁剪入点与时长
    trimL.addEventListener("pointerdown", function (e) {
      if (e.button !== 0) return;
      e.stopPropagation();
      e.preventDefault();

      var pid = e.pointerId;
      var px0 = e.clientX;
      var scEl = $("tl-scroll");
      var scroll0 = scEl ? scEl.scrollLeft : 0;
      var origStart = s.start;
      var d0 = s.dur;
      var origEnd = origStart + d0;
      var origVideoFrom = spec.video
        ? (Number(spec.video_from) ||
           (typeof spec.video === "object" ? Number(spec.video.from) || 0 : 0))
        : 0;
      var isPositioned = spec.start !== undefined || (Number(spec.track) || 0) !== 0;
      var minStart = isPositioned
        ? (spec.video ? Math.max(0, origStart - origVideoFrom) : 0)
        : origStart;
      var maxStart = origEnd - 0.3;

      var curStart = origStart;
      var curDur = d0;
      var curDelta = 0;
      var cancelled = false;
      var durLabel = b.querySelector(".dur");

      trimL.classList.add("active");
      dragShield(true);
      if (trimL.setPointerCapture && pid !== undefined) {
        try { trimL.setPointerCapture(pid); } catch { /* ignore */ }
      }

      function evalLeft(e2) {
        var dScroll = scEl ? (scEl.scrollLeft - scroll0) : 0;
        var rawStart = Math.max(minStart, Math.min(maxStart, origStart + (e2.clientX - px0 + dScroll) / tlPPS));
        if (!isPositioned) rawStart = Math.max(origStart, rawStart);
        var res = e2.altKey
          ? { time: rawStart, snapped: false, type: null }
          : snapDetail(rawStart, idx, maxStart);
        var snapped = Math.max(minStart, Math.min(maxStart, res.time));
        if (!isPositioned) snapped = Math.max(origStart, snapped);
        curStart = snapped;
        curDelta = curStart - origStart;
        curDur = Math.max(0.3, origEnd - curStart);

        b.style.left = ((isPositioned ? curStart : origStart) * tlPPS) + "px";
        b.style.width = Math.max(14, curDur * tlPPS) + "px";
        if (durLabel) durLabel.textContent = curDur.toFixed(2) + "s";

        showSnapGuide(res.snapped && curStart >= 0 ? curStart : null, res.type);
        var bRect = b.getBoundingClientRect();
        var note = isPositioned
          ? "@" + curStart.toFixed(2) + "s · " + curDur.toFixed(2) + "s"
          : "时长 " + curDur.toFixed(2) + "s" +
            (spec.video ? " · 入点 " + Math.max(0, origVideoFrom + curDelta).toFixed(2) + "s" : "");
        showDragHud(bRect.left, bRect.top, note);
      }

      var scroller = makeAutoScroller(evalLeft);

      function restore() {
        b.style.left = (origStart * tlPPS) + "px";
        b.style.width = w + "px";
        if (durLabel) durLabel.textContent = d0.toFixed(2) + "s";
      }

      function onKey(kev) {
        if (kev.key === "Escape") {
          kev.preventDefault();
          cancelled = true;
          restore();
          cleanup();
        }
      }

      function cleanup() {
        scroller.stop();
        trimL.classList.remove("active");
        hideDragOverlays();
        window.removeEventListener("pointermove", mv);
        window.removeEventListener("pointerup", up);
        window.removeEventListener("pointercancel", cancel);
        window.removeEventListener("keydown", onKey, true);
      }

      function mv(e2) {
        if (pid !== undefined && e2.pointerId !== undefined && e2.pointerId !== pid) return;
        evalLeft(e2);
        scroller.update(e2);
      }

      function cancel(e2) {
        if (pid !== undefined && e2.pointerId !== undefined && e2.pointerId !== pid) return;
        cancelled = true;
        restore();
        cleanup();
      }

      function up(e2) {
        if (pid !== undefined && e2.pointerId !== undefined && e2.pointerId !== pid) return;
        cleanup();
        if (cancelled) return;
        if (Math.abs(curDur - d0) > 0.03) {
          trimLeftCommit(idx, {
            newDur: curDur,
            newStart: isPositioned ? curStart : undefined,
            newVideoFrom: spec.video ? Math.max(0, origVideoFrom + curDelta) : undefined
          });
        } else {
          restore();
        }
      }

      window.addEventListener("pointermove", mv);
      window.addEventListener("pointerup", up);
      window.addEventListener("pointercancel", cancel);
      window.addEventListener("keydown", onKey, true);
    });

    b.appendChild(trimL);
    b.appendChild(trimR);
  }

  // 评论角标：该镜留过评论即显示，点击直达 Inspector 评论编辑区
  if (spec.comment) {
    var cmt = mk("div", "cmt-badge", "💬");
    cmt.title = "评论：" + spec.comment.slice(0, 80);
    cmt.addEventListener("click", function (e) {
      e.stopPropagation();
      selectScene(idx, false);
      var ta = $("insp-comment");
      if (ta) {
        ta.scrollIntoView({ block: "center" });
        ta.focus({ preventScroll: true });
      }
    });
    b.appendChild(cmt);
  }
  lane.appendChild(b);
}

export function trackHead(td, sub, val) {
  var h = mk("div", "tl-head",
    '<div class="h-name"><span class="eye" title="显示 / 隐藏轨道">●</span>' +
    '<span class="dis">▾</span><span>' + td.name + "</span>" +
    (val ? '<span class="h-val">' + val + "</span>" : "") + "</div>" +
    '<div class="h-sub">' + sub + "</div>");
  h.querySelector(".eye").onclick = function (e) {
    e.stopPropagation();
    var row = h.parentNode, off = row.classList.toggle("off");
    this.textContent = off ? "○" : "●";
  };
  return h;
}

/* 缩放 UI 回写：滑杆与百分比标签是同一状态（tlPPS / tlFitPPS）的两个视图，
   统一在一处同步；滑杆正被拖动时不回写滑杆，避免与用户手势打架。 */
function syncZoomUI() {
  var pct = Math.round(tlPPS / (tlFitPPS || tlPPS) * 100);
  $("tl-zoom-label").textContent = pct + "%";
  var sl = $("tl-zoom-slider");
  if (sl && document.activeElement !== sl) {
    sl.value = String(Math.max(10, Math.min(1000, pct)));
  }
}

/* 以指针位置为锚点缩放时间轴（未传入 clientX 时退回视口中点） */
export function zoomTimeline(factor, clientX) {
  var sc = $("tl-scroll");
  var rect = sc.getBoundingClientRect();
  var vpX = (typeof clientX === "number" && isFinite(clientX))
    ? Math.max(HEAD_W, clientX - rect.left)
    : sc.clientWidth / 2;
  var anchor = Math.max(0, (sc.scrollLeft + vpX - HEAD_W) / tlPPS);
  tlPPS = Math.max(12, Math.min(600, tlPPS * factor));
  renderTimeline();
  sc.scrollLeft = Math.max(0, HEAD_W + anchor * tlPPS - vpX);
  syncZoomUI();
}

export function renderTimeline() {
  tlSelected = new Set(Array.from(tlSelected).filter(function (idx) {
    return Number.isInteger(idx) && idx >= 0 && idx < state.spec.scenes.length;
  }));
  if (selIdx >= 0 && !tlSelected.has(selIdx)) tlSelected = new Set([selIdx]);
  var total = Math.max(state.duration, 0.1);
  if (!tlFitted) {
    var view = Math.max(240, $("timeline").clientWidth - HEAD_W - 16 - TL_TAIL);
    tlFitPPS = view / total;
    tlPPS = Math.max(12, Math.min(600, tlFitPPS));
    tlFitted = true;
  }
  var cw = timelineLaneWidth(total);
  var grid = $("tl-grid");
  grid.style.width = (HEAD_W + cw) + "px";
  grid.replaceChildren();
  lastTcHtml = lastLabel = lastBadge = lastTlTc = "";
  syncZoomUI();

  /* 标尺：主刻度间隔随缩放自适应，次刻度取 1/5。 */
  var rulerRow = mk("div", "tl-row ruler-row");
  rulerRow.appendChild(mk("div", "tl-head",
    '<div class="h-name"><span class="dis">▾</span><span>时间码</span></div>' +
    '<div class="h-sub">' + fps() + " fps · " + total.toFixed(2) + "s</div>"));
  var ruler = mk("div", "tl-lane tl-ruler");
  ruler.style.width = cw + "px";
  var STEPS = [0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120];
  var step = STEPS[STEPS.length - 1];
  for (var i = 0; i < STEPS.length; i++) {
    if (STEPS[i] * tlPPS >= 78) { step = STEPS[i]; break; }
  }
  var minor = step / 5;
  var rulerEnd = cw / tlPPS;
  for (var k = 0; k * minor <= rulerEnd + 1e-6; k++) {
    var x = k * minor, major = (k % 5 === 0);
    var beyond = x > total + 1e-6;
    var tk = mk("div", (major ? "major" : "minor") + (beyond ? " beyond" : ""));
    tk.style.left = (x * tlPPS) + "px";
    if (major) tk.textContent = fmtTime(x);
    ruler.appendChild(tk);
  }
  rulerRow.appendChild(ruler);
  grid.appendChild(rulerRow);

  TRACKS.forEach(function (td, ri) {
    if (td.kind === "scene") {
      var vTracks = {};
      state.scenes.forEach(function (s, idx) {
        var tr = Number(((state.spec.scenes || [])[idx] || {}).track) || 0;
        (vTracks[tr] = vTracks[tr] || []).push(idx);
      });
      if (tlDropTrack != null) vTracks[tlDropTrack] = vTracks[tlDropTrack] || [];
      var overlaps = timelineOverlaps(state.spec, state.scenes);
      var vKeys = Object.keys(vTracks).sort(function (a, b) { return Number(a) - Number(b); });
      vKeys.forEach(function (tr, vi) {
        var row2 = mk("div", "tl-row v-scene" + (vi % 2 ? " alt" : "") +
                      (tr !== "0" ? " overlay-row" : ""));
        row2.dataset.kind = "scene";
        row2.dataset.track = tr;
        row2.appendChild(trackHead(
          { kind: "scene",
            name: tr === "0" ? "场景 / 视频" : "叠加轨 " + tr,
            row: "v-scene" },
          vTracks[tr].length + " 片段 · " + state.width + "×" + state.height, ""));
        var lane = mk("div", "tl-lane");
        lane.style.width = cw + "px";
        lane.dataset.kind = "scene";
        lane.dataset.track = tr;
        row2.appendChild(lane);
        grid.appendChild(row2);
        if (!vTracks[tr].length) {
          lane.appendChild(mk("div", "lane-hint",
            "拖片段到此轨自由放置时间（叠加层），或从「对话」追加场景"));
        }
        vTracks[tr].forEach(function (idx) {
          buildSceneClip(idx, lane, tr);
        });
        var ordered = vTracks[tr].slice().sort(function (a, b) {
          return (state.scenes[a].start || 0) - (state.scenes[b].start || 0);
        });
        ordered.forEach(function (idx, i) {
          var clip = lane.querySelector('.clip.scene[data-idx="' + idx + '"]');
          var meta = state.scenes[idx];
          if (!clip || !meta) return;
          var prev = i > 0 ? state.scenes[ordered[i - 1]] : null;
          var next = i + 1 < ordered.length ? state.scenes[ordered[i + 1]] : null;
          if (prev && Math.abs(meta.start - (prev.start + prev.dur)) < 0.02) {
            clip.classList.add("joined-left");
          }
          if (next && Math.abs(next.start - (meta.start + meta.dur)) < 0.02) {
            clip.classList.add("joined-right");
          }
        });
        overlaps.forEach(function (ov) {
          var fromTrack = Number(((state.spec.scenes || [])[ov.from] || {}).track) || 0;
          if (fromTrack !== Number(tr)) return;
          var band = mk("div", "tl-overlap");
          band.dataset.from = String(ov.from);
          band.dataset.to = String(ov.to);
          band.style.left = (ov.start * tlPPS) + "px";
          band.style.width = Math.max(3, ov.dur * tlPPS) + "px";
          band.title = "重叠转场 · " + ov.type + " · " + ov.dur.toFixed(2) + "s";
          band.appendChild(mk("span", "fx-badge", "特效 · " + ov.dur.toFixed(2) + "s"));
          lane.appendChild(band);
        });
        // 轨尾「+」：仅每条轨道最后一个场景之后一个，点击在该轨末尾追加场景。
        var lastIdx = ordered.length ? ordered[ordered.length - 1] : -1;
        var endSec = lastIdx >= 0
          ? (state.scenes[lastIdx].start || 0) + (state.scenes[lastIdx].dur || 0) : 0;
        var addEnd = mk("button", "tl-add-end", "+");
        addEnd.type = "button";
        addEnd.dataset.track = tr;
        addEnd.dataset.idx = String(lastIdx);
        addEnd.style.left = (endSec * tlPPS + 4) + "px";
        addEnd.title = !vTracks[tr].length
          ? "在叠加轨 " + tr + " 新增首个场景"
          : (tr === "0" ? "在主轨末尾新增场景" : "在叠加轨 " + tr + " 末尾新增场景");
        addEnd.setAttribute("aria-label", addEnd.title);
        addEnd.addEventListener("click", function (e) {
          e.stopPropagation();
          addSceneAfter(lastIdx, "text", Number(tr));
        });
        lane.appendChild(addEnd);
      });
      // 新轨道插入区（对齐 "+ New track"）：场景轨末尾、字幕/音频之前。
      // 向下拖片段到此（或越过场景轨末尾）即创建新叠加轨，字幕/音频行随之下移。
      var zoneTr = maxSceneTrack() + 1;
      var zoneRow = mk("div", "tl-row v-scene new-track-row");
      zoneRow.dataset.kind = "newtrack";
      zoneRow.appendChild(mk("div", "tl-head",
        '<div class="h-name"><span class="dis">＋</span><span>新轨道</span></div>' +
        '<div class="h-sub">拖片段到此创建叠加轨 ' + zoneTr + "</div>"));
      var zoneLane = mk("div", "tl-lane new-track-lane");
      zoneLane.style.width = cw + "px";
      zoneLane.dataset.kind = "newtrack";
      zoneLane.dataset.newtrack = "1";
      zoneLane.appendChild(mk("div", "lane-hint",
        "＋ 拖片段到此创建新叠加轨（字幕 / 音频自动下移）"));
      zoneRow.appendChild(zoneLane);
      grid.appendChild(zoneRow);
      return;
    }

    var row = mk("div", "tl-row " + td.row + (ri % 2 ? " alt" : ""));
    row.dataset.kind = td.kind;
    var audio = td.kind === "narration" || td.kind === "sfx" || td.kind === "bgm";
    var clips = audio ? state.audios.filter(function (a) {
      return a.kind === td.kind;
    }) : [];
    var sub = td.kind === "caption" ? capTrackSub()
      : clips.length + " 片段 · " + (td.kind === "narration" ? "voice/" : "assets/");
    row.appendChild(trackHead(td, sub, td.kind === "narration" ? "1.00" : ""));
    var lane = mk("div", "tl-lane");
    lane.style.width = cw + "px";
    lane.dataset.kind = td.kind;
    row.appendChild(lane);
    grid.appendChild(row);

    if (td.kind === "caption") {
      var segs = capSegments();
      if (segs.length) {
        segs.forEach(function (seg) {
          var a = Math.max(0, Number(seg.start) || 0);
          var z = Math.max(a + 0.05, Number(seg.end) || a + 0.05);
          var b = mk("div", "clip caption locked" +
                     (capSelected === seg ? " sel" : ""));
          b.style.left = (a * tlPPS) + "px";
          b.style.width = Math.max(10, (z - a) * tlPPS) + "px";
          b.appendChild(document.createTextNode(String(seg.text).slice(0, 90)));
          b.title = fmtTime(a) + " – " + fmtTime(z) + " · " + seg.text +
                    " · 点选后 × 或 Delete 删除";
          b.onclick = function () {
            capSelected = seg;
            lane.querySelectorAll(".clip.caption.sel").forEach(function (x) {
              x.classList.remove("sel");
            });
            b.classList.add("sel");
            seekTo(a + 0.01);
          };
          var del = mk("span", "cap-del", "×");
          del.title = "删除此字幕段";
          del.onclick = function (ev) {
            ev.stopPropagation();
            deleteCaptionSegment(seg);
          };
          b.appendChild(del);
          lane.appendChild(b);
        });
      } else {
        var texts = sceneTexts();
        (state.spec.scenes || []).forEach(function (spec, idx) {
          var s = state.scenes[idx];
          if (!s) return;
          var text = texts[idx];
          if (!text) return;
          var b2 = mk("div", "clip caption locked");
          b2.style.left = (s.start * tlPPS) + "px";
          b2.style.width = Math.max(16, s.dur * tlPPS) + "px";
          b2.textContent = String(text).slice(0, 90);
          b2.title = "字幕 / 场景文本（spec）";
          b2.onclick = function () { seekTo(s.start + 0.01); };
          lane.appendChild(b2);
        });
      }
    } else {
      clips.forEach(function (a) {
        var w = Math.max(14, Math.min(a.dur || total, total) * tlPPS);
        var b = mk("div", "clip audio locked" + (td.kind === "narration" ? "" : " slim"));
        b.style.left = (a.start * tlPPS) + "px";
        b.style.width = w + "px";
        var nm = a.src.split("/").pop();
        var wh = td.kind === "narration" ? 32 : 26;
        b.innerHTML = '<div class="cap">' + nm +
          '<span class="dur">v' + a.vol.toFixed(1) + "</span></div>" +
          '<div class="wave">' + waveSVG(hashSeed(a.src), w, wh,
            td.kind === "narration") + "</div>";
        b.title = a.src + " · " + (a.dur || 0).toFixed(2) + "s";
        b.onclick = function () { seekTo(a.start + 0.01); };
        lane.appendChild(b);
        loadWaveForClip(b.querySelector(".wave"), a.src, w, wh,
                        td.kind === "narration", a.media_start || 0, a.dur || 0);
      });
    }
  });

  var endLine = mk("div", "tl-end-line");
  endLine.style.left = (HEAD_W + total * tlPPS) + "px";
  endLine.title = "当前合成结束位置 · " + total.toFixed(2) + "s";
  grid.appendChild(endLine);

  var ph = mk("div", "", '<span class="ph-tc"></span>');
  ph.id = "playhead";
  grid.appendChild(ph);

  ensureRangeOverlay();
  applyRangeGeom();
  syncRangeUI();
  if (!playing) phVisual = lastTime;
  updatePlayhead(phVisual, total);
  if (playing) startPhAnim(phVisual);
}

/* ---------------- 框选工具：4px 阈值后按片段矩形交叠选择 ---------------- */
(function () {
  $("timeline").addEventListener("pointerdown", function (ev) {
    if (!tlMarqueeMode || ev.button !== 0) return;
    if (ev.target.closest(".tl-head") || ev.target.closest(".trim") ||
        ev.target.closest(".tl-ih") || ev.target.closest(".tl-add-end")) return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
    var pid = ev.pointerId;
    var tl = $("timeline");
    if (tl.setPointerCapture && pid !== undefined) {
      try { tl.setPointerCapture(pid); } catch { /* ignore */ }
    }
    var additive = ev.shiftKey || ev.metaKey || ev.ctrlKey;
    var subtract = ev.altKey;
    var base = additive || subtract ? new Set(tlSelected) : new Set();
    var box = mk("div", "tl-marquee");
    box.style.display = "none";
    document.body.appendChild(box);
    var x0 = ev.clientX, y0 = ev.clientY, moved = false;
    var targetClip = ev.target.closest(".clip.scene");
    var primary = selIdx;
    document.body.classList.add("tl-dragging");

    function preview(x1, y1) {
      var left = Math.min(x0, x1), top = Math.min(y0, y1);
      var right = Math.max(x0, x1), bottom = Math.max(y0, y1);
      box.style.display = "block";
      box.style.left = left + "px";
      box.style.top = top + "px";
      box.style.width = (right - left) + "px";
      box.style.height = (bottom - top) + "px";
      var next = new Set(base);
      document.querySelectorAll(".tl-lane .clip.scene").forEach(function (clip) {
        var r = clip.getBoundingClientRect();
        var hit = r.left < right && r.right > left && r.top < bottom && r.bottom > top;
        var idx = Number(clip.dataset.idx);
        if (hit && !subtract) next.add(idx);
        else if (hit && subtract) next.delete(idx);
      });
      tlSelected = next;
      if (!next.has(primary)) primary = next.size ? Array.from(next)[0] : -1;
      document.querySelectorAll(".tl-lane .clip.scene").forEach(function (clip) {
        clip.classList.toggle("sel", next.has(Number(clip.dataset.idx)));
      });
    }
    function cleanup() {
      box.remove();
      document.body.classList.remove("tl-dragging");
      window.removeEventListener("pointermove", mv);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", cancel);
    }
    function mv(e2) {
      if (pid !== undefined && e2.pointerId !== undefined && e2.pointerId !== pid) return;
      if (!moved && Math.hypot(e2.clientX - x0, e2.clientY - y0) < 4) return;
      moved = true;
      preview(e2.clientX, e2.clientY);
    }
    function up(e2) {
      if (pid !== undefined && e2.pointerId !== undefined && e2.pointerId !== pid) return;
      cleanup();
      if (moved) {
        selectScenes(Array.from(tlSelected), primary, false);
        return;
      }
      if (targetClip) {
        var idx = Number(targetClip.dataset.idx);
        var next = additive || subtract ? new Set(tlSelected) : new Set();
        if (subtract) next.delete(idx); else next.add(idx);
        selectScenes(Array.from(next), next.has(idx) ? idx : selIdx, false);
      } else {
        selectScenes([], -1, false);
      }
    }
    function cancel(e2) {
      if (pid !== undefined && e2.pointerId !== undefined && e2.pointerId !== pid) return;
      cleanup();
      tlSelected = base;
      primary = base.size ? Array.from(base)[0] : -1;
      selectScenes(Array.from(base), primary, false);
    }
    window.addEventListener("pointermove", mv);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", cancel);
  }, true);
})();

/* ---------------- 全局标尺 / 空白区 Scrub 与滚轮居中缩放 ---------------- */
(function () {
  function scrubAt(ev) {
    var rect = $("tl-grid").getBoundingClientRect();
    var total = Math.max(state.duration, 0.1);
    var t = Math.max(0, Math.min(total, (ev.clientX - rect.left - HEAD_W) / tlPPS));
    var val = ev.altKey
      ? Math.round(t * fps()) / fps()
      : (tlSnap ? snapTime(t) : Math.round(t * fps()) / fps());
    seekTo(val);
  }

  $("timeline").addEventListener("pointerdown", function (ev) {
    if (ev.button !== 0) return;
    if (ev.target.closest(".tl-head") || ev.target.closest(".tl-ih") ||
        ev.target.closest(".tl-add-end")) return;
    var onClip = ev.target.closest(".clip");
    var onTrim = ev.target.closest(".trim");
    if (!onTrim && !onClip && (tlRangeMode || ev.shiftKey)) {
      startRangeDrag(ev);
      return;
    }
    // 允许直接拖标尺、#playhead 顶盖、或非场景空白轨道，不抢场景 clip 的拖动
    if (onClip && !ev.target.closest(".tl-ruler") && ev.target.id !== "playhead") return;

    var pid = ev.pointerId;
    var tl = $("timeline");
    dragShield(true);
    if (tl && tl.setPointerCapture && pid !== undefined) {
      try { tl.setPointerCapture(pid); } catch { /* ignore */ }
    }
    scrubAt(ev);
    var scroller = makeAutoScroller(scrubAt);

    function mv(e2) {
      if (pid !== undefined && e2.pointerId !== undefined && e2.pointerId !== pid) return;
      scrubAt(e2);
      scroller.update(e2);
    }
    function up(e2) {
      if (pid !== undefined && e2.pointerId !== undefined && e2.pointerId !== pid) return;
      scroller.stop();
      dragShield(false);
      window.removeEventListener("pointermove", mv);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", up);
    }
    window.addEventListener("pointermove", mv);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", up);
  });

  $("timeline").addEventListener("wheel", function (ev) {
    if ((ev.shiftKey && ev.deltaY && !ev.deltaX) || Math.abs(ev.deltaX) > 0) {
      ev.preventDefault();
      if (tlFollow) {
        tlFollow = false;
        $("tl-follow").classList.remove("on");
        $("tl-follow").textContent = "跟随已暂停";
      }
      var sc = $("tl-scroll");
      if (sc) sc.scrollLeft += ev.deltaX || ev.deltaY;
    }
  }, { passive: false });

  var resizeRaf = 0;
  window.addEventListener("resize", function () {
    if (resizeRaf) return;
    resizeRaf = requestAnimationFrame(function () {
      resizeRaf = 0;
      if ($("timeline") && $("tl-grid") && state && state.spec) renderTimeline();
    });
  });
})();
