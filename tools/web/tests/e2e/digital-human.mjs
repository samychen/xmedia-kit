#!/usr/bin/env node
import { launchChromium } from "./browser.mjs";
import { spawn, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtempSync, writeFileSync, mkdirSync, readFileSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import net from "node:net";

const webRoot = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const root = join(webRoot, "..", "..");
const tmp = mkdtempSync(join(tmpdir(), "hf-human-e2e-"));
const specPath = join(tmp, "spec.json");
const contract = join(tmp, "contract.html");
const spec = {
  schema_version: "1.0",
  composition: { id: "human-e2e", format: "9:16", fps: 30 },
  scenes: [{ type: "title", text: "Digital Human E2E", duration: 2, bg: "#1a1a2e" }],
};
writeFileSync(specPath, JSON.stringify(spec));
const composed = spawnSync("python3", [join(root, "tools", "hf_compose.py"),
  specPath, "-o", contract], { encoding: "utf8" });
if (composed.status !== 0) throw new Error(composed.stderr || composed.stdout);

const probe = net.createServer();
await new Promise((resolve) => probe.listen(0, "127.0.0.1", resolve));
const port = probe.address().port;
await new Promise((resolve) => probe.close(resolve));
const server = spawn("python3", [join(root, "tools", "hf_studio.py"), contract,
  "--serve", "--spec", specPath, "--port", String(port), "--no-sfx"], {
  stdio: ["ignore", "pipe", "pipe"],
  env: { ...process.env, XMEDIA_DIGITAL_HUMAN_ALLOW_MOCK: "1" },
});
let serverLog = "";
server.stdout.on("data", (chunk) => { serverLog += chunk; });
server.stderr.on("data", (chunk) => { serverLog += chunk; });
const base = `http://127.0.0.1:${port}`;
let browser;
let errors = [];
let checks = 0;
function assert(value, message) {
  if (!value) throw new Error(message);
  console.log(`  ok[${++checks}] ${message}`);
}
function sampleFrame(video, timeSec) {
  const result = spawnSync("ffmpeg", ["-v", "error", "-ss", String(timeSec),
    "-i", video, "-frames:v", "1", "-vf", "scale=32:32",
    "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], { timeout: 30000 });
  if (result.status !== 0 || result.stdout.length !== 32 * 32 * 3) {
    throw new Error("导出帧无法解码：" + result.stderr?.toString());
  }
  return result.stdout;
}
try {
  let ready = false;
  for (let i = 0; i < 100; i++) {
    try {
      const response = await fetch(base + "/api/state");
      if (response.ok) { ready = true; break; }
    } catch {
      await new Promise((resolve) => setTimeout(resolve, 100));
      continue;
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  assert(ready, "Studio 服务启动");
  browser = await launchChromium();

  const productionPage = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await productionPage.route("**/api/digital-human/catalog", async (route) => {
    const response = await route.fetch();
    const catalog = await response.json();
    catalog.providers = ["sadtalker"];
    catalog.allow_mock = false;
    catalog.sadtalker_configured = true;
    catalog.avatars = [{ id: "presenter-01", name: "主讲人 01", color: "#6d8bff" }];
    await route.fulfill({ response, json: catalog });
  });
  await productionPage.goto(base, { waitUntil: "networkidle" });
  await productionPage.click("[data-human]");
  await productionPage.waitForSelector(".dh-upload");
  assert(await productionPage.locator('[data-control="provider"]').inputValue() === "sadtalker",
    "生产模式默认选择 SadTalker");
  assert(await productionPage.locator(".dh-avatar").count() === 0,
    "SadTalker 过滤内置色块人物：无上传照片时不显示空壳人物");
  assert(await productionPage.locator(".dh-make").isDisabled(),
    "无上传照片时禁用生成");
  const productionUploadResponsePromise = productionPage.waitForResponse((response) =>
    response.url().endsWith("/api/digital-human/upload") &&
    response.request().method() === "POST");
  const productionFileChooserPromise = productionPage.waitForEvent("filechooser");
  await productionPage.locator(".dh-upload button").click();
  const productionFileChooser = await productionFileChooserPromise;
  await productionFileChooser.setFiles({
    name: "生产上传人物.png",
    mimeType: "image/png",
    buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNg" +
      "YGBgAAAABQABh6FO1AAAAABJRU5ErkJggg==", "base64"),
  });
  const productionUploadResponse = await productionUploadResponsePromise;
  assert(productionUploadResponse.ok(), "本地上传请求成功");
  await productionPage.waitForFunction(() =>
    document.querySelector(".dh-avatar") &&
    document.querySelector(".dh-status")?.textContent.includes("人物图片已保存"));
  assert(await productionPage.locator(".dh-avatar").count() === 1 &&
    !(await productionPage.locator(".dh-make").isDisabled()),
  "SadTalker 上传照片后立即可见并启用生成");
  const secondUploadResponsePromise = productionPage.waitForResponse((response) =>
    response.url().endsWith("/api/digital-human/upload") &&
    response.request().method() === "POST");
  const secondFileChooserPromise = productionPage.waitForEvent("filechooser");
  await productionPage.locator(".dh-upload button").click();
  const secondFileChooser = await secondFileChooserPromise;
  await secondFileChooser.setFiles({
    name: "AAA上传人物.png",
    mimeType: "image/png",
    buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNg" +
      "YGBgAAAABQABh6FO1AAAAABJRU5ErkJggg==", "base64"),
  });
  const secondUploadResponse = await secondUploadResponsePromise;
  assert(secondUploadResponse.ok(), "连续上传人物请求成功");
  await productionPage.waitForFunction(() =>
    document.querySelector(".dh-status")?.textContent.includes("人物图片已保存"));
  assert(await productionPage.locator(".dh-avatar").count() === 2 &&
    await productionPage.locator(".dh-avatar").filter({ hasText: "AAA上传人物" }).count() === 1,
  "已有本地人物时仍显示本次上传而非排序最后的人物");
  await productionPage.close();

  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  errors = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(String(error)));
  await page.goto(base, { waitUntil: "networkidle" });
  await page.click("[data-human]");
  await page.waitForSelector(".ask-human-card");
  await page.waitForSelector(".dh-upload");
  const initialAvatarCount = await page.locator(".dh-avatar").count();
  assert(initialAvatarCount === 0,
    "数字人任务卡片加载且 SadTalker 模式下无上传照片时不显示空壳人物");
  const uploadResponsePromise = page.waitForResponse((response) =>
    response.url().endsWith("/api/digital-human/upload") &&
    response.request().method() === "POST");
  const fileChooserPromise = page.waitForEvent("filechooser");
  await page.locator(".dh-upload button").click();
  const fileChooser = await fileChooserPromise;
  await fileChooser.setFiles({
    name: "本地上传人物.png",
    mimeType: "image/png",
    buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNg" +
      "YGBgAAAABQABh6FO1AAAAABJRU5ErkJggg==", "base64"),
  });
  const uploadResponse = await uploadResponsePromise;
  assert(uploadResponse.ok(), "本地上传人物请求成功");
  await page.waitForFunction(() => document.querySelector(".dh-status")?.textContent.includes("人物图片已保存"));
  assert(await page.locator(".dh-avatar").count() === initialAvatarCount + 1,
    "本地上传后人物库立即刷新并显示明确状态");
  await page.locator(".dh-upload input").setInputFiles({
    name: "invalid.txt", mimeType: "text/plain", buffer: Buffer.from("not an image"),
  });
  await page.waitForFunction(() =>
    document.querySelector(".dh-status")?.textContent.includes("人物图片须为"));
  assert(await page.locator(".dh-avatar").count() === initialAvatarCount + 1,
    "无效图片被前端拦截并显示明确错误而非无反应");
  assert(await page.locator(".dh-preset").count() === 4, "数字人提供四个场景预设");
  assert(await page.locator('[data-control="shape"] option').evaluateAll(
    (options) => options.map((option) => option.value)).then((values) =>
      ["16:9", "9:16", "1:1"].every((value) => values.includes(value))),
  "画幅提供 HyperFrames 标准选项 16:9、9:16、1:1");
  assert(await page.locator('[data-control="provider"] option').evaluateAll(
    (options) => options.map((option) => option.value)).then((values) =>
      values.length === 2 && values.includes("sadtalker") && values.includes("mock")),
  "提供方仅包含 SadTalker 与显式 Mock");
  assert(await page.locator('[data-control="delivery"], [data-control="strength"], ' +
    '[data-control="movement"], [data-control="motion-prompt"], ' +
    '[data-control="remove-background"], [data-control="captions"], ' +
    '[data-control="emotions"], [data-control="gestures"], [data-control="resolution"]').count() === 0,
  "不再展示已移除提供方的无效表达与动作控件");
  assert(await page.locator('[data-control="provider"]').inputValue() === "sadtalker",
    "默认选择真实 Provider 而不是 Mock");
  assert(await page.locator('[data-control="provider"] option[value="mock"]').textContent().then(
    (text) => text.includes("非真实数字人")),
  "测试模式下的 Mock 也明确标注为非真实数字人");
  assert(await page.locator('[data-control="model"] option').evaluateAll(
    (options) => options.map((option) => option.value)).then((values) =>
      values.length === 2 && values.includes("sadtalker-256") && values.includes("sadtalker-512")),
  "模型仅展示 SadTalker 支持的模型");
  const piperFirstVoice = await page.locator('[data-control="voice"] option').first().getAttribute("value");
  const presets = [
    ["product", "9:16", "核心功能"],
    ["course", "16:9", "今天的课程"],
    ["news", "1:1", "本期资讯"],
    ["welcome", "9:16", "Welcome!"],
  ];
  for (const [id, shape, scriptText] of presets) {
    await page.click(`[data-preset="${id}"]`);
    const values = await page.locator(".dh-field select").evaluateAll(
      (selects) => Object.fromEntries(selects.map((select) =>
        [select.dataset.control, select.value])));
    assert(values.voice === piperFirstVoice && values.shape === shape &&
      values.provider === "sadtalker" && values.model === "sadtalker-256" &&
      (await page.locator('[data-control="script"]').inputValue()).includes(scriptText),
    `${id} 预设完整回填台词与画幅，音色回退到 Piper 本地音色并保留真实提供方和模型`);
  }
  await page.click('[data-preset="product"]');
  await page.fill('[data-control="script"]', "你好，这是数字人端到端测试。");
  assert(await page.locator(".dh-preset.on").count() === 0,
    "套用预设后仍可手动修改台词");
  await page.selectOption('[data-control="provider"]', "mock");
  await page.click(".dh-make");
  await page.waitForFunction(() => {
    const status = document.querySelector(".dh-status");
    return status && status.textContent.includes("Mock 测试占位视频");
  }, null, { timeout: 60000 });
  assert(true, "测试模式显式选择 Mock 后生成占位预览并自动插入时间轴");
  await page.waitForFunction(() => document.querySelectorAll(".tl-lane .clip.scene").length === 2);
  const state = await page.evaluate(async () => (await (await fetch("/api/state")).json()));
  const human = state.spec.scenes[1];
  assert(human.digital_human && human.digital_human.script.includes("端到端测试"),
    "服务端 spec 保留可重生成元数据");
  assert(human.digital_human.provider === "mock" &&
    human.digital_human.model === "mock-v1" &&
    human.digital_human.avatar_id === "presenter-01" &&
    human.digital_human.shape === "9:16",
  "服务端 spec 保留当前提供方所需的重生成元数据");
  assert(human.video && Math.abs(state.scenes[1].start - 2) < 0.01,
    "数字人作为视频片段进入时间轴");
  await page.waitForFunction(() => {
    const video = document.querySelector(".dh-video");
    return video && video.readyState >= 1 && video.videoWidth > 0;
  });
  assert(true, "任务卡片视频预览可解码");
  const resultActions = page.locator(".dh-actions");
  assert(await resultActions.getByRole("button", { name: "导出", exact: true }).count() === 1 &&
    await resultActions.getByRole("button", { name: "在编辑器中打开", exact: true }).count() === 1 &&
    await resultActions.getByRole("button", { name: "关闭", exact: true }).count() === 1,
  "生成结果提供导出、在编辑器中打开和关闭");
  await page.getByRole("button", { name: "在编辑器中打开", exact: true }).click();
  assert(await page.locator("#insp-human-edit").count() === 1,
    "在编辑器中打开定位到数字人片段属性");
  const downloadPromise = page.waitForEvent("download");
  await resultActions.getByRole("button", { name: "导出", exact: true }).click();
  const download = await downloadPromise;
  assert(download.suggestedFilename().endsWith(".mp4"),
    "结果页导出下载数字人 MP4 片段");
  mkdirSync(join(webRoot, "tests", "baseline"), { recursive: true });
  await page.screenshot({ path: join(webRoot, "tests", "baseline", "e2e-digital-human.png") });
  await page.waitForFunction(() => document.querySelector("#pv").contentWindow.__mcStudioAPI);
  await page.getByRole("button", { name: "在预览中播放" }).click();
  await page.waitForFunction(() => {
    const frame = document.querySelector("#pv");
    return frame.contentWindow.__mcStudioAPI.state().playing &&
      frame.contentWindow.__mcStudioAPI.state().time >= 2;
  }, null, { timeout: 5000 });
  assert(true, "在预览中播放定位到数字人片段并播放");
  await page.locator('.tl-lane .clip.scene').nth(1).click();
  await page.waitForSelector("#insp-human-edit");
  assert((await page.textContent(".dh-inspector-script")).includes("端到端测试"),
    "Inspector 显示数字人配置");
  const started = await page.request.post(base + "/api/bake", {
    data: { quality: "540p", fmt: "mp4", fps: 30 },
  });
  const bake = await started.json();
  assert(typeof bake.job === "number", "统一导出任务启动");
  let exported;
  const deadline = Date.now() + 120000;
  while (Date.now() < deadline) {
    const response = await fetch(base + "/api/job?id=" + bake.job);
    exported = await response.json();
    if (!exported.running) break;
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  assert(exported && !exported.running, "统一导出任务在时限内完成");
  assert(exported.rc === 0 && statSync(exported.out).size > 1000,
    "数字人片段参与统一 MP4 导出：" + JSON.stringify(exported));
  const exportedProbe = JSON.parse(spawnSync("ffprobe", ["-v", "error",
    "-show_streams", "-show_format", "-of", "json", exported.out],
  { encoding: "utf8" }).stdout);
  const videoStream = exportedProbe.streams.find((stream) => stream.codec_type === "video");
  assert(videoStream && videoStream.width > 0 && videoStream.height > 0,
    "统一导出包含可解码的视频流");
  const firstFrame = sampleFrame(exported.out, 0.6);
  const humanFrame = sampleFrame(exported.out, 2.6);
  const humanMean = humanFrame.reduce((sum, value) => sum + value, 0) / humanFrame.length;
  const frameDiff = firstFrame.reduce((sum, value, index) =>
    sum + Math.abs(value - humanFrame[index]), 0) / firstFrame.length;
  assert(humanMean > 8 && frameDiff > 5,
    `统一导出切换到非黑数字人场景（亮度 ${humanMean.toFixed(1)}，帧差 ${frameDiff.toFixed(1)}）`);
  const htmlSha = createHash("sha256").update(readFileSync(contract)).digest("hex");
  assert(exportedProbe.format.tags?.comment?.includes(htmlSha),
    "统一导出保留契约 HTML SHA256 来源锚点");
  await resultActions.getByRole("button", { name: "关闭", exact: true }).click();
  assert(await page.locator(".ask-human-card").count() === 0,
    "生成结果可关闭且不影响时间轴");
  assert(errors.length === 0, "控制台零 error" + (errors.length ? "：" + errors[0] : ""));
} catch (error) {
  console.error(serverLog.slice(-2000));
  console.error("browser errors:", errors);
  throw error;
} finally {
  if (browser) await browser.close();
  server.kill("SIGTERM");
}
