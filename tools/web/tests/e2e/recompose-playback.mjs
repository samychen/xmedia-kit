#!/usr/bin/env node
// 回归：播放中重组（拖拽写回 / 手动重组）后预览必须恢复推进并切换场景，
// 不得停在首场景最后一帧。ENGINE=webkit|chromium 差分（Safari 引擎层）。
// 依赖 8121 夹具服务（3 场景：主轨 0-2 / 4-6，叠加轨 2-4）。
import { chromium, webkit } from "playwright";

const BASE_URL = process.env.BASE_URL || "http://127.0.0.1:8121";
const engine = process.env.ENGINE || "webkit";
const browser = await (engine === "webkit" ? webkit : chromium).launch(
  process.env.CHROMIUM_PATH && engine === "chromium"
    ? { executablePath: process.env.CHROMIUM_PATH } : {},
);
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const errors = [];
page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
page.on("pageerror", (e) => errors.push(String(e)));

let checks = 0;
function assert(value, message) {
  if (!value) throw new Error(`[${engine}] ${message}`);
  checks++;
  console.log(`  ok[${checks}] ${message}`);
}
const sample = () => page.evaluate(() => {
  const w = document.querySelector("#pv").contentWindow;
  const st = w.__mcStudioAPI ? w.__mcStudioAPI.state() : null;
  const vis = st ? Array.from(w.document.querySelectorAll(".scene")).map((el) =>
    `${el.id}:${el.style.visibility || getComputedStyle(el).visibility}`) : [];
  return { t: st ? st.time : null, playing: st ? st.playing : null,
    parentPlaying: typeof playing !== "undefined" ? playing : null, vis };
});
async function waitPlaying(target, timeout = 8000) {
  await page.waitForFunction((tg) => {
    const w = document.querySelector("#pv").contentWindow;
    const st = w.__mcStudioAPI && w.__mcStudioAPI.state();
    return st && st.playing && st.time >= tg;
  }, target, { timeout });
}

try {
  // 夹具重置：拖拽写回会改 /tmp/xmedia-e2e-spec.json，先恢复已知状态
  // （主轨 0-2 / 4-6，叠加轨 2-4，总长 6s），保证断言窗口确定。
  const fixtureSpec = {
    composition: { id: "visual-check", format: "9:16", fps: 30 },
    scenes: [
      { type: "title", text: "One", duration: 2, bg: "#101020",
        animation: "none", transition: "none" },
      { type: "title", text: "Two", duration: 2, bg: "#1a1a2e",
        animation: "none", transition: "none", track: 2, start: 2 },
      { type: "title", text: "Three", duration: 2, bg: "#101020",
        animation: "none", transition: "none", start: 4 },
    ],
  };
  const resetResp = await page.request.post(`${BASE_URL}/api/recompose`,
    { data: { spec: fixtureSpec, no_sfx: true } });
  if (!resetResp.ok()) throw new Error("fixture reset failed");
  await page.goto(BASE_URL + "/", { waitUntil: "networkidle" });
  await page.waitForFunction(() =>
    document.querySelectorAll(".tl-lane .clip.scene").length >= 3);

  // —— 路径 A：播放中拖拽写回（recomposeDraggedScene 带 playback 恢复）——
  await page.click("#btn-play");
  await waitPlaying(0.8);
  const drag = await page.locator('.clip.scene[data-idx="1"]').evaluate((el) => {
    const r = el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2,
      toX: r.left + r.width / 2 + 0.5 * tlPPS };
  });
  const resp = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" &&
    r.status() === 200, { timeout: 10000 });
  await page.mouse.move(drag.x, drag.y);
  await page.mouse.down();
  await page.mouse.move(drag.toX, drag.y, { steps: 8 });
  await page.mouse.up();
  await resp;
  await page.waitForFunction(() =>
    !document.querySelector(".clip.scene.dragging"));
  // 重组重载后必须恢复播放并推进过首场景边界（2s），场景可见性随之切换。
  await waitPlaying(2.6, 10000);
  let s = await sample();
  assert(s.playing && s.t >= 2.6,
    `拖拽重组后播放恢复推进 t=${s.t.toFixed(2)}（不得停在首场景末帧）`);
  assert(s.vis.some((v) => v.startsWith("scene-1:visible")),
    `拖拽重组后叠加场景可见 ${s.vis.join(" ")}`);
  await page.evaluate(() => {
    const w = document.querySelector("#pv").contentWindow;
    w.__mcStudioAPI.pause();
  });

  // —— 路径 B：播放中手动重组（btn-recompose）——既有语义是重组后暂停
  // 待确认；回归点是预览不得卡死：再按播放必须正常起播并推进过首场景。
  await page.evaluate(() => {
    const w = document.querySelector("#pv").contentWindow;
    w.__mcStudioAPI.seek(0);
  });
  await page.click("#btn-play");
  await waitPlaying(0.8);
  await page.click("#btn-recompose");
  await page.waitForFunction(() => {
    const w = document.querySelector("#pv").contentWindow;
    return w.__mcStudioAPI && /t=\d+/.test(document.querySelector("#pv").src);
  }, null, { timeout: 10000 });
  await page.waitForTimeout(1500);
  await page.click("#btn-play");
  await waitPlaying(2.6, 10000);
  s = await sample();
  assert(s.playing && s.t >= 2.6,
    `手动重组后再播放正常推进 t=${s.t.toFixed(2)}（预览不得卡死）`);
  assert(s.vis.some((v) => v.startsWith("scene-1:visible") ||
    v.startsWith("scene-2:visible")),
    `手动重组后后续场景可见 ${s.vis.join(" ")}`);

  assert(errors.length === 0, `零 console/page 错误（${errors.length})`);
  console.log(`PASS[${engine}] ${checks} checks`);
} catch (e) {
  const s = await sample().catch(() => null);
  console.error(`FAIL[${engine}]`, e.message, "last:", JSON.stringify(s));
  console.error("errors:", errors.slice(0, 8));
  process.exitCode = 1;
} finally {
  await browser.close();
}