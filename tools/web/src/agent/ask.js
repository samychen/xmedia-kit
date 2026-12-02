import { pollJob } from "../panels/export.js";
import { refresh } from "../panels/status.js";
import { api } from "../shared/api-client.js";
import { log, $, escHtml } from "../shared/dom.js";
import { watch } from "../shared/store.js";
import { sceneTypeName } from "../shared/state.js";
import { openDigitalHumanCard } from "./digital-human.js";

let activeJobId = null;
let activeJobStart = 0;
let cancelling = false;
let drawBounds = null;
let ctxPinned = true;
let backendPickedByUser = false;
let historyLoaded = false;

// 贴底跟随: 仅当用户原本就滚动到接近底部时才自动下滚，
// 向上翻阅历史时不再被强制拉回
function stickToBottom(box) {
  if (!box) return;
  var gap = box.scrollHeight - box.scrollTop - box.clientHeight;
  if (gap < 120) box.scrollTop = box.scrollHeight;
}

export function askAdd(text, who, cls) {
  var box = $("ask-msgs"), el = document.createElement("div");
  el.className = "ask-msg " + who + (cls ? " " + cls : "");
  el.textContent = text;
  box.appendChild(el);
  stickToBottom(box);
  return el;
}

export function askModeLabel() {
  var m = state.agent || {};
  var b = $("ask-backend");
  var modeEl = $("ask-mode");
  if (!b || !modeEl) return;
  if (askBackend === "agent") {
    modeEl.textContent = m.llm ? ("API 智能体：" + (m.llm_model || "API")) :
                       (m.cli ? "本地智能体：" + m.cli :
                                "本地智能体（未检测到 CLI）");
    b.textContent = "→ 规则引擎";
  } else {
    var via = m.llm ? ("大模型 " + (m.llm_model || "API")) : "规则引擎";
    modeEl.textContent = m.cli ? via + " · 智能体可用" : via;
    b.textContent = "→ 智能体";
  }
  b.disabled = false;
  var cfgSt = $("ask-cfg-state");
  if (cfgSt) {
    cfgSt.textContent = m.llm
      ? ("已启用：" + (m.llm_model || "API"))
      : "未配置 API Key / 接口地址";
  }
}

export function askMarkBackendPicked() { backendPickedByUser = true; }

/* chat 常驻左栏「对话」面板：开 = 切到对话 tab；关 = 回场景 tab。 */
export function askOpen(on) {
  var tabs = { projects: "tab-projects", chat: "tab-chat",
               templates: "tab-templates",
               brand: "tab-brand" };
  var panels = { projects: "projects-panel", chat: "chat-panel",
                 templates: "templates-panel",
                 brand: "brand-panel" };
  var name = on ? "chat" : "projects";
  for (var k in tabs) {
    var t = $(tabs[k]);
    if (t) t.classList.toggle("active", k === name);
    var p = $(panels[k]);
    if (p) p.style.display = k === name ? "flex" : "none";
  }
  if (on) { askModeLabel(); $("ask-input").focus(); }
}

function renderCtxBar() {
  var bar = $("ask-ctx");
  if (!bar) return;
  bar.replaceChildren();
  var scenes = (state.spec && state.spec.scenes) || [];
  var items = [];
  if (ctxPinned && selIdx >= 0 && selIdx < scenes.length) {
    var sc = scenes[selIdx];
    var tm = Number(lastTime || 0).toFixed(1);
    items.push({
      label: "📌 第 " + (selIdx + 1) + " 镜（" + sceneTypeName(sc.type || "text") +
             "） · " + tm + "s",
      clear: function () { ctxPinned = false; renderCtxBar(); }
    });
  }
  if (drawBounds) {
    var b = drawBounds;
    items.push({
      label: "🎯 圈选画面 " + Math.round(b[0] * 100) + "%," +
             Math.round(b[1] * 100) + "%→" + Math.round(b[2] * 100) + "%," +
             Math.round(b[3] * 100) + "%",
      clear: function () { drawBounds = null; renderCtxBar(); }
    });
  }
  bar.classList.toggle("has", items.length > 0);
  items.forEach(function (it) {
    var chip = document.createElement("span");
    chip.className = "ask-ctx-chip";
    var txt = document.createElement("span");
    txt.textContent = it.label;
    var del = document.createElement("button");
    del.type = "button";
    del.textContent = "×";
    del.title = "取消附着";
    del.onclick = it.clear;
    chip.appendChild(txt);
    chip.appendChild(del);
    bar.appendChild(chip);
  });
}

export function askAttachDraw(bounds) {
  drawBounds = bounds;
  renderCtxBar();
  askOpen(true);
}

export function askContextSnapshot() {
  var scenes = (state.spec && state.spec.scenes) || [];
  var idx = (ctxPinned && selIdx >= 0 && selIdx < scenes.length) ? selIdx : -1;
  var ctx = { current_time: Number((lastTime || 0).toFixed(2)) };
  if (idx >= 0) ctx.scene_index = idx;
  if (drawBounds) ctx.draw_bounds = drawBounds;
  return ctx;
}

/* 极简 markdown → HTML（先转义再转标记，XSS 安全） */
function mdLite(text) {
  var s = escHtml(String(text || ""));
  s = s.replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  s = s.replace(/`([^`]+)`/g, '<code style="background:var(--panel);'
      + 'padding:0 4px;border-radius:3px">$1</code>');
  s = s.replace(/^- (.+)$/gm, "· $1");
  return s.replace(/\n/g, "<br>");
}

function fmtElapsed(ms) {
  var s = Math.max(0, Math.round((ms || 0) / 1000));
  if (s < 60) return s + "s";
  return Math.floor(s / 60) + "m " + (s % 60) + "s";
}

/* 执行轨迹（对齐 Qoder/HF 的 agent 流式）：运行头 + 可滚动的时间线步骤 +
   流式输出原文。生成结束后默认折叠，点运行头可展开回看整个过程。 */
var traceCollapsed = new WeakMap();   // el → 用户显式折叠状态
var traceScroll = new WeakMap();      // el → {top, atBottom}

function traceIsCollapsed(el, dflt) {
  return traceCollapsed.has(el) ? traceCollapsed.get(el) : dflt;
}

function captureTraceScroll(el) {
  var sc = el.querySelector(".ask-stream-scroll");
  if (!sc) return;
  traceScroll.set(el, {
    top: sc.scrollTop,
    atBottom: sc.scrollHeight - sc.scrollTop - sc.clientHeight < 24
  });
}

function renderStreamHead(el, opts, collapsed, scroll) {
  var head = document.createElement("div");
  head.className = "ask-stream-head" + (opts.streaming ? " live" : "");
  var dot = document.createElement("span");
  dot.className = "ask-stream-dot";
  head.appendChild(dot);
  var ttl = document.createElement("span");
  ttl.className = "ask-stream-title";
  ttl.textContent = opts.streaming
    ? (opts.cancelling ? "正在中止…" : "正在执行中") +
      (opts.elapsed != null ? " · " + fmtElapsed(opts.elapsed) : "")
    : "已完成" + (opts.elapsed != null ? " · " + fmtElapsed(opts.elapsed) : "") +
      (collapsed ? "（点击展开过程）" : "");
  head.appendChild(ttl);
  var chev = document.createElement("span");
  chev.className = "ask-stream-chev";
  chev.textContent = collapsed ? "▸" : "▾";
  head.appendChild(chev);
  head.onclick = function () {
    var next = !traceIsCollapsed(el, collapsed);
    traceCollapsed.set(el, next);
    if (scroll) scroll.style.display = next ? "none" : "";
    chev.textContent = next ? "▸" : "▾";
    if (!opts.streaming) {
      ttl.textContent = "已完成" +
        (opts.elapsed != null ? " · " + fmtElapsed(opts.elapsed) : "") +
        (next ? "（点击展开过程）" : "");
    }
  };
  el.appendChild(head);
}

function appendSteps(container, steps, tail) {
  if (!steps || !steps.length) return;
  var wrap = document.createElement("div");
  wrap.className = "ask-steps";
  steps.forEach(function (st, i) {
    var row = document.createElement("div");
    row.className = "ask-step " + (st.status || "done") +
        " k-" + (st.kind || "edit");
    var ic = document.createElement("span");
    ic.className = "ask-step-ic";
    var lb = document.createElement("span");
    lb.className = "ask-step-lb";
    lb.textContent = st.label || "";
    var tailEl = document.createElement("span");
    tailEl.className = "ask-step-tail";
    tailEl.textContent = st.status === "running" ? "进行中" : "";
    row.appendChild(ic);
    row.appendChild(lb);
    row.appendChild(tailEl);
    wrap.appendChild(row);
    if (st.status === "running" && tail && i === steps.length - 1) {
      var det = document.createElement("div");
      det.className = "ask-step-detail";
      det.textContent = String(tail).replace(/\s+/g, " ").trim();
      wrap.appendChild(det);
    }
  });
  container.appendChild(wrap);
}

/* 运行头 + 可滚动的过程区（步骤 + 流式输出原文）。 */
function renderTrace(el, opts, dfltCollapsed) {
  var collapsed = traceIsCollapsed(el, dfltCollapsed);
  var scroll = document.createElement("div");
  scroll.className = "ask-stream-scroll";
  if (collapsed) scroll.style.display = "none";
  renderStreamHead(el, opts, collapsed, scroll);
  if (opts.steps && opts.steps.length) appendSteps(scroll, opts.steps, opts.tail);
  if (opts.thinking) {
    var lbl = document.createElement("div");
    lbl.className = "ask-think-label";
    lbl.textContent = opts.streaming ? "流式输出" : "思考过程";
    scroll.appendChild(lbl);
    var pre = document.createElement("pre");
    pre.className = "ask-thinking";
    pre.textContent = opts.thinking;
    scroll.appendChild(pre);
  }
  el.appendChild(scroll);
  // 流式中默认贴底跟随；用户上翻后保持阅读位置
  var prev = traceScroll.get(el);
  if (opts.streaming && (!prev || prev.atBottom)) {
    scroll.scrollTop = scroll.scrollHeight;
  } else if (prev && !prev.atBottom) {
    scroll.scrollTop = prev.top;
  }
  traceScroll.set(el, {
    top: scroll.scrollTop,
    atBottom: scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 24
  });
}

function appendDiff(container, diff) {
  if (!diff || !diff.length) return;
  var dif = document.createElement("div");
  dif.className = "ask-diff";
  dif.innerHTML = "<b>改动</b>" + diff.map(function (d) {
    return "<div>· " + escHtml(d) + "</div>";
  }).join("");
  container.appendChild(dif);
}

function appendUndo(container) {
  var undo = document.createElement("button");
  undo.className = "ask-undo";
  undo.type = "button";
  undo.textContent = "↩ 撤销最近一轮";
  undo.onclick = function () {
    undo.disabled = true;
    api("/api/project/undo",
        { run: Math.max(0, (state.runs || []).length - 1) })
      .then(function () {
        undo.textContent = "已撤销";
        log("已撤销该轮编辑（之后的轮次一并撤销）", "ok");
      })
      .catch(function (e) {
        undo.textContent = "撤销失败";
        undo.disabled = false;
        log("撤销失败：" + e.message, "err");
      })
      .then(function () { return refresh(false); });
  };
  container.appendChild(undo);
}

function appendChoices(container, choices) {
  if (!choices || !choices.length) return;
  var wrap = document.createElement("div");
  wrap.className = "ask-choices";
  choices.slice(0, 4).forEach(function (ch) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "ask-choice";
    b.innerHTML = '<div class="ch-lbl">' + escHtml(ch.label || "") + "</div>" +
        (ch.desc ? '<div class="ch-desc">' + escHtml(ch.desc) + "</div>" : "");
    b.onclick = function () { askSend(ch.msg || ch.label || ""); };
    wrap.appendChild(b);
  });
  container.appendChild(wrap);
}

function appendSuggestions(container, sugs) {
  if (!sugs || !sugs.length) return;
  var row = document.createElement("div");
  row.className = "ask-sugs";
  sugs.slice(0, 4).forEach(function (sg) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "ask-sug";
    b.textContent = sg;
    b.onclick = function () { askSend(sg); };
    row.appendChild(b);
  });
  container.appendChild(row);
}

function renderBotBubble(el, opts) {
  captureTraceScroll(el);
  el.replaceChildren();
  el.className = "ask-msg bot " + (opts.err ? "err" : "ok");
  if (opts.streaming) el.classList.add("streaming");
  if (opts.streaming) {
    // 对齐 Qoder/HF 的 agent 流式：运行头 + 可滚动过程区（步骤 + 流式输出），
    // 不渲染逐帧变化的回复气泡。
    renderTrace(el, opts, false);
    if (!opts.steps || !opts.steps.length) {
      var ph = document.createElement("div");
      ph.className = "ask-streaming-ph";
      ph.textContent = "正在分析项目…";
      el.appendChild(ph);
    }
    stickToBottom($("ask-msgs"));
    return;
  }
  if ((opts.steps && opts.steps.length) || opts.thinking) {
    renderTrace(el, opts, true);   // 完成后默认折叠，可点击展开回看
  }
  var body = document.createElement("div");
  body.innerHTML = mdLite(opts.reply || "");
  el.appendChild(body);
  appendChoices(el, opts.choices);
  appendDiff(el, opts.diff);
  if (opts.canUndo) appendUndo(el);
  appendSuggestions(el, opts.suggestions);
  var box = $("ask-msgs");
  stickToBottom(box);
}

function setStopVisible(visible) {
  var sb = $("ask-stop");
  if (sb) sb.style.display = visible ? "" : "none";
}

/* 轮询 agent 任务：刷新页面后可用同一个 jobId 接回。 */
function pollAgentJob(pending, jobId, startedAt) {
  var poll = function () {
    // 状态轮询不能走 api()：任务结束（含 cancelled）时响应体带 error
    // 字段，api() 会把它当请求失败抛出，导致气泡卡在「正在执行中」。
    return fetch("/api/agent/chat/status?id=" + jobId).then(function (resp) {
      if (!resp.ok) throw new Error("status HTTP " + resp.status);
      return resp.json();
    }).then(function (s) {
      renderBotBubble(pending, {
        tail: s.tail,
        steps: s.steps,
        thinking: s.thinking,
        elapsed: Date.now() - startedAt,
        cancelling: cancelling,
        streaming: s.running
      });
      if (s.running) {
        return new Promise(function (res) {
          setTimeout(res, 650);
        }).then(poll);
      }
      return s;
    });
  };
  return poll().then(function (s) {
    var elapsed = Date.now() - startedAt;
    var cancelled = s.error === "cancelled" || !!s.cancelled;
    activeJobId = null;
    cancelling = false;
    setStopVisible(false);
    renderBotBubble(pending, {
      reply: s.reply || (cancelled ? "已取消本轮智能体执行。" :
                                      "（智能体无输出）"),
      steps: s.steps,
      thinking: s.thinking,
      elapsed: elapsed,
      diff: s.diff,
      err: !!s.error && !cancelled,
      canUndo: !s.error && !!s.spec_updated
    });
    if (cancelled) {
      log("已中止本轮生成", "warn");
    } else if (s.error) {
      log("智能体 [" + s.agent + "] 错误：" + s.error, "err");
    } else {
      log("智能体 [" + s.agent + "] 完成", "ok");
    }
    return s;
  }).catch(function (e) {
    activeJobId = null;
    cancelling = false;
    setStopVisible(false);
    renderBotBubble(pending, {
      reply: "任务中断：" + e.message,
      err: true
    });
    log("智能体任务中断：" + e.message, "err");
    throw e;
  });
}

/* 页面刷新后接回仍在运行的生成任务（后端任务不会因刷新中断）。 */
function resumeActiveAgentJob() {
  return api("/api/agent/chat/active").then(function (r) {
    if (r.job === null || r.job === undefined || activeJobId !== null) return null;
    activeJobId = r.job;
    activeJobStart = r.started_at ? Number(r.started_at) * 1000 : Date.now();
    cancelling = false;
    setStopVisible(true);
    var sb = $("ask-stop");
    if (sb) sb.disabled = false;
    var pending = askAdd("", "bot");
    renderBotBubble(pending, {
      streaming: true,
      elapsed: Date.now() - activeJobStart,
      steps: [{kind: "think", label: "页面已恢复，正在接回生成任务",
               status: "running"}]
    });
    log("已接回正在执行的生成任务", "ok");
    return pollAgentJob(pending, r.job, activeJobStart);
  }).catch(function () { return null; });
}

function askRunAgentJob(msg, ctx) {
  var pending = askAdd("智能体启动中…", "bot");
  return api("/api/agent/chat", { message: msg, context: ctx })
    .then(function (r) {
      if (r.job === null || r.job === undefined) {
        renderBotBubble(pending, {
          reply: r.reply || "智能体不可用",
          err: true,
          suggestions: ["加一个标题卡", "全部转场改成 fade"]
        });
        return r;
      }
      activeJobId = r.job;
      activeJobStart = Date.now();
      cancelling = false;
      setStopVisible(true);
      var sb0 = $("ask-stop");
      if (sb0) sb0.disabled = false;
      pending.classList.add("streaming");
      return pollAgentJob(pending, r.job, activeJobStart);
    });
}

export function askRun(msg, opts) {
  var ctx = (opts && opts.context) ? opts.context : askContextSnapshot();
  drawBounds = null;
  renderCtxBar();
  if (askBackend === "agent") {
    return askRunAgentJob(msg, ctx);
  }
  var pending = askAdd("", "bot");
  var ruleStart = Date.now();
  // 规则引擎也用同一套执行轨迹气泡：请求期间显示运行头 + 计时 +
  // 「正在分析指令」步骤，返回后填入实际步骤（解析/应用 spec/动作）。
  renderBotBubble(pending, {
    streaming: true,
    elapsed: 0,
    steps: [{kind: "think", label: "规则引擎正在分析指令", status: "running"}]
  });
  var ruleTick = setInterval(function () {
    var t = pending.querySelector(".ask-stream-title");
    if (t) t.textContent = "正在执行中 · " + fmtElapsed(Date.now() - ruleStart);
  }, 1000);
  return api("/api/agent", { message: msg, context: ctx }).then(function (r) {
    clearInterval(ruleTick);
    if (String(r.reply || "").indexOf("我不确定这条指令") === 0 &&
        (state.agent || {}).cli) {
      pending.remove();
      log("规则引擎未命中，已转本地智能体处理", "ok");
      return askRunAgentJob(msg, ctx);
    }
    renderBotBubble(pending, {
      reply: r.reply || "已完成",
      steps: r.steps && r.steps.length ? r.steps : [
        {kind: "think", label: "规则引擎处理指令", status: "done"}
      ],
      elapsed: Date.now() - ruleStart,
      diff: r.diff,
      err: !!r.error,
      canUndo: !r.error && !!(r.spec || r.spec_updated),
      suggestions: r.suggestions,
      choices: r.choices
    });
    log("AI 助手 [" + (r.mode || "rule") + "]：" +
        (r.reply || "") + (r.error ? "（" + r.error + "）" : ""),
        r.error ? "err" : "ok");
    if (r.digital_human) {
      openDigitalHumanCard(r.digital_human, r.digital_human.options);
    }
    if (r.import && r.import.notes) askAdd(r.import.notes.join("\n"), "bot");
    if (r.asr) {
      askAdd(r.asr.ok ? "识别到 " + r.asr.segments + " 段字幕" :
             (r.asr.error || "ASR 未产出字幕"), "bot",
             r.asr.ok ? "ok" : "err");
      if (r.asr.notes && r.asr.notes.length)
        askAdd(r.asr.notes.join("\n"), "bot");
    }
    if (r.action === "bake" && typeof r.job === "number") {
      askAdd("导出任务 #" + r.job + " 已启动", "bot");
      pollJob(r.job).then(function (j) {
        askAdd(j.rc === 0 ? "导出完成：" + j.out :
               "导出失败 rc=" + j.rc + "：" + j.tail, "bot",
               j.rc === 0 ? "ok" : "err");
      });
    }
    return r;
  }).catch(function (e) {
    clearInterval(ruleTick);
    renderBotBubble(pending, { reply: "请求失败：" + e.message, err: true });
    log("AI 助手失败：" + e.message, "err");
    throw e;
  });
}

export function askSend(msg) {
  msg = String(msg || "").trim();
  if (!msg || askBusy) return;
  askAdd(msg, "user");
  $("ask-input").value = "";
  askBusy = true;
  $("ask-send").disabled = true;
  askRun(msg).then(function (res) {
    var needRefresh = !res || res.spec || res.spec_updated ||
        res.action === "tts" || res.action === "import" ||
        res.action === "asr" || res.action === "reference" ||
        res.action === "digital_human" || res.action === "recompose";
    return needRefresh ? refresh(false) : null;
  }).then(function () {
    askModeLabel();
  }).catch(function () {
    /* askRun 已渲染错误气泡；此处只需复位。 */
  }).then(function () {
    askBusy = false;
    $("ask-send").disabled = false;
    $("ask-input").focus();
  });
}

function showWelcomeBubble() {
  var box = $("ask-msgs");
  if (!box || box.children.length) return;
  var el = askAdd("", "bot");
  renderBotBubble(el, {
    reply: "我是视频创作助手。你可以一句话生成整条视频、输入网址自动提取品牌风格，或选中任意镜头让我微调。",
    choices: [
      { label: "🚀 一句话 0-1 生成发布短片",
        desc: "自动规划 5 镜叙事与暗夜科技质感预设",
        msg: "帮我做一个 AI 效率产品介绍视频" },
      { label: "✨ 探索视觉预设与风格方向",
        desc: "在暖石、科技蓝、珊瑚红等 7 套预设中挑选灵感",
        msg: "我想做一个产品视频" },
    ],
    suggestions: ["换成 editorial-stone 风格", "全部转场改成 wipe", "生成旁白"]
  });
}

function loadChatHistoryOnce() {
  if (historyLoaded) return;
  historyLoaded = true;
  api("/api/agent/history").then(function (res) {
    var list = (res && res.history) || [];
    if (!list.length) {
      showWelcomeBubble();
      return;
    }
    var box = $("ask-msgs");
    if (box) box.replaceChildren();
    list.forEach(function (item) {
      if (item.user) askAdd(item.user, "user");
      if (item.assistant) {
        var el = askAdd("", "bot");
        renderBotBubble(el, {
          reply: item.assistant,
          diff: item.diff,
          steps: item.steps,
          thinking: item.thinking,
          suggestions: item.suggestions,
          choices: item.choices
        });
      }
    });
  }).catch(function () {
    showWelcomeBubble();
  }).then(function () {
    return resumeActiveAgentJob();
  });
}

function bindHeadControls() {
  var stopBtn = $("ask-stop");
  if (stopBtn) stopBtn.onclick = function () {
    if (activeJobId === null) return;
    stopBtn.disabled = true;
    cancelling = true;
    // 立即给出反馈：下一次轮询（≤650ms）前就把运行头切到「正在中止…」
    var ttl = document.querySelector("#ask-msgs .ask-msg.streaming .ask-stream-title");
    if (ttl) ttl.textContent = "正在中止…";
    log("正在中止本轮生成…", "warn");
    api("/api/agent/chat/cancel", { id: activeJobId }).then(function () {
      // 后端会在下一行流式增量处中止；按钮保持禁用直到任务结束
    }).catch(function (e) {
      cancelling = false;
      stopBtn.disabled = false;
      log("中止失败：" + e.message, "err");
    });
  };
  var clrBtn = $("ask-clear-btn");
  if (clrBtn) clrBtn.onclick = function () {
    api("/api/agent/history/clear", {}).then(function () {
      var box = $("ask-msgs");
      if (box) box.replaceChildren();
      showWelcomeBubble();
    }).catch(function (e) {
      log("清空对话失败：" + e.message, "err");
    });
  };
  var cfgBtn = $("ask-cfg-btn"), cfgBox = $("ask-cfg");
  if (cfgBtn && cfgBox) cfgBtn.onclick = function () {
    var open = cfgBox.style.display === "none";
    cfgBox.style.display = open ? "flex" : "none";
    cfgBtn.classList.toggle("on", open);
    if (open) {
      api("/api/agent/config").then(function (c) {
        var epInput = $("ask-cfg-ep");
        epInput.value = c.endpoint || "https://api.deepseek.com/chat/completions";
        var modelSel = $("ask-cfg-model");
        var cur = c.model || "deepseek-chat";
        var known = Array.prototype.some.call(modelSel.options,
          function (o) { return o.value === cur; });
        if (!known && cur) {
          var opt = document.createElement("option");
          opt.value = cur;
          opt.textContent = cur + "（环境变量配置）";
          modelSel.appendChild(opt);
        }
        modelSel.value = cur;
        $("ask-cfg-key").value = "";
      }).catch(function () {});
    }
  };
  var cfgClose = $("ask-cfg-close");
  if (cfgClose && cfgBox) cfgClose.onclick = function () {
    cfgBox.style.display = "none";
    if (cfgBtn) cfgBtn.classList.remove("on");
  };
  var cfgSave = $("ask-cfg-save");
  if (cfgSave) cfgSave.onclick = function () {
    var payload = {
      endpoint: $("ask-cfg-ep").value.trim(),
      model: $("ask-cfg-model").value.trim(),
      api_key: $("ask-cfg-key").value.trim()
    };
    api("/api/agent/config", payload).then(function (r) {
      if (cfgBox) cfgBox.style.display = "none";
      if (cfgBtn) cfgBtn.classList.remove("on");
      log(r.configured ? "已保存大模型接口配置（" + r.model + "）" : "已清空大模型接口配置", "ok");
      return refresh(false);
    }).catch(function (e) {
      log("保存配置失败：" + e.message, "err");
    });
  };
}

watch("selIdx", function () {
  ctxPinned = true;
  renderCtxBar();
});

watch("state", function (s) {
  if (!backendPickedByUser && s) {
    /* 后端默认值：LLM 已配置（⚙ API / 环境变量）→ 规则引擎（miss 时
     * 升级到已配置的大模型——本地/云端皆可）；否则默认 agent CLI
     * （PATH 上的 claude 可能未登录/不可用，CLI 失败服务端还会再兜底）。 */
    var a = s.agent || {};
    askBackend = a.llm ? "rule" : (a.cli ? "agent" : "rule");
  }
  askModeLabel();
  renderCtxBar();
  if (s && s.spec_path) loadChatHistoryOnce();
});

bindHeadControls();
showWelcomeBubble();
askOpen(true);
