#!/usr/bin/env node
import { createRequire } from "node:module";
import fs from "node:fs";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
const { chromium } = require(path.join(
  __dirname, "web", "node_modules", "playwright-core", "index.js"
));

function parseArgs(argv) {
  const out = {};
  for (let i = 2; i < argv.length; i += 2) out[argv[i].slice(2)] = argv[i + 1];
  return out;
}

async function launchBrowser() {
  for (const opts of [
    { headless: true },
    { headless: true, channel: "chrome" },
    { headless: true, executablePath: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" },
  ]) {
    try { return await chromium.launch(opts); } catch (_) {}
  }
  throw new Error("未找到可用的 Chromium / Google Chrome 浏览器内核");
}

async function main() {
  const args = parseArgs(process.argv);
  if (!args.endpoint || !args.out || !args.script || !args.avatar) {
    throw new Error("缺少 --endpoint / --out / --script / --avatar");
  }
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage();
    await page.goto(args.endpoint, { waitUntil: "domcontentloaded" });
    const session = await page.evaluate(async ({ script, voice, avatar }) => {
      const post = async (path, body) => {
        const response = await fetch(path, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok || (data.code != null && data.code !== 0)) {
          throw new Error(`${path} HTTP ${response.status}: ${data.msg || "request failed"}`);
        }
        return data;
      };
      const pc = new RTCPeerConnection();
      pc.addTransceiver("video", { direction: "recvonly" });
      pc.addTransceiver("audio", { direction: "recvonly" });
      const dc = pc.createDataChannel("chat");
      window.__hfHumanVideoDone = false;
      window.__hfHumanVideoRange = null;
      window.__hfHumanEvents = [];
      dc.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data);
          window.__hfHumanEvents.push(data);
          const state = String(data.status || data.state || data.type || "").toLowerCase();
          if (state === "video_start" || state === "video_end") {
            const range = window.__hfHumanVideoRange ||= {};
            range[state === "video_start" ? "start" : "end"] = data.video_index;
          }
          if (state === "video_end") {
            window.__hfHumanVideoDone = true;
          }
        } catch (_) {}
      };
      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);
      const answer = await post("/offer", {
        sdp: offer.sdp, type: "offer", avatar,
      });
      await pc.setRemoteDescription({ type: "answer", sdp: answer.sdp });
      window.__hfPeerConnection = pc;
      await post("/record", {
        sessionid: answer.sessionid, type: "start_record",
      });
      await post("/human", {
        sessionid: answer.sessionid, text: script, type: "echo",
        interrupt: false, tts: { voice, ref_file: voice },
      });
      return { sessionid: answer.sessionid };
    }, { script: args.script, voice: args.voice, avatar: args.avatar });
    const estimatedMs = Math.max(30000, Math.min(600000, args.script.length * 350 + 10000));
    try {
      await page.waitForFunction(() => window.__hfHumanVideoDone === true,
        null, { timeout: estimatedMs });
    } catch (_) {
      throw new Error("LiveTalking 未返回视频帧结束状态");
    }
    const range = await page.evaluate(async (sessionid) => {
      const response = await fetch("/record", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sessionid, type: "end_record" }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || (data.code != null && data.code !== 0)) {
        throw new Error(`end_record HTTP ${response.status}: ${data.msg || "request failed"}`);
      }
      const result = window.__hfHumanVideoRange;
      window.__hfPeerConnection?.close();
      return result;
    }, session.sessionid);
    const rawOut = `${args.out}.recording.mp4`;
    let downloaded = false;
    let lastError = "";
    for (let i = 0; i < 60; i++) {
      const response = await page.context().request.get(
        new URL(`/record/${encodeURIComponent(session.sessionid)}`, args.endpoint).href
      );
      if (response.ok()) {
        const body = await response.body();
        if (body.length > 1000) {
          fs.writeFileSync(rawOut, body);
          downloaded = true;
          break;
        }
      } else {
        lastError = `record HTTP ${response.status()}`;
      }
      await page.waitForTimeout(500);
    }
    if (!downloaded) {
      throw new Error(`录制文件不可用${lastError ? "：" + lastError : ""}`);
    }
    if (!Number.isFinite(range?.end)) {
      throw new Error("录制缺少视频帧结束标记");
    }
    const startFrame = Number.isFinite(range.start) ? range.start : 0;
    const start = Math.max(0, (startFrame - 1) / 25);
    const duration = (range.end - startFrame + 2) / 25;
    fs.mkdirSync(path.dirname(args.out), { recursive: true });
    execFileSync("ffmpeg", [
      "-y", "-hide_banner", "-loglevel", "error", "-i", rawOut,
      "-ss", start.toFixed(3), "-t", duration.toFixed(3),
      "-map", "0:v:0", "-map", "0:a:0",
      "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
      "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", args.out,
    ], { stdio: ["ignore", "ignore", "pipe"] });
    fs.unlinkSync(rawOut);
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error.stack || String(error));
  process.exitCode = 1;
});
