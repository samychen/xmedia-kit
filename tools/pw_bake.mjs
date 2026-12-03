#!/usr/bin/env node
import { createRequire } from "node:module";
import { execFileSync, spawn } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
const { chromium } = require(path.join(
  __dirname, "web", "node_modules", "playwright-core", "index.js"
));

function parseArgs(argv) {
  const out = { fps: 30, width: 1920, height: 1080, seconds: 0 };
  for (let i = 2; i < argv.length; i++) {
    const k = argv[i], v = argv[i + 1];
    if (k === "--url") { out.url = v; i++; }
    else if (k === "--out") { out.out = v; i++; }
    else if (k === "--seconds") { out.seconds = parseFloat(v) || 0; i++; }
    else if (k === "--fps") { out.fps = parseInt(v, 10) || 30; i++; }
    else if (k === "--width") { out.width = parseInt(v, 10) || 1920; i++; }
    else if (k === "--height") { out.height = parseInt(v, 10) || 1080; i++; }
  }
  return out;
}

async function launchBrowser() {
  // --allow-file-access-from-files：烘焙用 file:// 契约页，网页场景的 iframe
  // 常引用子目录本地 html（assets/web/...），默认会被拦，必须放开。
  const args = ["--allow-file-access-from-files"];
  for (const opts of [
    { headless: true, args },
    { headless: true, channel: "chrome", args },
    { headless: true, executablePath: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", args },
  ]) {
    try { return await chromium.launch(opts); } catch (_) {}
  }
  throw new Error("未找到可用的 Chromium / Google Chrome 浏览器内核");
}

async function main() {
  const args = parseArgs(process.argv);
  if (!args.url || !args.out) {
    throw new Error("缺少 --url 或 --out 参数");
  }
  if (args.seconds <= 0) {
    throw new Error("视频总时长为 0s，请至少保留 1 个场景后再导出");
  }
  const totalFrames = Math.max(1, Math.round(args.seconds * args.fps));
  const browser = await launchBrowser();
  let ff = null;
  try {
    const page = await browser.newPage({
      viewport: { width: args.width, height: args.height },
      deviceScaleFactor: 1,
    });
    await page.goto(args.url, { waitUntil: "load" });
    await page.evaluate(async () => {
      if (document.fonts && document.fonts.ready) await document.fonts.ready;
    });
    // 网页场景（iframe）：load 事件后 iframe 内容仍是异步加载的，必须等每个
    // iframe 就绪再截帧，否则导出的网页场景是空白。同源可直接读 readyState，
    // 跨域（外部网址）读不到就等 load 事件 + 超时兜底。
    await page.evaluate(async () => {
      const frames = Array.from(document.querySelectorAll("iframe"));
      await Promise.all(frames.map((f) => new Promise((resolve) => {
        let done = false;
        const finish = () => { if (!done) { done = true; resolve(); } };
        try {
          if (f.contentDocument &&
              f.contentDocument.readyState === "complete") return finish();
        } catch (e) { /* 跨域 */ }
        f.addEventListener("load", finish, { once: true });
        setTimeout(finish, 4000);
      })));
    });

    const meta = await page.evaluate(({ targetW, targetH }) => {
      const root = document.getElementById("root");
      const rw = Number(root?.dataset.width || targetW);
      const rh = Number(root?.dataset.height || targetH);
      if (root && (rw !== targetW || rh !== targetH)) {
        const scale = Math.min(targetW / rw, targetH / rh);
        root.style.transformOrigin = "top left";
        root.style.transform = `scale(${scale})`;
      }
      const media = Array.from(document.querySelectorAll("audio, video")).map((el) => ({
        src: el.getAttribute("src") || "",
        start: Number(el.dataset.start || 0),
        duration: Number(el.dataset.duration || 0),
        mediaStart: Number(el.dataset.mediaStart || 0),
        volume: Number(el.dataset.volume || 1),
      }));
      return { media };
    }, { targetW: args.width, targetH: args.height });

    const mediaInputs = [];
    for (const media of meta.media) {
      if (!media.src) continue;
      const resolvedUrl = new URL(media.src, args.url);
      const file = resolvedUrl.protocol === "file:"
        ? decodeURIComponent(resolvedUrl.pathname)
        : resolvedUrl.href;
      if (resolvedUrl.protocol === "file:" && !fs.existsSync(file)) continue;
      const probe = JSON.parse(execFileSync("ffprobe", [
        "-v", "error", "-select_streams", "a:0", "-show_entries",
        "stream=index", "-of", "json", file,
      ], { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }));
      if (probe.streams?.length) mediaInputs.push({ ...media, file });
    }

    const ffArgs = ["-y", "-f", "image2pipe", "-vcodec", "mjpeg",
      "-framerate", String(args.fps), "-i", "-"];
    for (const media of mediaInputs) {
      ffArgs.push("-i", media.file);
    }

    if (mediaInputs.length > 0) {
      const filters = [];
      const mixLabels = [];
      mediaInputs.forEach((media, idx) => {
        const inIdx = idx + 1;
        const delayMs = Math.max(0, Math.round(media.start * 1000));
        const trimStart = Math.max(0, media.mediaStart);
        const trimDuration = media.duration > 0
          ? `:duration=${media.duration}` : "";
        filters.push(`[${inIdx}:a]atrim=start=${trimStart}${trimDuration},asetpts=PTS-STARTPTS,volume=${media.volume},adelay=${delayMs}|${delayMs}[a${idx}]`);
        mixLabels.push(`[a${idx}]`);
      });
      filters.push(`${mixLabels.join("")}amix=inputs=${mediaInputs.length}:duration=longest:normalize=0[aout]`);
      ffArgs.push("-filter_complex", filters.join(";"), "-map", "0:v", "-map", "[aout]");
    } else {
      ffArgs.push("-map", "0:v");
    }

    const ext = path.extname(args.out).toLowerCase();
    if (ext === ".webm") {
      ffArgs.push("-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0", "-pix_fmt", "yuv420p");
      if (mediaInputs.length > 0) ffArgs.push("-c:a", "libopus");
    } else {
      ffArgs.push("-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart");
      if (mediaInputs.length > 0) ffArgs.push("-c:a", "aac", "-b:a", "192k");
    }
    const htmlUrl = new URL(args.url);
    if (htmlUrl.protocol === "file:") {
      const html = fs.readFileSync(decodeURIComponent(htmlUrl.pathname));
      const sha = createHash("sha256").update(html).digest("hex");
      ffArgs.push("-metadata",
        `comment=xmedia-kit html_bake playwright fallback | html sha256:${sha}`);
    }
    ffArgs.push("-t", String(args.seconds), args.out);

    ff = spawn("ffmpeg", ffArgs, { stdio: ["pipe", "pipe", "pipe"] });
    let ffErr = "";
    ff.stderr.on("data", (d) => { ffErr += d.toString().slice(-1000); });
    const ffDone = new Promise((resolve, reject) => {
      ff.on("error", reject);
      ff.on("close", (code) => {
        if (code === 0) resolve();
        else reject(new Error(`ffmpeg exit ${code}: ${ffErr.slice(-400)}`));
      });
    });

    for (let f = 0; f < totalFrames; f++) {
      const t = f / args.fps;
      await page.evaluate(async (timeSec) => {
        const tls = Object.values(window.__timelines || {});
        for (const tl of tls) tl.seek(timeSec, false);
        for (const el of document.querySelectorAll("[data-start],[data-duration],[data-z]")) {
          const rawStart = el.getAttribute("data-start");
          const rawDuration = el.getAttribute("data-duration");
          const start = rawStart === null ? null : Number(rawStart);
          const duration = rawDuration === null ? null : Number(rawDuration);
          const active = (start === null || timeSec >= start) &&
            (duration === null || start === null || timeSec < start + duration);
          el.style.visibility = active ? "visible" : "hidden";
        }
        const nextFrame = () => new Promise((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(resolve)));
        for (const video of document.querySelectorAll("video")) {
          const start = Number(video.dataset.start || 0);
          const duration = Number(video.dataset.duration || 0);
          const active = timeSec >= start && timeSec < start + duration;
          video.style.visibility = active ? "visible" : "hidden";
          if (!active) {
            video.pause();
            continue;
          }
          if (video.readyState < 1) {
            await new Promise((resolve, reject) => {
              const timer = setTimeout(() => reject(new Error("视频元数据加载超时")), 10000);
              video.addEventListener("loadedmetadata", () => {
                clearTimeout(timer);
                resolve();
              }, { once: true });
              video.load();
            });
          }
          const mediaStart = Number(video.dataset.mediaStart || 0);
          const target = Math.min(Math.max(0, mediaStart + timeSec - start),
            Math.max(0, video.duration - 0.001));
          if (Math.abs(video.currentTime - target) > 0.001) {
            const seeked = new Promise((resolve, reject) => {
              const timer = setTimeout(() => reject(new Error("视频 seek 超时")), 10000);
              video.addEventListener("seeked", () => {
                clearTimeout(timer);
                resolve();
              }, { once: true });
            });
            video.currentTime = target;
            await seeked;
          }
        }
        await nextFrame();
      }, t);
      const buf = await page.screenshot({ type: "jpeg", quality: 92 });
      if (!ff.stdin.write(buf)) {
        await new Promise((r) => ff.stdin.once("drain", r));
      }
    }
    ff.stdin.end();
    await ffDone;
  } finally {
    await browser.close();
  }
}

main().catch((err) => {
  console.error(err?.message || String(err));
  process.exit(1);
});
