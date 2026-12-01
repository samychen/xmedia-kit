#!/usr/bin/env node
/* Studio UI 端到端基线回归（Playwright）。
 *
 * 用法：先起服务，再跑本脚本——
 *   python3 tools/hf_studio.py <contract.html> --serve --spec <spec.json> --port 8121
 *   cd tools/web && npm run e2e            # BASE_URL 默认 http://127.0.0.1:8121
 *
 * 断言：控制台零 error 级消息 + 关键交互可用（播放推进 / seek / 面板开合）。
 * 截图存 tests/baseline/e2e-*.png，供与 Phase 0 人工基线对照；像素级像素
 * 断言不做——构建层已由 scripts/build.mjs 的逐字节 parity 兜底。
 */
import { launchChromium } from "./browser.mjs";
import { mkdirSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const BASE_URL = process.env.BASE_URL || "http://127.0.0.1:8121";
const outDir = join(dirname(fileURLToPath(import.meta.url)), "..", "baseline");
mkdirSync(outDir, { recursive: true });

const errors = [];
let originalSpec;
let page;
let step = 0;
const ok = (msg) => console.log(`  ok[${++step}] ${msg}`);
const fail = (msg) => { console.error(`  FAIL[${step}] ${msg}`); process.exitCode = 1; };

const HOME_URL = process.env.HOME_URL || "";

/* Home 阶段（HF Studio app Home：项目管理 → 一句话建片 → 编辑页）。
 * 需要独立起一个 --serve --home 服务（XMEDIA_STUDIO_PROJECTS 指向临时
 * 目录），HOME_URL 指向它；未设置时跳过本阶段。 */
async function homePhase(browser) {
  if (!HOME_URL) {
    console.log("  skip Home 阶段（未设 HOME_URL）");
    return;
  }
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const errs = [];
  page.on("console", (m) => { if (m.type() === "error") errs.push(m.text()); });
  page.on("pageerror", (e) => errs.push(String(e)));
  try {
    await page.goto(HOME_URL, { waitUntil: "networkidle" });
    // Home 三步向导（做个东西）：1 选 Arc 卡片 → 2 填一句话 → 3 合成首剪
    const hasWizard = await page.locator(".mk-arc").count() &&
        (await page.locator("#message").count()) &&
        (await page.locator("#create").count());
    if (!hasWizard) fail("Home 页缺三步向导（mk-arc/message/create）");
    else ok("Home 项目管理页加载（三步向导：Arc 卡 + 一句话 + 合成首剪）");
    await page.screenshot({ path: join(outDir, "e2e-07-home.png") });

    await page.locator('.mk-arc[data-arc="problem-solution"]').click();
    await page.fill("#message", "e2e Home 冒烟：一句话建片");
    await page.click("#create");
    await page.waitForURL("**/project/**", { timeout: 15000 });
    ok("创建成功 → " + page.url().split("/").slice(-1)[0]);

    await page.waitForTimeout(800);
    const status = await page.textContent("#status");
    if (!/校验通过/.test(status || "")) fail(`编辑页契约校验: ${status}`);
    else ok("项目编辑页加载，契约校验通过");
    await page.screenshot({ path: join(outDir, "e2e-08-home-editor.png") });

    const projects = await page.evaluate(async () =>
      (await (await fetch("/api/projects")).json()).projects);
    const names = projects.map((p) => (typeof p === "string" ? p : p.name));
    if (!names.length) fail("/api/projects 项目列表为空");
    else ok(`/api/projects：${names.length} 个项目`);
    if (errs.length) fail(`Home 阶段控制台 ${errs.length} 条 error: ${errs[0]}`);
    else ok("Home 阶段控制台零 error");
  } finally {
    await page.close();
  }
}

const browser = await launchChromium();
await homePhase(browser);

try {
  page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const badResponses = [];
  page.on("response", (r) => { if (r.status() >= 400) badResponses.push(`${r.status()} ${r.url()}`); });
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(`${m.text()} @ ${m.location().url}`);
  });
  page.on("pageerror", (e) => errors.push(String(e)));

  // 1. 加载与契约校验
  await page.goto(BASE_URL, { waitUntil: "networkidle" });
  originalSpec = await page.evaluate(async () => (await (await fetch("/api/state")).json()).spec);
  if ((await page.title()) !== "xmedia Studio") fail(`title=${await page.title()}`);
  else ok("页面加载，标题正确");
  const status = await page.textContent("#status");
  if (!/校验通过/.test(status || "")) fail(`契约校验: ${status}`);
  else ok(`契约校验通过（${status}）`);
  await page.screenshot({ path: join(outDir, "e2e-01-initial.png") });

  const timelineLayoutBefore = await page.evaluate(() => {
    const frame = document.querySelector("#pv");
    return {
      dock: document.querySelector(".dock").getBoundingClientRect().height,
      preview: document.querySelector("#pvwrap").getBoundingClientRect().height,
      url: frame.contentWindow.location.href,
      time: frame.contentWindow.__mcStudioAPI.state().time,
    };
  });
  await page.click("#btn-timeline");
  await page.waitForFunction((before) => {
    const dock = document.querySelector(".dock");
    const preview = document.querySelector("#pvwrap").getBoundingClientRect().height;
    return dock.classList.contains("collapsed") &&
        dock.getBoundingClientRect().height <= 35 && preview > before + 200 &&
        getComputedStyle(document.querySelector("#timeline")).display === "none";
  }, timelineLayoutBefore.preview, { timeout: 3000 });
  const timelineCollapsed = await page.evaluate(() => {
    const frame = document.querySelector("#pv");
    return {
      label: document.querySelector("#btn-timeline").textContent,
      expanded: document.querySelector("#btn-timeline").getAttribute("aria-expanded"),
      url: frame.contentWindow.location.href,
      time: frame.contentWindow.__mcStudioAPI.state().time,
    };
  });
  if (timelineCollapsed.label !== "展开" || timelineCollapsed.expanded !== "false" ||
      timelineCollapsed.url !== timelineLayoutBefore.url ||
      timelineCollapsed.time !== timelineLayoutBefore.time) {
    fail(`时间轴收起状态异常：${JSON.stringify(timelineCollapsed)}`);
  } else ok("时间轴收起后预览区自动增高，播放头与预览页面保持不变");
  await page.click("#btn-timeline");
  await page.waitForFunction((before) => {
    const dock = document.querySelector(".dock");
    const preview = document.querySelector("#pvwrap").getBoundingClientRect().height;
    return !dock.classList.contains("collapsed") &&
        dock.getBoundingClientRect().height >= 295 &&
        Math.abs(preview - before) < 2 &&
        getComputedStyle(document.querySelector("#timeline")).display !== "none";
  }, timelineLayoutBefore.preview, { timeout: 3000 });
  ok("时间轴展开后恢复原布局与预览尺寸");

  // 2. 播放推进 + 时间码
  const tc0 = await page.textContent("#tc");
  await page.click("#btn-play");
  await page.waitForTimeout(1200);
  await page.click("#btn-play");
  const tc1 = await page.textContent("#tc");
  if (tc0 === tc1) fail(`播放未推进: ${tc1}`);
  else ok(`播放推进 ${tc0.split(" ")[0]} → ${tc1.split(" ")[0]}`);
  await page.screenshot({ path: join(outDir, "e2e-02-after-play.png") });

  // 3. 步进与 seek（步进回传是 postMessage 异步链，需等一拍再读时间码）
  await page.keyboard.press("ArrowRight");
  await page.waitForTimeout(300);
  const tc2 = await page.textContent("#tc");
  if (tc2 === tc1) fail(`ArrowRight 未步进: ${tc2}`);
  else ok(`方向键步进 → ${tc2.split(" ")[0]}`);
  await page.fill("#scrub", "0");
  await page.dispatchEvent("#scrub", "input");
  ok("scrub seek 无异常");

  // 4. chat 主界面化：对话面板 = 左栏第一面板，默认展开（HF 三栏形态）
  const chatVisible = await page.locator("#chat-panel")
    .evaluate((el) => el.style.display !== "none");
  if (!chatVisible) fail("chat 对话面板未常驻（应为左栏第一面板默认展开）");
  else ok("chat 对话面板常驻左栏第一面板（HF 三栏形态）");
  const chatInput = await page.locator("#ask-input").count();
  if (!chatInput) fail("chat 对话输入框缺失");
  else ok("chat 对话输入框在位");
  await page.screenshot({ path: join(outDir, "e2e-03-chat.png") });

  // 4b. 模板库 tab：卡片可浏览，且每张缩略图都实际渲染了内容。
  await page.click("#tab-templates");
  await page.waitForTimeout(400);
  const tplCards = await page.locator("#templates-panel .tpl-card").count();
  if (tplCards < 9) fail(`模板库卡片 ${tplCards} < 9（模板或 Lottie 入口缺失？）`);
  else ok(`模板库 tab：${tplCards} 个模板卡片可浏览/可插入`);
  const previewsReady = await page.waitForFunction(() => {
    const thumbs = [...document.querySelectorAll("#templates-panel .tpl-thumb")];
    return thumbs.length >= 9 && thumbs.every((thumb) => {
      const frame = thumb.querySelector("iframe");
      const doc = frame && frame.contentDocument;
      const scene = doc && doc.getElementById("scene-0");
      return scene && scene.childElementCount > 0 &&
          doc.body.innerText.trim().length > 0;
    });
  }, null, { timeout: 10000 }).then(() => true).catch(() => false);
  if (!previewsReady) fail("模板缩略图存在空黑屏（预览 HTML 未渲染）");
  else ok("所有模板缩略图均渲染了实际内容");
  const lottieCards = await page.locator("#templates-panel .tpl-card",
      { hasText: "lottie-pulse" }).count();
  if (lottieCards !== 1) fail(`Lottie 模板卡片 ${lottieCards} ≠ 1`);
  else ok("Lottie 模板入口可见");
  await page.screenshot({ path: join(outDir, "e2e-03b-templates.png") });

  const beforeTemplateInsert = await page.evaluate(async () => {
    const st = await (await fetch("/api/state")).json();
    return st.spec.scenes.length;
  });
  for (let i = 0; i < 4; i++) await page.click("#tl-zoom-in");
  await page.evaluate(() => { document.querySelector("#tl-scroll").scrollLeft = 0; });
  await page.locator("#templates-panel .tpl-card", { hasText: "hf-brand-assemble" })
    .locator("button").click();
  await page.waitForFunction(async (count) => {
    const st = await (await fetch("/api/state")).json();
    return st.spec.scenes.length === count && st.spec.scenes.at(-1)?.type === "hf-brand-assemble";
  }, beforeTemplateInsert + 1, { timeout: 15000 });
  const selected = await page.waitForFunction((idx) => {
    const clip = document.querySelector(`.tl-lane .clip.scene[data-idx="${idx}"]`);
    return !!clip && clip.classList.contains("sel");
  }, beforeTemplateInsert, { timeout: 10000 }).then(() => true).catch(() => false);
  if (!selected) fail("模板插入后未选中新场景");
  else ok("模板插入后自动选中新场景");
  const inserted = await page.evaluate(async (count) => {
    const st = await (await fetch("/api/state")).json();
    const idx = count - 1;
    const clip = document.querySelector(`.tl-lane .clip.scene[data-idx="${idx}"]`);
    const scroll = document.querySelector("#tl-scroll");
    const cr = clip && clip.getBoundingClientRect();
    const sr = scroll && scroll.getBoundingClientRect();
    return {
      visible: !!cr && !!sr && cr.right > sr.left && cr.left < sr.right,
      start: st.scenes[idx]?.start,
    };
  }, beforeTemplateInsert + 1);
  if (!inserted.visible) fail("模板插入后时间轴未滚动到新场景");
  else ok("模板插入后时间轴自动显示新场景");
  const sought = await page.waitForFunction((start) => {
    const api = document.querySelector("#pv").contentWindow.__mcStudioAPI;
    return api && Math.abs(api.state().time - (start + 0.01)) < 0.08;
  }, inserted.start, { timeout: 10000 }).then(() => true).catch(() => false);
  if (!sought) fail("模板插入后预览未 seek 到新场景起点");
  else ok("模板插入后预览定位到新场景起点");
  await page.click("#btn-play");
  await page.waitForTimeout(500);
  await page.click("#btn-play");
  const played = await page.evaluate((start) => {
    const api = document.querySelector("#pv").contentWindow.__mcStudioAPI;
    return !!api && api.state().time > start + 0.2;
  }, inserted.start);
  if (!played) fail("新插入模板场景无法播放");
  else ok("新插入模板场景可播放");

  const templateBefore = await page.evaluate(async (idx) => {
    const st = await (await fetch("/api/state")).json();
    const w = document.querySelector("#pv").contentWindow;
    w.__mcStudioAPI.setLoop(true);
    w.__mcStudioAPI.setRate(1.5);
    w.__mcStudioAPI.setMuted(true);
    w.__mcStudioAPI.seek(st.scenes[idx].start + 0.8);
    w.__mcStudioAPI.play();
    return { scene: JSON.parse(JSON.stringify(st.spec.scenes[idx])),
             url: w.location.href };
  }, beforeTemplateInsert);
  await page.waitForTimeout(180);
  await page.evaluate(() => {
    window.__templateFrameLoads = 0;
    document.querySelector("#pv").addEventListener("load", () => {
      window.__templateFrameLoads += 1;
    });
  });
  const templateDragGeometry = await page.evaluate((idx) => {
    const frame = document.querySelector("#pv");
    const fr = frame.getBoundingClientRect();
    const doc = frame.contentDocument;
    const root = doc.querySelector(`#scene-${idx} [data-mc-drag-root="true"]`);
    if (!root) return null;
    const r = root.getBoundingClientRect();
    const sx = fr.width / frame.clientWidth;
    const sy = fr.height / frame.clientHeight;
    return {
      fromX: fr.left + (r.left + r.width / 2) * sx,
      fromY: fr.top + (r.top + r.height / 2) * sy,
      toX: fr.left + (r.left + r.width / 2 + 60) * sx,
      toY: fr.top + (r.top + r.height / 2 + 40) * sy,
    };
  }, beforeTemplateInsert);
  if (!templateDragGeometry) fail("自定义模板未标记可拖拽内容组");
  else {
    const templateDragResponse = page.waitForResponse((r) =>
      r.url().endsWith("/api/recompose") && r.request().method() === "POST" &&
      r.status() === 200, { timeout: 8000 }).then(() => true).catch(() => false);
    await page.mouse.move(templateDragGeometry.fromX, templateDragGeometry.fromY);
    await page.mouse.down();
    await page.mouse.move(templateDragGeometry.toX, templateDragGeometry.toY, { steps: 8 });
    const templateReleaseTime = await page.evaluate(() =>
      document.querySelector("#pv").contentWindow.__mcStudioAPI.state().time);
    await page.mouse.up();
    const templateDragged = await templateDragResponse && await page.evaluate(async ({ idx, before }) => {
      const st = await (await fetch("/api/state")).json();
      const after = st.spec.scenes[idx];
      const unchanged = Object.keys(before).filter((key) =>
        key !== "offset_x" && key !== "offset_y").every((key) =>
        JSON.stringify(before[key]) === JSON.stringify(after[key]));
      return Math.abs(after.offset_x - 60) < 2 &&
          Math.abs(after.offset_y - 40) < 2 && unchanged;
    }, { idx: beforeTemplateInsert, before: templateBefore.scene });
    if (!templateDragged) fail("模板内容组拖拽未写回像素偏移或改动了无关字段");
    else ok("模板内容组拖拽写回像素偏移且无关 spec 字段不变");
    const templateKept = await page.waitForFunction(({ idx, oldUrl }) => {
      const w = document.querySelector("#pv").contentWindow;
      const s = w.__mcStudioAPI && w.__mcStudioAPI.state();
      const root = w.document.querySelector(`#scene-${idx} [data-mc-drag-root="true"]`);
      return w.location.href === oldUrl && s && s.playing && s.loop &&
          s.rate === 1.5 && s.audio.enabled === false && root;
    }, { idx: beforeTemplateInsert, oldUrl: templateBefore.url },
       { timeout: 10000 }).then(() => true).catch(() => false);
    const templateState = await page.evaluate((idx) => {
      const w = document.querySelector("#pv").contentWindow;
      const doc = w.document;
      const root = doc.querySelector(`#scene-${idx} [data-mc-drag-root="true"]`);
      return { state: w.__mcStudioAPI.state(), selected:
        !!document.querySelector(`.tl-lane .clip.scene[data-idx="${idx}"].sel`),
        url: w.location.href, frameLoads: window.__templateFrameLoads,
        translate: getComputedStyle(root).translate,
        markerCount: doc.querySelectorAll(`#scene-${idx} [data-mc-drag-root="true"]`).length };
    }, beforeTemplateInsert);
    const templateTimeKept = templateState.state.time >= templateReleaseTime - 0.05 &&
        Math.abs(templateState.state.time - templateReleaseTime) < 0.5;
    if (!templateKept || !templateTimeKept || !templateState.selected ||
        templateState.translate !== "60px 40px" || templateState.markerCount !== 1 ||
        templateState.url !== templateBefore.url || templateState.frameLoads !== 0) {
      fail(`模板拖拽后预览状态/几何异常：${JSON.stringify(templateState)}`);
    } else ok("模板拖拽保持播放、循环、速率、静音、播放头与选中状态");
    await page.evaluate(() => {
      const w = document.querySelector("#pv").contentWindow;
      w.__mcStudioAPI.pause();
      w.__mcStudioAPI.setLoop(false);
      w.__mcStudioAPI.setRate(1);
      w.__mcStudioAPI.setMuted(false);
    });
  }

  const beforeHtmlInsert = await page.evaluate(async () => {
    const st = await (await fetch("/api/state")).json();
    return st.spec.scenes.length;
  });
  await page.evaluate(() => {
    const spec = JSON.parse(document.querySelector("#spec").value);
    spec.scenes.push({
      type: "html", duration: 4, animation: "none", transition: "none",
      bg: "#101820", offset_x: 12, offset_y: -7,
      html: '<div class="wrap anim" id="html-bg">' +
          '<div class="glow anim" id="html-glow"></div><div class="content">' +
          '<div id="html-move" class="anim" style="position:absolute;left:360px;top:300px;' +
          'width:280px;height:140px;display:flex;align-items:center;justify-content:center;' +
          'background:#ff6699;color:white;font:700 48px sans-serif;translate:none;' +
          'rotate:none;scale:none;opacity:1;transform:translate(0px,0px)">A</div>' +
          '<div id="html-stay" class="anim" style="position:absolute;left:760px;top:460px;' +
          'width:280px;height:140px;display:flex;align-items:center;justify-content:center;' +
          'background:#00aeec;color:white;font:700 48px sans-serif;translate:none;' +
          'rotate:none;scale:none;opacity:1;transform:translate(0px,0px)">B</div>' +
          '</div></div>',
      css: '.wrap{position:relative;width:100%;height:100%;background:#101820;}' +
          '.glow{position:absolute;inset:0;background:radial-gradient(circle,#334155,#101820 70%);}' +
          '.content{position:absolute;inset:0;}',
    });
    document.querySelector("#spec").value = JSON.stringify(spec);
  });
  const htmlInsertResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" &&
    r.status() === 200, { timeout: 10000 });
  await page.click("#btn-recompose");
  const htmlInserted = await htmlInsertResponse.then((r) => r.json()).catch(() => null);
  const htmlIdx = beforeHtmlInsert;
  const htmlReady = await page.waitForFunction((idx) => {
    const w = document.querySelector("#pv").contentWindow;
    return w.__mcStudioAPI && w.document.querySelector(`#scene-${idx} #html-move`);
  }, htmlIdx, { timeout: 10000 }).then(() => true).catch(() => false);
  if (!htmlInserted?.ok || !htmlReady) fail("HTML 分层拖拽夹具重组或预览失败");
  else ok("HTML 分层拖拽夹具预览就绪");
  const htmlBefore = await page.evaluate(async (idx) => {
    const st = await (await fetch("/api/state")).json();
    const w = document.querySelector("#pv").contentWindow;
    w.__mcStudioAPI.setLoop(true);
    w.__mcStudioAPI.setRate(1.5);
    w.__mcStudioAPI.setMuted(true);
    w.__mcStudioAPI.seek(st.scenes[idx].start + 0.8);
    w.__mcStudioAPI.play();
    return { scene: JSON.parse(JSON.stringify(st.spec.scenes[idx])), url: w.location.href };
  }, htmlIdx);
  await page.waitForTimeout(180);
  await page.evaluate(() => {
    window.__htmlFrameLoads = 0;
    document.querySelector("#pv").addEventListener("load", () => {
      window.__htmlFrameLoads += 1;
    });
  });
  const htmlDragGeometry = await page.evaluate((idx) => {
    const frame = document.querySelector("#pv");
    const fr = frame.getBoundingClientRect();
    const doc = frame.contentDocument;
    const rect = (sel) => {
      const r = doc.querySelector(`#scene-${idx} ${sel}`).getBoundingClientRect();
      return { x: r.left, y: r.top, width: r.width, height: r.height };
    };
    const target = rect("#html-move");
    const marker = doc.querySelector(`#scene-${idx} #html-move`)
        .closest('[data-mc-drag-root="true"]');
    const sx = fr.width / frame.clientWidth;
    const sy = fr.height / frame.clientHeight;
    const cx = target.x + target.width / 2;
    const cy = target.y + target.height / 2;
    return {
      background: rect("#html-bg"), target, other: rect("#html-stay"),
      key: marker?.getAttribute("data-mc-drag-id") || "",
      markerCount: doc.querySelectorAll(`#scene-${idx} [data-mc-drag-root="true"]`).length,
      fromX: fr.left + cx * sx, fromY: fr.top + cy * sy,
      toX: fr.left + (cx + 60) * sx, toY: fr.top + (cy + 40) * sy,
    };
  }, htmlIdx);
  const htmlDragResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" &&
    r.status() === 200, { timeout: 8000 }).then(() => true).catch(() => false);
  await page.mouse.move(htmlDragGeometry.fromX, htmlDragGeometry.fromY);
  await page.mouse.down();
  await page.mouse.move(htmlDragGeometry.toX, htmlDragGeometry.toY, { steps: 8 });
  const htmlReleaseTime = await page.evaluate(() =>
    document.querySelector("#pv").contentWindow.__mcStudioAPI.state().time);
  await page.mouse.up();
  const htmlRecomposed = await htmlDragResponse;
  const htmlKept = await page.waitForFunction(({ idx, oldUrl }) => {
    const w = document.querySelector("#pv").contentWindow;
    const s = w.__mcStudioAPI && w.__mcStudioAPI.state();
    return w.location.href === oldUrl && s && s.playing && s.loop &&
        s.rate === 1.5 && s.audio.enabled === false &&
        w.document.querySelector(`#scene-${idx} [data-mc-drag-root="true"]`);
  }, { idx: htmlIdx, oldUrl: htmlBefore.url }, { timeout: 10000 })
      .then(() => true).catch(() => false);
  await page.waitForTimeout(250);
  const htmlAfter = await page.evaluate(async ({ idx, before }) => {
    const st = await (await fetch("/api/state")).json();
    const doc = document.querySelector("#pv").contentDocument;
    const rect = (sel) => {
      const r = doc.querySelector(`#scene-${idx} ${sel}`).getBoundingClientRect();
      return { x: r.left, y: r.top, width: r.width, height: r.height };
    };
    const target = rect("#html-move");
    const other = rect("#html-stay");
    const background = rect("#html-bg");
    const marker = doc.querySelector(`#scene-${idx} #html-move`)
        .closest('[data-mc-drag-root="true"]');
    const scene = st.spec.scenes[idx];
    return {
      scene,
      backgroundDelta: { x: background.x - before.background.x, y: background.y - before.background.y },
      targetDelta: { x: target.x - before.target.x, y: target.y - before.target.y },
      otherDelta: { x: other.x - before.other.x, y: other.y - before.other.y },
      key: marker?.getAttribute("data-mc-drag-id") || "",
      markerCount: doc.querySelectorAll(`#scene-${idx} [data-mc-drag-root="true"]`).length,
      translate: marker ? getComputedStyle(marker).translate : "",
      url: document.querySelector("#pv").contentWindow.location.href,
      frameLoads: window.__htmlFrameLoads,
      state: document.querySelector("#pv").contentWindow.__mcStudioAPI.state(),
      selected: !!document.querySelector(`.tl-lane .clip.scene[data-idx="${idx}"].sel`),
    };
  }, { idx: htmlIdx, before: htmlDragGeometry });
  const htmlOffset = htmlAfter.scene.element_offsets?.[htmlAfter.key];
  const htmlUnchanged = Object.keys(htmlBefore.scene).filter((key) =>
    key !== "element_offsets").every((key) =>
    JSON.stringify(htmlBefore.scene[key]) === JSON.stringify(htmlAfter.scene[key]));
  const near = (a, b) => Math.abs(a - b) < 1;
  const htmlMovedOneLayer = htmlRecomposed && near(htmlAfter.backgroundDelta.x, 0) &&
      near(htmlAfter.backgroundDelta.y, 0) && near(htmlAfter.otherDelta.x, 0) &&
      near(htmlAfter.otherDelta.y, 0) && near(htmlAfter.targetDelta.x, 60) &&
      near(htmlAfter.targetDelta.y, 40) && !!htmlAfter.key &&
      htmlAfter.markerCount === 2 && near(htmlOffset?.x, 72) && near(htmlOffset?.y, 33) &&
      htmlUnchanged;
  if (!htmlMovedOneLayer) {
    fail(`HTML 拖拽未隔离内容层或未持久化元素偏移：${JSON.stringify(htmlAfter)}`);
  } else ok("HTML 拖拽只移动目标内容元素，背景与另一元素保持不动");
  const htmlTimeKept = htmlKept && htmlAfter.selected &&
      htmlAfter.state.time >= htmlReleaseTime - 0.05 &&
      htmlAfter.translate === "72px 33px" && htmlAfter.url === htmlBefore.url &&
      htmlAfter.frameLoads === 0;
  if (!htmlTimeKept) fail(`HTML 拖拽后状态/位移异常：${JSON.stringify(htmlAfter)}`);
  else ok("HTML 拖拽保持播放状态、播放头与选中，且覆盖内联 translate");
  await page.reload({ waitUntil: "networkidle" });
  const htmlPersisted = await page.evaluate(async ({ idx, key }) => {
    const st = await (await fetch("/api/state")).json();
    const scene = st.spec.scenes[idx];
    const offset = scene.element_offsets?.[key];
    return scene.offset_x === 12 && scene.offset_y === -7 &&
        Math.abs(offset?.x - 72) < 0.01 && Math.abs(offset?.y - 33) < 0.01;
  }, { idx: htmlIdx, key: htmlAfter.key });
  if (!htmlPersisted) fail("HTML 元素拖拽位置刷新后丢失或改写了旧场景偏移");
  else ok("HTML 元素偏移刷新后持久化，旧场景偏移仅作内容默认值");
  const transparentAt = await page.evaluate(async (idx) => {
    const st = await (await fetch("/api/state")).json();
    const at = st.scenes[idx].start + 0.8;
    const w = document.querySelector("#pv").contentWindow;
    w.__mcStudioAPI.seek(at);
    return at;
  }, htmlIdx);
  await page.waitForFunction((at) => {
    const api = document.querySelector("#pv").contentWindow.__mcStudioAPI;
    return api && Math.abs(api.state().time - at) < 0.03;
  }, transparentAt, { timeout: 5000 });
  const transparentHit = await page.evaluate(({ idx, key }) => {
    const f = document.querySelector("#pv");
    const w = f.contentWindow;
    const d = f.contentDocument;
    w.__mcStudioAPI.pause();
    const move = d.querySelector(`#scene-${idx} #html-move`);
    const r = move.getBoundingClientRect();
    const cover = move.cloneNode(true);
    cover.removeAttribute("id");
    cover.setAttribute("data-mc-drag-root", "true");
    cover.setAttribute("data-mc-drag-id", `html-${idx}-999`);
    cover.setAttribute("data-mc-offset-x", "0");
    cover.setAttribute("data-mc-offset-y", "0");
    cover.style.opacity = "0";
    cover.style.zIndex = "9999";
    cover.style.pointerEvents = "auto";
    move.parentElement.appendChild(cover);
    const frame = f.getBoundingClientRect();
    const sx = frame.width / f.clientWidth;
    const sy = frame.height / f.clientHeight;
    const hit = d.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return {
      before: move.getAttribute("data-mc-offset-x") + "," + move.getAttribute("data-mc-offset-y"),
      coverKey: cover.getAttribute("data-mc-drag-id"),
      hitKey: hit?.closest("[data-mc-drag-id]")?.getAttribute("data-mc-drag-id") || "",
      fromX: frame.left + (r.left + r.width / 2) * sx,
      fromY: frame.top + (r.top + r.height / 2) * sy,
      startX: parseFloat(move.getAttribute("data-mc-offset-x")) || 0,
      startY: parseFloat(move.getAttribute("data-mc-offset-y")) || 0,
      deltaX: 30 / sx,
      deltaY: 20 / sy,
      key,
    };
  }, { idx: htmlIdx, key: htmlAfter.key });
  const transparentResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" &&
    r.status() === 200, { timeout: 8000 }).then(() => true).catch(() => false);
  await page.mouse.move(transparentHit.fromX, transparentHit.fromY);
  await page.mouse.down();
  await page.mouse.move(transparentHit.fromX + 30, transparentHit.fromY + 20, { steps: 6 });
  await page.mouse.up();
  const transparentDragged = await transparentResponse && await page.evaluate(async ({ idx, key, startX, startY, deltaX, deltaY, before }) => {
    const st = await (await fetch("/api/state")).json();
    const offsets = st.spec.scenes[idx].element_offsets || {};
    return {
      moved: offsets[key] && Math.abs(offsets[key].x - startX - deltaX) < 1 &&
          Math.abs(offsets[key].y - startY - deltaY) < 1,
      coverMoved: !!offsets[`html-${idx}-999`],
      before,
    };
  }, { idx: htmlIdx, key: transparentHit.key, startX: transparentHit.startX,
      startY: transparentHit.startY, deltaX: transparentHit.deltaX,
      deltaY: transparentHit.deltaY, before: transparentHit.before });
  await page.evaluate(({ idx }) => {
    document.querySelector("#pv").contentDocument
        .querySelector(`#scene-${idx} [data-mc-drag-id="html-${idx}-999"]`)?.remove();
  }, { idx: htmlIdx });
  if (transparentHit.hitKey !== transparentHit.coverKey || !transparentDragged.moved ||
      transparentDragged.coverMoved) {
    fail(`不可见图层拦截拖拽：${JSON.stringify({ transparentHit, transparentDragged })}`);
  } else ok("不可见图层不拦截下层可见元素拖拽");
  await page.click("#tab-templates");
  await page.waitForTimeout(250);

  const beforeLottieInsert = await page.evaluate(async () => {
    const st = await (await fetch("/api/state")).json();
    return st.spec.scenes.length;
  });
  await page.evaluate(() => {
    window.__lottieInsertLoads = 0;
    document.querySelector("#pv").addEventListener("load", () => {
      window.__lottieInsertLoads += 1;
    }, { once: true });
  });
  await page.locator("#templates-panel .tpl-card", { hasText: "lottie-pulse" })
    .locator("button").click();
  await page.waitForFunction(async (count) => {
    const st = await (await fetch("/api/state")).json();
    return st.spec.scenes.length === count && st.spec.scenes.at(-1)?.type === "lottie";
  }, beforeLottieInsert + 1, { timeout: 15000 });
  const lottieReady = await page.waitForFunction((idx) => {
    const clip = document.querySelector(`.tl-lane .clip.scene[data-idx="${idx}"]`);
    const w = document.querySelector("#pv").contentWindow;
    return !!clip && clip.classList.contains("sel") &&
        w.__mcStudioAPI && typeof w.__mcLottieSeek === "function" &&
        w.document.querySelector(`#scene-${idx} .scene-lottie-host svg`);
  }, beforeLottieInsert, { timeout: 10000 }).then(() => true).catch(() => false);
  if (!lottieReady) fail("Lottie 插入后主预览未加载播放器或未选中新场景");
  else ok("Lottie 插入后主预览加载 SVG 播放器并选中新场景");
  await page.waitForFunction(() => window.__lottieInsertLoads > 0, null, { timeout: 10000 });
  const lottieOffset = await page.evaluate((idx) => {
    const doc = document.querySelector("#pv").contentDocument;
    const scene = doc.getElementById(`scene-${idx}`).getBoundingClientRect();
    const svg = doc.querySelector(`#scene-${idx} .scene-lottie-host svg`).getBoundingClientRect();
    return {
      x: svg.x + svg.width / 2 - scene.x - scene.width / 2,
      y: svg.y + svg.height / 2 - scene.y - scene.height / 2,
    };
  }, beforeLottieInsert);
  if (Math.abs(lottieOffset.x) >= 1 || Math.abs(lottieOffset.y) >= 1) {
    fail(`Lottie 主预览未居中：偏移 (${lottieOffset.x.toFixed(1)}, ${lottieOffset.y.toFixed(1)})`);
  } else ok("Lottie 主预览 SVG 与场景居中对齐");
  const lottieHit = await page.evaluate((idx) => {
    const doc = document.querySelector("#pv").contentDocument;
    const host = doc.querySelector(`#scene-${idx} .scene-lottie-host`);
    const r = host.getBoundingClientRect();
    const hit = doc.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return !!hit && !!hit.closest(".scene-lottie-host");
  }, beforeLottieInsert);
  if (!lottieHit) fail("Lottie 场景起点仍被其他场景层截获");
  else ok("Lottie 场景起点可命中元素宿主");
  const dragTime = await page.evaluate(async (idx) => {
    const st = await (await fetch("/api/state")).json();
    const at = st.scenes[idx].start + 1;
    const w = document.querySelector("#pv").contentWindow;
    w.__mcStudioAPI.pause();
    w.__mcStudioAPI.seek(at);
    return at;
  }, beforeLottieInsert);
  await page.waitForFunction((at) => {
    const api = document.querySelector("#pv").contentWindow.__mcStudioAPI;
    return api && Math.abs(api.state().time - at) < 0.03;
  }, dragTime, { timeout: 5000 });
  const previewUrlBefore = await page.evaluate(() => {
    window.__lottieFrameLoads = 0;
    document.querySelector("#pv").addEventListener("load", () => {
      window.__lottieFrameLoads += 1;
    });
    return document.querySelector("#pv").contentWindow.location.href;
  });
  const dragGeometry = await page.evaluate((idx) => {
    const frame = document.querySelector("#pv");
    const fr = frame.getBoundingClientRect();
    const doc = frame.contentDocument;
    const scene = doc.getElementById(`scene-${idx}`).getBoundingClientRect();
    const host = doc.querySelector(`#scene-${idx} .scene-lottie-host`).getBoundingClientRect();
    const sx = fr.width / frame.clientWidth;
    const sy = fr.height / frame.clientHeight;
    return {
      fromX: fr.left + (host.left + host.width / 2) * sx,
      fromY: fr.top + (host.top + host.height / 2) * sy,
      toX: fr.left + (scene.left + scene.width * 0.25) * sx,
      toY: fr.top + (scene.top + scene.height * 0.60) * sy,
    };
  }, beforeLottieInsert);
  const dragResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" &&
    r.status() === 200, { timeout: 8000 }).then(() => true).catch(() => false);
  await page.mouse.move(dragGeometry.fromX, dragGeometry.fromY);
  await page.mouse.down();
  await page.mouse.move(dragGeometry.toX, dragGeometry.toY, { steps: 8 });
  await page.mouse.up();
  const dragRecomposed = await dragResponse;
  const dragged = dragRecomposed && await page.evaluate(async (idx) => {
    const st = await (await fetch("/api/state")).json();
    const scene = st.spec.scenes[idx];
    return scene?.type === "lottie" &&
        Math.abs(scene.x - 0.25) < 0.02 && Math.abs(scene.y - 0.60) < 0.02;
  }, beforeLottieInsert);
  if (!dragged) fail("鼠标拖拽 Lottie 后未将位置写回 spec");
  else ok("鼠标拖拽 Lottie 写回归一化位置");
  await page.waitForTimeout(250);
  const keptTime = await page.waitForFunction(({ at, oldUrl }) => {
    const frame = document.querySelector("#pv");
    const w = frame.contentWindow;
    return w.location.href === oldUrl && w.__mcStudioAPI &&
        Math.abs(w.__mcStudioAPI.state().time - at) < 0.05;
  }, { at: dragTime, oldUrl: previewUrlBefore },
     { timeout: 10000 }).then(() => true).catch(() => false);
  const lottieFrameStable = await page.evaluate(() =>
    window.__lottieFrameLoads === 0);
  if (!keptTime || !lottieFrameStable) {
    const detail = await page.evaluate(({ at, oldUrl }) => {
      const w = document.querySelector("#pv").contentWindow;
      return { at, oldUrl, url: w.location.href, time: w.__mcStudioAPI.state().time,
        frameLoads: window.__lottieFrameLoads };
    }, { at: dragTime, oldUrl: previewUrlBefore });
    fail(`Lottie 拖拽重组后播放头跳转或预览重载闪烁：${JSON.stringify(detail)}`);
  } else ok("Lottie 拖拽重组后保留当前播放时间");
  const draggedOffset = await page.evaluate((idx) => {
    const doc = document.querySelector("#pv").contentDocument;
    const scene = doc.getElementById(`scene-${idx}`).getBoundingClientRect();
    const host = doc.querySelector(`#scene-${idx} .scene-lottie-host`).getBoundingClientRect();
    return {
      x: (host.left + host.width / 2 - scene.left) / scene.width - 0.25,
      y: (host.top + host.height / 2 - scene.top) / scene.height - 0.60,
    };
  }, beforeLottieInsert);
  if (Math.abs(draggedOffset.x) >= 0.02 || Math.abs(draggedOffset.y) >= 0.02) {
    fail(`Lottie 拖拽后宿主位置不符：偏移 (${draggedOffset.x.toFixed(3)}, ${draggedOffset.y.toFixed(3)})`);
  } else ok("Lottie 拖拽后主预览宿主与目标位置一致");
  await page.reload({ waitUntil: "networkidle" });
  const persisted = await page.evaluate(async (idx) => {
    const st = await (await fetch("/api/state")).json();
    const scene = st.spec.scenes[idx];
    return scene?.type === "lottie" &&
        Math.abs(scene.x - 0.25) < 0.02 && Math.abs(scene.y - 0.60) < 0.02;
  }, beforeLottieInsert);
  if (!persisted) fail("刷新页面后 Lottie 拖拽位置丢失");
  else ok("Lottie 拖拽位置刷新后仍持久化");
  await page.waitForFunction((idx) => {
    const w = document.querySelector("#pv").contentWindow;
    return w.__mcStudioAPI &&
        w.document.querySelector(`#scene-${idx} .scene-lottie-host svg`);
  }, beforeLottieInsert, { timeout: 10000 });
  await page.evaluate(async (idx) => {
    const st = await (await fetch("/api/state")).json();
    document.querySelector("#pv").contentWindow.__mcStudioAPI.seek(st.scenes[idx].start + 0.01);
  }, beforeLottieInsert);
  const lottieState = await page.evaluate(async (idx) => {
    const st = await (await fetch("/api/state")).json();
    const w = document.querySelector("#pv").contentWindow;
    return {
      specCount: st.spec.scenes.length,
      parsedCount: st.scenes.length,
      time: w.__mcStudioAPI.state().time,
      svg: w.document.querySelector(`#scene-${idx} .scene-lottie-host svg`).innerHTML,
    };
  }, beforeLottieInsert);
  if (lottieState.parsedCount !== lottieState.specCount) {
    fail(`Lottie 宿主被重复解析为场景：${lottieState.parsedCount} ≠ ${lottieState.specCount}`);
  } else ok("Lottie 宿主不重复占用时间轴场景");
  await page.click("#btn-play");
  await page.waitForTimeout(650);
  await page.click("#btn-play");
  const lottiePlayed = await page.evaluate(({ idx, before }) => {
    const w = document.querySelector("#pv").contentWindow;
    return {
      time: w.__mcStudioAPI.state().time,
      svg: w.document.querySelector(`#scene-${idx} .scene-lottie-host svg`).innerHTML,
      before,
    };
  }, { idx: beforeLottieInsert, before: lottieState.svg });
  if (lottiePlayed.time <= lottieState.time + 0.2) fail("Lottie 场景播放时钟未推进");
  else if (lottiePlayed.svg === lottiePlayed.before) fail("Lottie 播放时钟推进但 SVG 帧未变化");
  else ok("Lottie 主预览播放时 SVG 帧实际推进");

  const exportRace = await page.evaluate(async () => {
    const st = await (await fetch("/api/state")).json();
    const idx = st.spec.scenes.findIndex((sc) => sc.type === "html" &&
        sc.html.includes('id="html-move"'));
    const w = document.querySelector("#pv").contentWindow;
    w.__mcStudioAPI.seek(st.scenes[idx].start + 0.8);
    return { idx, at: st.scenes[idx].start + 0.8 };
  });
  await page.waitForFunction((at) => {
    const api = document.querySelector("#pv").contentWindow.__mcStudioAPI;
    return api && Math.abs(api.state().time - at) < 0.03;
  }, exportRace.at, { timeout: 5000 });
  const exportDrag = await page.evaluate((idx) => {
    const frame = document.querySelector("#pv");
    const fr = frame.getBoundingClientRect();
    const doc = frame.contentDocument;
    const target = doc.querySelector(`#scene-${idx} #html-move`).getBoundingClientRect();
    const sx = fr.width / frame.clientWidth;
    const sy = fr.height / frame.clientHeight;
    return {
      fromX: fr.left + (target.left + target.width / 2) * sx,
      fromY: fr.top + (target.top + target.height / 2) * sy,
      toX: fr.left + (target.left + target.width / 2 + 40) * sx,
      toY: fr.top + (target.top + target.height / 2 + 30) * sy,
    };
  }, exportRace.idx);
  let recomposeFinished = false;
  let bakeBeforeRecompose = false;
  await page.route("**/api/recompose", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 1000));
    await route.continue();
    recomposeFinished = true;
  });
  await page.route("**/api/bake", async (route) => {
    bakeBeforeRecompose = !recomposeFinished;
    await route.fulfill({ json: { job: 987654 } });
  });
  await page.route("**/api/job*", async (route) => {
    await route.fulfill({ json: {
      id: 987654, running: false, rc: 0, elapsed: 0,
      out: "/tmp/xmedia-export-race.mp4", tail: "",
    } });
  });
  const delayedRecompose = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" &&
    r.status() === 200, { timeout: 8000 });
  await page.mouse.move(exportDrag.fromX, exportDrag.fromY);
  await page.mouse.down();
  await page.mouse.move(exportDrag.toX, exportDrag.toY, { steps: 6 });
  await page.mouse.up();
  await page.click("#btn-bake");
  await page.click("#exp-go");
  await delayedRecompose;
  await page.waitForFunction(() =>
    document.querySelector("#exp-progress-text")?.textContent.includes("导出完成"),
  null, { timeout: 5000 });
  if (bakeBeforeRecompose) fail("导出在拖拽重组完成前启动，会使用旧契约丢失元素位移");
  else ok("导出等待拖拽重组完成，使用最新元素位置");
  await page.unroute("**/api/recompose");
  await page.unroute("**/api/bake");
  await page.unroute("**/api/job*");
  await page.click("#exp-x");

  await page.click("#btn-bake");
  if (!(await page.locator("#exp-panel.open").count())) fail("导出面板未打开");
  else ok("导出面板打开");
  await page.screenshot({ path: join(outDir, "e2e-04-export.png") });
  await page.click("#exp-x");

  await page.click("#btn-import");
  if (!(await page.locator("#imp-panel.open").count())) fail("导入面板未打开");
  else ok("导入面板打开");
  await page.screenshot({ path: join(outDir, "e2e-05-import.png") });
  await page.mouse.click(10, 10); // dialog ::backdrop 点击关闭

  // 5. 右侧文件 Tab → compositions 目录（替代原 Storyboard 网格）
  await page.click("#rtab-files");
  await page.waitForTimeout(300);
  await page.locator("#files-grid .file-card", { hasText: "compositions" }).click();
  await page.waitForTimeout(400);
  const compCards = await page.locator("#files-grid .file-card").count();
  const apiSceneCount = await page.evaluate(async () => {
    const st = await (await fetch("/api/state")).json();
    return (st.scenes || []).length;
  });
  if (compCards !== apiSceneCount) fail(`compositions 卡数 ${compCards} ≠ 场景数 ${apiSceneCount}`);
  else ok(`compositions 目录网格 ${compCards} 张（与 /api/state 一致）`);
  await page.screenshot({ path: join(outDir, "e2e-06-compositions.png") });
  await page.locator("#files-grid .file-card").first().click();
  await page.waitForTimeout(250);
  const cardSel = await page.locator("#files-grid .file-card.playing").count();
  if (!cardSel) fail("点 compositions 卡片后未选中");
  else ok("点 compositions 卡片选中该镜（Inspector 联动）");

  // 6. /api/state 可用
  const state = await page.evaluate(async () => {
    const r = await fetch("/api/state");
    return r.json();
  });
  if (!state.spec || !("scenes" in state)) fail("/api/state 结构异常");
  else ok(`/api/state: ${state.scenes.length} 场景 / ${state.duration}s`);

  if (errors.length) {
    fail(`控制台 ${errors.length} 条 error: ${errors[0]}${badResponses.length ? ` (${badResponses.join(", ")})` : ""}`);
  } else {
    ok("控制台零 error");
  }

  // 7. 回归：点"导入到时间轴"必须真正执行。无效目录应给出明确错误，
  // 不能因引用不存在的 DOM id 抛 TypeError 而静默无反应（放最后避免干扰其它步骤）。
  await page.click("#btn-import");
  await page.fill("#imp-dir", "/__xmedia_no_such_dir_for_e2e__");
  await page.click("#imp-go");
  await page.waitForFunction(() => {
    const el = document.querySelector("#imp-status");
    return el && /导入失败|不存在|找不到|failed/i.test(el.textContent);
  }, null, { timeout: 8000 }).then(
    () => ok("点导入到时间轴后给出明确失败提示（非静默无反应）"),
    () => fail("点导入到时间轴无反馈（疑似 JS 异常或 id 失配）"));
} finally {
  if (originalSpec) {
    const restored = await page.request.post(`${BASE_URL}/api/recompose`, {
      data: { spec: originalSpec, no_sfx: true },
    });
    const result = await restored.json();
    if (!restored.ok() || !result.ok) {
      fail(`E2E spec 恢复失败：${JSON.stringify(result)}`);
    }
    const restoredState = await (await page.request.get(`${BASE_URL}/api/state`)).json();
    if (restoredState.spec.scenes.length !== originalSpec.scenes.length) {
      fail(`E2E spec 未恢复：${restoredState.spec.scenes.length} ≠ ${originalSpec.scenes.length}`);
    }
  }
  await browser.close();
}
console.log(process.exitCode ? "e2e: FAIL" : "e2e: PASS");
