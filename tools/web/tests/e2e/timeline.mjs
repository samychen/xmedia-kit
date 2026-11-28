#!/usr/bin/env node
import { chromium } from "playwright";

const BASE_URL = process.env.BASE_URL || "http://127.0.0.1:8121";
const browser = await chromium.launch(
  process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {},
);
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const errors = [];
page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
page.on("pageerror", (e) => errors.push(String(e)));

let checks = 0;
function assert(value, message) {
  if (!value) throw new Error(message);
  checks++;
  console.log(`  ok[${checks}] ${message}`);
}
async function state() {
  return page.evaluate(async () => (await (await fetch("/api/state")).json()));
}
async function recompose(spec) {
  const response = await page.request.post(`${BASE_URL}/api/recompose`, {
    data: { spec, no_sfx: true },
  });
  const body = await response.json();
  if (!response.ok() || !body.ok) throw new Error(`recompose failed: ${JSON.stringify(body)}`);
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForFunction(() => document.querySelectorAll(".tl-lane .clip.scene").length > 0);
}
async function assertPreviewShowsSelection(message) {
  try {
    await page.waitForFunction(() => {
      const w = document.querySelector("#pv").contentWindow;
      const selected = state.spec.scenes[selIdx];
      return selected && Array.from(w.document.querySelectorAll(".scene"))
        .some((el) => getComputedStyle(el).visibility !== "hidden" &&
          el.textContent.trim().replace(/\s+/g, " ").includes(selected.text));
    }, null, { timeout: 5000 });
  } catch (error) {
    const diagnostic = await page.evaluate(() => {
      const frame = document.querySelector("#pv");
      const w = frame.contentWindow;
      return {
        selected: state.spec.scenes[selIdx]?.text,
        selectedMeta: state.scenes[selIdx],
        selection: Array.from(tlSelected),
        primary: selIdx,
        frameUrl: frame.src,
        previewTime: w.__mcStudioAPI?.state().time,
        scenes: Array.from(w.document.querySelectorAll(".scene")).map((el) => ({
          id: el.id,
          text: el.textContent.trim().replace(/\s+/g, " "),
          visibility: getComputedStyle(el).visibility,
          opacity: getComputedStyle(el).opacity,
        })),
      };
    });
    throw new Error(`${message} 超时：${JSON.stringify(diagnostic)}`, { cause: error });
  }
  const preview = await page.evaluate(() => ({
    selected: state.spec.scenes[selIdx].text,
    visible: Array.from(document.querySelector("#pv").contentDocument.querySelectorAll(".scene"))
      .filter((el) => getComputedStyle(el).visibility !== "hidden")
      .map((el) => el.textContent.trim().replace(/\s+/g, " ")),
  }));
  assert(preview.visible.some((text) => text.includes(preview.selected)),
    `${message}（预览 ${preview.visible.join(",")}，选中 ${preview.selected}）`);
}
function fixture(scenes) {
  return {
    schema_version: "1.0",
    composition: { id: "timeline-e2e", format: "9:16", fps: 30 },
    background: "#0a0a1a",
    scenes,
    captions: { enabled: false },
  };
}
const title = (text, duration = 2) => ({
  type: "title", text, duration, bg: "#1a1a2e",
  animation: "none", transition: "none",
});

let original;
try {
  await page.goto(BASE_URL, { waitUntil: "networkidle" });
  original = (await state()).spec;
  assert(original && Array.isArray(original.scenes), "读取原始 spec 用于测试后恢复");

  await recompose(fixture([
    title("One"), title("Two"), title("Three"), title("Four"),
  ]));

  assert(await page.locator(".clip-add").count() === 0,
    "时间轴片段边缘不渲染新增 + 控件");
  const connected = await page.locator('.tl-lane[data-kind="scene"][data-track="0"] .clip.scene')
    .evaluateAll((els) => els.slice(0, 2).map((el) => {
      const r = el.getBoundingClientRect();
      return { left: r.left, right: r.right, joinedLeft: el.classList.contains("joined-left"),
        joinedRight: el.classList.contains("joined-right") };
    }));
  assert(Math.abs(connected[0].right - connected[1].left) < 0.6 &&
    connected[0].joinedRight && connected[1].joinedLeft,
    `相邻主轨片段前后直接连接（实际 ${JSON.stringify(connected)}）`);

  await page.locator('.clip.scene[data-idx="0"]').click();
  await page.locator('.clip.scene[data-idx="2"]').click({ modifiers: ["Shift"] });
  let selected = await page.locator(".tl-lane .clip.scene.sel").count();
  assert(selected === 2, "Shift 点击追加选择");
  await page.locator('.clip.scene[data-idx="0"]').click({ modifiers: ["Alt"] });
  selected = await page.locator(".tl-lane .clip.scene.sel").count();
  assert(selected === 1 && await page.locator('.clip.scene[data-idx="2"]').evaluate((el) => el.classList.contains("sel")),
    "Alt 点击减选");
  await page.locator('.clip.scene[data-idx="0"]').click({ modifiers: ["Shift"] });
  await page.keyboard.up("Shift");
  await page.keyboard.up("Alt");
  await page.keyboard.up("Meta");
  await page.keyboard.up("Control");

  await page.click("#tl-marquee-mode");
  const boxes = await page.locator(".tl-lane .clip.scene").evaluateAll((els) =>
    els.slice(0, 2).map((el) => {
      const r = el.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom };
    }));
  await page.mouse.move((boxes[0].left + boxes[0].right) / 2, boxes[0].top + 4);
  await page.mouse.down();
  await page.mouse.move(boxes[1].right - 1, boxes[1].bottom - 4, { steps: 8 });
  await page.mouse.up();
  selected = await page.locator(".tl-lane .clip.scene.sel").count();
  assert(selected === 2, "框选工具按片段矩形交叠选择多个场景");
  const marqueeSelection = await page.evaluate(() => Array.from(tlSelected).sort((a, b) => a - b));
  assert(marqueeSelection.join(",") === "0,1",
    `框选替换为框内片段（实际 ${marqueeSelection.join(",")}）`);
  await page.click("#tl-marquee-mode");

  const drag = await page.locator('.clip.scene[data-idx="0"]').evaluate((el) => {
    const r = el.getBoundingClientRect();
    const last = document.querySelector('.clip.scene[data-idx="3"]').getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2, toX: last.right + 48 };
  });
  const groupResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.mouse.move(drag.x, drag.y);
  await page.mouse.down();
  await page.mouse.move(drag.toX, drag.y, { steps: 10 });
  await page.mouse.up();
  await groupResponse;
  await page.waitForFunction(() => state.spec.scenes.map((sc) => sc.text).join(",") ===
    "Three,Four,One,Two");
  const groupOrder = (await state()).spec.scenes.map((sc) => sc.text);
  assert(groupOrder.join(",") === "Three,Four,One,Two",
    `同轨多选片段可整组重排且顺序持久化（实际 ${groupOrder.join(",")}）`);
  const groupSelection = await page.evaluate(() => ({
    selected: Array.from(tlSelected).sort((a, b) => a - b),
    primary: selIdx,
  }));
  assert(groupSelection.selected.join(",") === "2,3" && groupSelection.primary === 2,
    `组拖拽重组后保留多选与主选中项（实际 ${groupSelection.selected} / ${groupSelection.primary}）`);
  await assertPreviewShowsSelection("组拖拽后预览显示主选中片段");

  await page.locator('.clip.scene[data-idx="0"]').click();
  const singleDrag = await page.locator('.clip.scene[data-idx="0"]').evaluate((el) => {
    const r = el.getBoundingClientRect();
    const last = document.querySelector('.clip.scene[data-idx="3"]').getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2, toX: last.right + 48 };
  });
  const singleResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.mouse.move(singleDrag.x, singleDrag.y);
  await page.mouse.down();
  await page.mouse.move(singleDrag.toX, singleDrag.y, { steps: 10 });
  await page.mouse.up();
  await singleResponse;
  await page.waitForFunction(() => state.spec.scenes.map((sc) => sc.text).join(",") ===
    "Four,One,Two,Three");
  const singleOrder = (await state()).spec.scenes.map((sc) => sc.text);
  assert(singleOrder.join(",") === "Four,One,Two,Three",
    `单片段拖拽重排顺序持久化（实际 ${singleOrder.join(",")}）`);
  await assertPreviewShowsSelection("单片段拖拽后预览显示主选中片段");

  await page.click("#tl-range-mode");
  const rangeBox = await page.locator('.clip.scene[data-idx="2"]').evaluate((el) => {
    const r = el.getBoundingClientRect();
    return { x1: r.left + r.width * 0.2, x2: r.left + r.width * 0.8, y: r.top + r.height / 2 };
  });
  await page.mouse.move(rangeBox.x1, rangeBox.y);
  await page.mouse.down();
  await page.mouse.move(rangeBox.x2, rangeBox.y, { steps: 8 });
  await page.mouse.up();
  const range = await page.evaluate(() => ({ value: tlRange, hidden: document.querySelector("#tl-range-box").hidden }));
  assert(range.value && range.value.b - range.value.a > 0.5 && !range.hidden,
    "区间工具可直接从片段上拖出有效区间");
  await page.click("#tl-range-mode");
  await page.click("#tl-range-clear");

  await page.click("#btn-play");
  await page.waitForTimeout(250);
  await page.locator("#timeline").evaluate((el) => {
    el.dispatchEvent(new WheelEvent("wheel", {
      bubbles: true, cancelable: true, shiftKey: true, deltaY: 120,
    }));
  });
  const follow = await page.evaluate(() => ({
    enabled: tlFollow,
    label: document.querySelector("#tl-follow").textContent,
  }));
  assert(!follow.enabled && follow.label === "已暂停", "手动横向滚动暂停播放头自动跟随");
  await page.click("#tl-follow");
  assert(await page.evaluate(() => tlFollow), "跟随开关可恢复自动跟随");
  await page.click("#btn-play");

  await recompose(fixture([
    title("Main", 4),
    { ...title("Overlay", 4), track: 2, start: 1 },
  ]));
  await page.evaluate(() => document.querySelector("#pv").contentWindow.__mcStudioAPI.seek(2.5));
  await page.waitForFunction(() => Math.abs(document.querySelector("#pv").contentWindow.__mcStudioAPI.state().time - 2.5) < 0.03);
  await page.locator('.clip.scene[data-idx="1"]').click();
  const splitResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.keyboard.press("s");
  await splitResponse;
  const overlay = (await state()).spec.scenes.filter((sc) => sc.track === 2);
  assert(overlay.length === 2 && overlay[0].start === 1 && overlay[1].start === 2.5,
    "叠加轨切割后半段继承轨道与绝对起点");

  await recompose(fixture([title("First"), title("Second"), title("Third")]));
  const leftTrim = await page.locator('.clip.scene[data-idx="1"] .trim.left').evaluate((el) => {
    const r = el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  });
  const trimResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.mouse.move(leftTrim.x, leftTrim.y);
  await page.mouse.down();
  await page.mouse.move(leftTrim.x + 28, leftTrim.y, { steps: 6 });
  await page.mouse.up();
  await trimResponse;
  const trimmed = (await state()).spec.scenes[1];
  assert(trimmed.start === undefined && trimmed.duration < 2 && trimmed.duration > 0,
    "顺序主轨左缘裁剪不产生负起点或伪绝对定位");

  await recompose(fixture([title("One"), title("Two"), title("Three")]));
  const gapFrameSrc = await page.locator("#pv").getAttribute("src");
  await page.click("#tl-add-track");
  await page.evaluate(() => { tlSnap = false; });
  const gapDrag = await page.evaluate(() => {
    const clip = document.querySelector('.clip.scene[data-idx="1"]');
    const target = document.querySelector('.tl-lane[data-kind="scene"][data-track="1"]');
    const r = clip.getBoundingClientRect();
    const tr = target.getBoundingClientRect();
    return { fromX: r.left + r.width / 2, fromY: r.top + r.height / 2,
      toX: r.left + r.width / 2, toY: tr.top + tr.height / 2 };
  });
  const gapResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.mouse.move(gapDrag.fromX, gapDrag.fromY);
  await page.mouse.down();
  await page.mouse.move(gapDrag.toX, gapDrag.toY, { steps: 10 });
  await page.mouse.up();
  await gapResponse;
  await page.waitForFunction((previousSrc) => {
    const frame = document.querySelector("#pv");
    const preview = frame.contentWindow;
    return frame.getAttribute("src") !== previousSrc && pendingApplied &&
      preview.document.readyState === "complete" && preview.__mcStudioAPI &&
      preview.document.querySelectorAll(".scene").length === 3;
  }, gapFrameSrc);
  const gapMoved = await page.evaluate(() => ({
    timeline: state.scenes.map((sc) => ({ text: sc.label, start: sc.start, dur: sc.dur })),
    spec: state.spec.scenes.map((sc) => ({ text: sc.text, track: sc.track || 0, start: sc.start })),
  }));
  assert(gapMoved.timeline.map((sc) => sc.start).join(",") === "0,2,4" &&
    gapMoved.spec[1].track === 1 && gapMoved.spec[2].start === 4,
    `第二个场景跨轨后第三个场景保留原绝对起点（实际 ${JSON.stringify(gapMoved)}）`);
  await page.evaluate(() => document.querySelector("#pv").contentWindow.__mcStudioAPI.seek(4.5));
  await page.waitForFunction(() => {
    const preview = document.querySelector("#pv").contentWindow;
    return Math.abs(preview.__mcStudioAPI.state().time - 4.5) < 0.03 &&
      Array.from(preview.document.querySelectorAll(".scene"))
        .some((el) => getComputedStyle(el).visibility !== "hidden" &&
          el.textContent.includes("Three"));
  });
  assert(await page.evaluate(() => Array.from(
    document.querySelector("#pv").contentDocument.querySelectorAll(".scene"))
    .some((el) => getComputedStyle(el).visibility !== "hidden" && el.textContent.includes("Three"))),
  "跨轨后预览仍在原绝对起点显示第三个场景");

  await recompose(fixture([
    title("One"), title("Two"), title("Three"), title("Four"),
  ]));
  const groupGapFrameSrc = await page.locator("#pv").getAttribute("src");
  await page.click("#tl-add-track");
  await page.locator('.clip.scene[data-idx="1"]').click();
  await page.locator('.clip.scene[data-idx="2"]').click({ modifiers: ["Shift"] });
  const groupGapDrag = await page.evaluate(() => {
    const clip = document.querySelector('.clip.scene[data-idx="1"]');
    const target = document.querySelector('.tl-lane[data-kind="scene"][data-track="1"]');
    const r = clip.getBoundingClientRect();
    const tr = target.getBoundingClientRect();
    return { fromX: r.left + r.width / 2, fromY: r.top + r.height / 2,
      toX: r.left + r.width / 2, toY: tr.top + tr.height / 2 };
  });
  const groupGapResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.mouse.move(groupGapDrag.fromX, groupGapDrag.fromY);
  await page.mouse.down();
  await page.mouse.move(groupGapDrag.toX, groupGapDrag.toY, { steps: 10 });
  await page.mouse.up();
  await groupGapResponse;
  await page.waitForFunction((previousSrc) => {
    const frame = document.querySelector("#pv");
    const preview = frame.contentWindow;
    return frame.getAttribute("src") !== previousSrc && pendingApplied &&
      preview.document.readyState === "complete" && preview.__mcStudioAPI &&
      preview.document.querySelectorAll(".scene").length === 4;
  }, groupGapFrameSrc);
  const groupGapMoved = await page.evaluate(() => ({
    starts: state.scenes.map((sc) => sc.start),
    tracks: state.spec.scenes.map((sc) => sc.track || 0),
    lastStart: state.spec.scenes[3].start,
    selected: Array.from(tlSelected).sort((a, b) => a - b),
    primary: selIdx,
  }));
  assert(groupGapMoved.starts.join(",") === "0,2,4,6" &&
    groupGapMoved.tracks.join(",") === "0,1,1,0" && groupGapMoved.lastStart === 6 &&
    groupGapMoved.selected.join(",") === "1,2" && groupGapMoved.primary === 2,
    `组跨轨拖拽保留后续缺口、多选与主选中项（实际 ${JSON.stringify(groupGapMoved)}）`);

  await recompose(fixture([
    title("Main", 4),
    { ...title("Overlay", 4), track: 2, start: 1 },
  ]));
  const overlayDrag = await page.evaluate(() => {
    const clip = document.querySelector('.clip.scene[data-idx="0"]');
    const lane = document.querySelector('.tl-lane[data-kind="scene"][data-track="2"]');
    const r = clip.getBoundingClientRect();
    const lr = lane.getBoundingClientRect();
    return {
      fromX: r.left + r.width / 2,
      fromY: r.top + r.height / 2,
      toX: lr.left + 2.5 * tlPPS + r.width / 2,
      toY: lr.top + lr.height / 2,
    };
  });
  const overlayResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.mouse.move(overlayDrag.fromX, overlayDrag.fromY);
  await page.mouse.down();
  await page.keyboard.down("Alt");
  await page.mouse.move(overlayDrag.toX, overlayDrag.toY, { steps: 10 });
  await page.mouse.up();
  await page.keyboard.up("Alt");
  await overlayResponse;
  await page.waitForFunction(() => state.spec.scenes[0].track === 2);
  const movedOverlay = (await state()).spec.scenes[0];
  assert(movedOverlay.start === 2.5,
    `单片段跨轨拖拽持久化绝对起点（实际 ${movedOverlay.start}s）`);
  await assertPreviewShowsSelection("叠加轨拖拽后预览显示主选中片段");

  await recompose(fixture([
    { ...title("A", 4), track: 2, start: 0 },
    { type: "title", text: "B", duration: 2, bg: "#1a1a2e",
      animation: "none", track: 2, start: 5 },
    { ...title("C", 2), track: 2, start: 7 },
  ]));
  await page.evaluate(() => { tlSnap = false; });
  const overlapDrag = await page.locator('.clip.scene[data-idx="1"]').evaluate((el) => {
    const r = el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2,
      dx: -(5 - 3.7) * tlPPS };
  });
  const overlapResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.mouse.move(overlapDrag.x, overlapDrag.y);
  await page.mouse.down();
  await page.mouse.move(overlapDrag.x + overlapDrag.dx, overlapDrag.y, { steps: 10 });
  await page.mouse.up();
  await overlapResponse;
  const moved = (await state()).spec.scenes;
  assert(Math.abs(moved[1].start - 3.7) < 0.02 && moved.length === 3 &&
    moved[0].start === 0 && moved[0].duration === 4 && moved[2].start === 7 &&
    moved[1].transition === undefined && moved[1].animation === "none",
    `拖拽重叠只改目标起点，不补转场、入场动画或后续空隙（实际 ${JSON.stringify(moved)}）`);
  assert(await page.locator('.tl-overlap[data-from="0"][data-to="1"]').count() === 0,
    "未显式配置转场的重叠不自动显示 fx 填充");
  await page.waitForFunction(() => {
    const preview = document.querySelector("#pv").contentWindow;
    return pendingApplied && preview.document.readyState === "complete" &&
      preview.__mcStudioAPI && preview.document.querySelectorAll(".scene").length === 3;
  });
  await page.evaluate(() => {
    const preview = document.querySelector("#pv").contentWindow;
    preview.__mcStudioAPI.pause();
    preview.__mcStudioAPI.seek(3.85);
  });
  await page.waitForFunction(() => {
    const preview = document.querySelector("#pv").contentWindow;
    return Math.abs(preview.__mcStudioAPI.state().time - 3.85) < 0.03;
  });
  const hardCutOpacity = await page.evaluate(() => [0, 1].map((idx) =>
    Number(getComputedStyle(document.querySelector("#pv").contentDocument
      .querySelector(`#scene-${idx}`)).opacity)));
  assert(hardCutOpacity.every((value) => value > 0.99),
    `拖拽重叠预览保持硬切，不自动淡化（实际 opacity ${hardCutOpacity}）`);

  await recompose(fixture([
    { ...title("A", 4), track: 2, start: 0 },
    { type: "title", text: "B", duration: 2, bg: "#1a1a2e",
      animation: "fade_in", transition: "fade", track: 2, start: 3.7 },
  ]));
  const fxTitle = await page.locator('.tl-overlap[data-from="0"][data-to="1"]').getAttribute("title");
  assert(fxTitle.includes("fade") && fxTitle.includes("0.30s"),
    `显式转场仍在重叠区域显示 fx 与实际转场窗宽（实际 ${fxTitle}）`);
  await page.waitForFunction(() => {
    const preview = document.querySelector("#pv").contentWindow;
    const timeline = preview.__timelines?.["timeline-e2e"];
    return timeline && timeline.getChildren(false, true, false)
      .some((tween) => Math.abs(tween.startTime() - 3.7) < 0.02);
  });
  const overlapSamples = [];
  for (const ratio of [0.2, 0.5, 0.8]) {
    const at = 3.7 + 0.3 * ratio;
    await page.evaluate((time) => document.querySelector("#pv").contentWindow.__mcStudioAPI.seek(time), at);
    await page.waitForFunction((time) => {
      const preview = document.querySelector("#pv").contentWindow;
      return Math.abs(preview.__mcStudioAPI.state().time - time) < 0.03 &&
        Array.from(preview.document.querySelectorAll(".scene"))
          .filter((el) => Number(getComputedStyle(el).opacity) > 0.2).length >= 2;
    }, at);
    overlapSamples.push(await page.evaluate(() =>
      [0, 1].map((idx) => Number(getComputedStyle(
        document.querySelector("#pv").contentDocument.querySelector(`#scene-${idx}`),
      ).opacity))));
  }
  const incoming = overlapSamples.map((sample) => sample[1]);
  const outgoing = overlapSamples.map((sample) => sample[0]);
  assert(incoming.every((value) => value > 0.2) &&
    incoming.at(-1) - incoming[0] > 0.15 && outgoing[0] - outgoing.at(-1) > 0.15,
    `预览在重叠窗多点真实交叉淡化（实际 opacity ${JSON.stringify(overlapSamples)}）`);

  await recompose(fixture([
    title("Main", 4),
    { ...title("Only", 2), track: 2, start: 1 },
    { ...title("Lower", 2), track: 3, start: 0 },
  ]));
  const collapseDrag = await page.evaluate(() => {
    const clip = document.querySelector('.clip.scene[data-idx="1"]');
    const source = document.querySelector('.tl-lane[data-kind="scene"][data-track="2"]');
    const target = document.querySelector('.tl-lane[data-kind="scene"][data-track="3"]');
    const r = clip.getBoundingClientRect();
    const sr = source.getBoundingClientRect();
    const tr = target.getBoundingClientRect();
    return { fromX: r.left + r.width / 2, fromY: r.top + r.height / 2,
      toX: tr.left + 3 * tlPPS + r.width / 2, toY: tr.top + tr.height / 2,
      sameY: Math.abs(sr.top - tr.top) > 1 };
  });
  const collapseResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.mouse.move(collapseDrag.fromX, collapseDrag.fromY);
  await page.mouse.down();
  await page.mouse.move(collapseDrag.toX, collapseDrag.toY, { steps: 10 });
  await page.mouse.up();
  await collapseResponse;
  await page.waitForFunction(async () => {
    const st = await (await fetch("/api/state")).json();
    return st.spec.scenes[1].track === 2 && st.spec.scenes[2].track === 2;
  });
  const collapsed = await page.evaluate(() => ({
    tracks: Array.from(document.querySelectorAll('.tl-lane[data-kind="scene"]'))
      .map((el) => Number(el.dataset.track)),
    scenes: state.spec.scenes.map((sc) => Number(sc.track || 0)),
  }));
  assert(collapseDrag.sameY && !collapsed.tracks.includes(3) &&
    collapsed.scenes.join(",") === "0,2,2",
    `拖走空轨唯一场景后轨道消失且下方索引减一（实际轨道 ${collapsed.tracks}）`);

  await recompose(fixture([
    title("Main", 4),
    { ...title("Only", 2), track: 1, start: 1 },
  ]));
  const lastTrackDrag = await page.evaluate(() => {
    const clip = document.querySelector('.clip.scene[data-idx="1"]');
    const source = document.querySelector('.tl-lane[data-kind="scene"][data-track="1"]');
    const target = document.querySelector('.tl-lane[data-kind="scene"][data-track="0"]');
    const r = clip.getBoundingClientRect();
    const tr = target.getBoundingClientRect();
    return { fromX: r.left + r.width / 2, fromY: r.top + r.height / 2,
      toX: tr.left + 5 * tlPPS, toY: tr.top + tr.height / 2,
      separate: Math.abs(source.getBoundingClientRect().top - tr.top) > 1 };
  });
  const lastTrackResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.mouse.move(lastTrackDrag.fromX, lastTrackDrag.fromY);
  await page.mouse.down();
  await page.mouse.move(lastTrackDrag.toX, lastTrackDrag.toY, { steps: 10 });
  await page.mouse.up();
  await lastTrackResponse;
  await page.waitForFunction(async () => {
    const st = await (await fetch("/api/state")).json();
    return st.spec.scenes[1].start === undefined && !st.spec.scenes[1].track;
  });
  const lastTrackRemoved = await page.locator('.tl-lane[data-kind="scene"][data-track="1"]').count();
  assert(lastTrackDrag.separate && lastTrackRemoved === 0,
    "唯一叠加轨拖回主轨后空轨真正消失而不是立即重建占位轨");

  await recompose(fixture([
    title("One"), title("Two"), title("Three"),
    { ...title("Overlay", 2), track: 1, start: 0 },
  ]));
  await page.evaluate(() => { tlSnap = false; });
  const downBefore = await page.evaluate(() => ({
    captionTop: document.querySelector('.tl-lane[data-kind="caption"]').getBoundingClientRect().top,
    bgmTop: document.querySelector('.tl-lane[data-kind="bgm"]').getBoundingClientRect().top,
    sceneTracks: Array.from(document.querySelectorAll('.tl-lane[data-kind="scene"]'))
      .map((el) => Number(el.dataset.track)),
  }));
  const downDrag = await page.evaluate(() => {
    const clip = document.querySelector('.clip.scene[data-idx="1"]');
    const caption = document.querySelector('.tl-lane[data-kind="caption"]');
    const r = clip.getBoundingClientRect();
    const cr = caption.getBoundingClientRect();
    return { fromX: r.left + r.width / 2, fromY: r.top + r.height / 2,
      toX: r.left + r.width / 2, toY: cr.top + cr.height / 2 };
  });
  const downFrameSrc = await page.locator("#pv").getAttribute("src");
  const downResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.mouse.move(downDrag.fromX, downDrag.fromY);
  await page.mouse.down();
  await page.mouse.move(downDrag.toX, downDrag.toY, { steps: 12 });
  await page.mouse.up();
  await downResponse;
  await page.waitForFunction((previousSrc) => {
    const frame = document.querySelector("#pv");
    const preview = frame.contentWindow;
    return frame.getAttribute("src") !== previousSrc && pendingApplied &&
      preview.document.readyState === "complete" && preview.__mcStudioAPI &&
      preview.document.querySelectorAll(".scene").length === 4;
  }, downFrameSrc);
  const downAfter = await page.evaluate(() => ({
    captionTop: document.querySelector('.tl-lane[data-kind="caption"]').getBoundingClientRect().top,
    bgmTop: document.querySelector('.tl-lane[data-kind="bgm"]').getBoundingClientRect().top,
    sceneTracks: Array.from(document.querySelectorAll('.tl-lane[data-kind="scene"]'))
      .map((el) => Number(el.dataset.track)),
    starts: state.scenes.slice(0, 3).map((sc) => sc.start),
    tracks: state.spec.scenes.map((sc) => sc.track || 0),
  }));
  assert(downBefore.sceneTracks.join(",") === "0,1" &&
    downAfter.sceneTracks.includes(2) && downAfter.tracks[1] === 2 &&
    downAfter.starts.join(",") === "0,2,4",
    `向下拖过最后一条已占用场景轨创建新叠加轨且其余片段起点不变（前 ${JSON.stringify(downBefore.sceneTracks)} → 后 ${JSON.stringify(downAfter)}）`);
  assert(downAfter.captionTop > downBefore.captionTop + 4 &&
    downAfter.bgmTop > downBefore.bgmTop + 4,
    `新场景轨插在字幕/音频之前，字幕与音频行整体下移（字幕 ${downBefore.captionTop}→${downAfter.captionTop}，BGM ${downBefore.bgmTop}→${downAfter.bgmTop}）`);

  // —— 轨尾「+ 新增场景」：仅每条轨道最后一个场景后一个，场景之间无 + ——
  await recompose(fixture([
    title("One"), title("Two"),
    { ...title("Overlay", 2), track: 1, start: 0 },
  ]));
  const endAddGeom = await page.evaluate(() => {
    const lanes = Array.from(document.querySelectorAll('.tl-lane[data-kind="scene"]'));
    return lanes.map((lane) => {
      const adds = Array.from(lane.querySelectorAll(".tl-add-end"));
      const clips = Array.from(lane.querySelectorAll(".clip.scene"));
      const lastRight = clips.length
        ? Math.max(...clips.map((c) => c.getBoundingClientRect().right))
        : lane.getBoundingClientRect().left;
      return { track: lane.dataset.track, addCount: adds.length,
        addLeft: adds[0] ? adds[0].getBoundingClientRect().left : null, lastRight };
    });
  });
  assert(endAddGeom.length > 0 && endAddGeom.every((g) => g.addCount === 1 &&
    g.addLeft >= g.lastRight - 1),
    `每条轨道仅轨尾一个 + 且位于最后场景之后（${JSON.stringify(endAddGeom)}）`);
  const endOverlayResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.locator('.tl-add-end[data-track="1"]').click();
  await endOverlayResponse;
  await page.waitForFunction(async () => {
    const st = await (await fetch("/api/state")).json();
    return st.spec.scenes.length === 4;
  });
  const afterOverlayAdd = (await state()).spec.scenes;
  assert(afterOverlayAdd.some((sc, i) => i >= 2 && Number(sc.track) === 1 && sc.start === 2) &&
    afterOverlayAdd[0].start === undefined && afterOverlayAdd[1].start === undefined &&
    afterOverlayAdd[2].start === 0,
    `叠加轨尾 + 在该轨末尾新增场景（start=2），其余场景起点不变（${JSON.stringify(afterOverlayAdd.map((s) => [s.track, s.start]))}）`);
  const endMainResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.locator('.tl-add-end[data-track="0"]').click();
  await endMainResponse;
  await page.waitForFunction(async () => {
    const st = await (await fetch("/api/state")).json();
    return st.spec.scenes.length === 5;
  });
  const afterMainAdd = (await state()).spec.scenes;
  const mainScenes = afterMainAdd.filter((sc) => !Number(sc.track));
  assert(mainScenes.length === 3 && mainScenes[2].start === undefined &&
    afterMainAdd.some((sc) => Number(sc.track) === 1 && sc.start === 0) &&
    afterMainAdd.some((sc) => Number(sc.track) === 1 && sc.start === 2),
    `主轨尾 + 追加顺序场景到主轨末尾，叠加轨起点不变（${JSON.stringify(afterMainAdd.map((s) => [s.track, s.start]))}）`);

  // —— 主轨显式 start 空隙场景：同轨右拖保持绝对起点、可继续右拖（不强制连接/锁死） ——
  await recompose(fixture([
    title("A"),
    { ...title("B"), track: 0, start: 6 },
    { ...title("Pad"), track: 1, start: 28 },
  ]));
  await page.evaluate(() => { tlSnap = false; });
  const dragGapScene = async (dxSec) => {
    const g = await page.locator('.clip.scene[data-idx="1"]').evaluate((el, dx) => {
      const r = el.getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + r.height / 2,
        toX: r.left + r.width / 2 + dx * tlPPS };
    }, dxSec);
    const resp = page.waitForResponse((r) =>
      r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
    { timeout: 10000 });
    await page.mouse.move(g.x, g.y);
    await page.mouse.down();
    await page.mouse.move(g.toX, g.y, { steps: 10 });
    await page.mouse.up();
    await resp;
    await page.waitForFunction(() =>
      state.spec.scenes.length === 3 && !document.querySelector(".clip.scene.dragging"));
    return (await state()).spec.scenes;
  };
  const gapRight1 = await dragGapScene(2);
  assert(gapRight1[0].start === undefined && Number(gapRight1[1].track || 0) === 0 &&
    Math.abs(gapRight1[1].start - 8) < 0.02 && gapRight1[1].duration === 2 &&
    gapRight1[2].track === 1 && gapRight1[2].start === 28,
    `主轨空隙场景右拖保持绝对起点、不连接前一场景（实际 ${JSON.stringify(gapRight1.map((s) => [s.track ?? 0, s.start ?? null]))}）`);
  const gapRight2 = await dragGapScene(2);
  assert(Math.abs(gapRight2[1].start - 10) < 0.02 && gapRight2[0].start === undefined,
    `空隙场景首次移动后可继续向右拖拽（实际 ${JSON.stringify(gapRight2.map((s) => [s.track ?? 0, s.start ?? null]))}）`);

  // —— 显式 start 主轨片段：自由移动/裁剪/跨轨不得带动后续顺序片段（不拉伸总长） ——
  const positionedFixture = () => fixture([
    { ...title("P", 4), track: 0, start: 2 },
    title("F1"), title("F2"), title("F3"),
  ]);
  const pvSrc = () => page.evaluate(() => document.getElementById("pv").getAttribute("src"));
  const waitRefresh = (prevSrc) => page.waitForFunction((p) =>
    document.getElementById("pv").getAttribute("src") !== p, prevSrc, { timeout: 10000 });
  const dragClipBy = async (idx, dxPx, dyPx = 0) => {
    const g = await page.locator(`.clip.scene[data-idx="${idx}"]`).evaluate((el) => {
      const r = el.getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
    });
    const prevSrc = await pvSrc();
    const resp = page.waitForResponse((r) =>
      r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
    { timeout: 10000 });
    await page.mouse.move(g.x, g.y);
    await page.mouse.down();
    await page.mouse.move(g.x + dxPx, g.y + dyPx, { steps: 10 });
    await page.mouse.up();
    await resp;
    await waitRefresh(prevSrc);
  };
  /* 服务端真值（本地乐观态会先于 refresh 回写，直接读 state 会假绿）。 */
  const followerSnapshot = () => page.evaluate(async () => {
    const st = await (await fetch("/api/state")).json();
    return {
      spec: st.spec.scenes.map((sc) => ({ track: sc.track ?? 0, start: sc.start ?? null, dur: sc.duration })),
      meta: st.scenes.map((sc) => sc && sc.start),
      duration: st.duration,
      gridW: parseFloat(document.getElementById("tl-grid").style.width || "0"),
    };
  });

  await recompose(positionedFixture());
  await page.evaluate(() => { tlSnap = false; });
  const preA = await followerSnapshot();
  await dragClipBy(0, await page.evaluate(() => tlPPS));
  const postA = await followerSnapshot();
  assert(Math.abs(postA.spec[0].start - 3) < 0.02 &&
    postA.meta.slice(1).join(",") === "6,8,10" &&
    Math.abs(postA.duration - 12) < 0.02 && Math.abs(postA.gridW - preA.gridW) < 2,
    `主轨显式 start 片段右拖只动自己：后续顺序片段钉住原位、总长与 grid 不拉伸（实际 ${JSON.stringify(postA)}）`);

  await recompose(positionedFixture());
  await page.evaluate(() => { tlSnap = false; });
  const trimGeom = await page.locator('.clip.scene[data-idx="0"] .trim.right').evaluate((el) => {
    const r = el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  });
  const trimPrevSrc = await pvSrc();
  const trimResp = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.mouse.move(trimGeom.x, trimGeom.y);
  await page.mouse.down();
  await page.mouse.move(trimGeom.x - await page.evaluate(() => tlPPS), trimGeom.y, { steps: 8 });
  await page.mouse.up();
  await trimResp;
  await waitRefresh(trimPrevSrc);
  const postB = await followerSnapshot();
  assert(Math.abs(postB.spec[0].dur - 3) < 0.02 &&
    postB.meta.slice(1).join(",") === "6,8,10" &&
    Math.abs(postB.duration - 12) < 0.02,
    `显式 start 片段右缘裁剪不带动后续顺序片段（实际 ${JSON.stringify(postB)}）`);

  await recompose(positionedFixture());
  await page.evaluate(() => { tlSnap = false; });
  const downGeom = await page.evaluate(() => {
    const el = document.querySelector('.clip.scene[data-idx="0"]');
    const r = el.getBoundingClientRect();
    let lastBottom = -Infinity;
    document.querySelectorAll('.tl-lane[data-kind="scene"]').forEach((lane) => {
      lastBottom = Math.max(lastBottom, lane.getBoundingClientRect().bottom);
    });
    return { x: r.left + r.width / 2, y: r.top + r.height / 2, toY: lastBottom + 24 };
  });
  const downPrevSrc = await pvSrc();
  const downResp2 = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.mouse.move(downGeom.x, downGeom.y);
  await page.mouse.down();
  await page.mouse.move(downGeom.x, downGeom.toY, { steps: 12 });
  await page.mouse.up();
  await downResp2;
  await waitRefresh(downPrevSrc);
  const postC = await followerSnapshot();
  assert(Number(postC.spec[0].track) > 0 && Math.abs(postC.spec[0].start - 2) < 0.4 &&
    postC.meta.slice(1).join(",") === "6,8,10" &&
    Math.abs(postC.duration - 12) < 0.02,
    `显式 start 片段跨轨拖出后后续顺序片段钉住原位（实际 ${JSON.stringify(postC)}）`);

  await recompose(positionedFixture());
  await page.evaluate(() => { tlSnap = false; });
  await dragClipBy(2, await page.evaluate(() => -2.5 * tlPPS));
  const postD = await followerSnapshot();
  assert(postD.spec.slice(1).every((sc) => sc.start === null) &&
    postD.meta.join(",") === "2,6,8,10",
    `顺序片段之间拖拽重排仍走顺序流（F2 插到 F1 前，后续顺延；实际 ${JSON.stringify(postD)}）`);

  // —— 字幕轨删除：× 按钮 / 点选 + Delete / Esc 取消选中 ——
  await recompose(Object.assign(fixture([title("One", 3), title("Two", 3)]), {
    captions: { enabled: true, segments: [
      { start: 0.2, end: 2, text: "字幕A" },
      { start: 2.2, end: 4, text: "字幕B" },
      { start: 4.2, end: 5.8, text: "字幕C" },
    ] },
  }));
  const capSel = '.tl-lane[data-kind="caption"] .clip.caption';
  assert(await page.locator(capSel).count() === 3, "字幕轨渲染 3 段 segments");

  const capPrev = await pvSrc();
  const capResp = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.locator(capSel).nth(1).hover();
  await page.locator(capSel).nth(1).locator(".cap-del").click();
  await capResp;
  await waitRefresh(capPrev);
  const capAfterX = await state();
  assert(capAfterX.spec.captions.segments.length === 2 &&
    capAfterX.spec.captions.segments.map((s) => s.text).join(",") === "字幕A,字幕C" &&
    capAfterX.spec.scenes.length === 2 && Math.abs(capAfterX.duration - 6) < 0.02,
    `× 删除中间字幕段：其余段与场景、总时长不受影响（实际 ${JSON.stringify(capAfterX.spec.captions.segments.map((s) => s.text))}）`);

  await page.locator(capSel).nth(0).click();
  assert(await page.locator(capSel + ".sel").count() === 1, "点击字幕段选中高亮");
  await page.keyboard.press("Escape");
  assert(await page.locator(capSel + ".sel").count() === 0, "Escape 取消字幕段选中");

  await page.locator(capSel).nth(0).click();
  const capPrev2 = await pvSrc();
  const capResp2 = page.waitForResponse((r) =>
    r.url().endsWith("/api/recompose") && r.request().method() === "POST" && r.status() === 200,
  { timeout: 10000 });
  await page.keyboard.press("Backspace");
  await capResp2;
  await waitRefresh(capPrev2);
  const capAfterKey = await state();
  assert(capAfterKey.spec.captions.segments.length === 1 &&
    capAfterKey.spec.captions.segments[0].text === "字幕C" &&
    capAfterKey.spec.scenes.length === 2,
    `点选后 Backspace 删除字幕段（实际 ${JSON.stringify(capAfterKey.spec.captions.segments.map((s) => s.text))}）`);

  // —— 时间轴缩放：仅滑杆与 ± 按钮可改；双击/⌘滚轮不再缩放 ——
  await recompose(fixture([title("One", 3), title("Two", 3)]));
  assert(await page.locator("#tl-fit").count() === 0 &&
    await page.locator("#tl-zoom-sel").count() === 0,
    "适配 / 所选 缩放按钮已移除");
  assert(await page.locator("#tl-zoom-slider").count() === 1, "工具栏渲染缩放滑杆");
  const zoomUI = () => page.evaluate(() => ({
    pct: Math.round(tlPPS / tlFitPPS * 100),
    label: document.querySelector("#tl-zoom-label").textContent,
    slider: Number(document.querySelector("#tl-zoom-slider").value),
    pps: tlPPS, fit: tlFitPPS,
    gridW: parseFloat(document.getElementById("tl-grid").style.width || "0"),
  }));
  const z0 = await zoomUI();
  assert(z0.label === `${z0.pct}%` && z0.slider === Math.max(10, Math.min(1000, z0.pct)),
    `初始滑杆与百分比标签同步（${JSON.stringify(z0)}）`);
  await page.locator("#tl-zoom-slider").fill("200");
  await page.locator("#tl-zoom-slider").dispatchEvent("input");
  const z200 = await zoomUI();
  assert(Math.abs(z200.pps - 2 * z200.fit) < 0.5 && z200.label === "200%" &&
    z200.slider === 200 && z200.gridW > z0.gridW * 1.8,
    `滑杆设 200% → pps≈2×适配基准、grid 变宽（${JSON.stringify(z200)}）`);
  await page.click("#tl-zoom-in");
  const zIn = await zoomUI();
  assert(zIn.pct > 200 && zIn.label === `${zIn.pct}%` && zIn.slider === Math.min(1000, zIn.pct),
    `+ 按钮放大且滑杆跟随（${JSON.stringify(zIn)}）`);
  await page.click("#tl-zoom-out");
  const zOut = await zoomUI();
  assert(zOut.pct < zIn.pct && zOut.slider === Math.max(10, Math.min(1000, zOut.pct)),
    `− 按钮缩小且滑杆跟随（${JSON.stringify(zOut)}）`);
  const beforeDbl = await zoomUI();
  await page.locator('.clip.scene[data-idx="0"]').dblclick();
  const afterDbl = await zoomUI();
  assert(afterDbl.pps === beforeDbl.pps &&
    await page.evaluate(() => selIdx) === 0,
    `双击片段只选中不缩放（pps ${beforeDbl.pps} → ${afterDbl.pps}）`);
  await page.locator("#timeline").evaluate((el) => {
    el.dispatchEvent(new WheelEvent("wheel", {
      bubbles: true, cancelable: true, ctrlKey: true, deltaY: -240,
    }));
  });
  const afterWheel = await zoomUI();
  assert(afterWheel.pps === beforeDbl.pps,
    `Ctrl/⌘+滚轮不再缩放时间轴（pps ${afterWheel.pps}）`);
  await page.locator("#tl-zoom-slider").fill("100");
  await page.locator("#tl-zoom-slider").dispatchEvent("input");
  const zEnd = await zoomUI();
  assert(Math.abs(zEnd.pps - zEnd.fit) < 0.5 && zEnd.label === "100%",
    `滑杆回 100% 恢复适配基准（${JSON.stringify(zEnd)}）`);

  assert(errors.length === 0, `控制台零 error${errors.length ? `: ${errors[0]}` : ""}`);
  console.log(`timeline e2e: PASS (${checks} checks)`);
} finally {
  if (original) {
    await page.request.post(`${BASE_URL}/api/recompose`, {
      data: { spec: original, no_sfx: true },
    });
  }
  await browser.close();
}
