#!/usr/bin/env python3
# xmedia Studio：契约 HTML 的预览与编排（Player-lite + 本地服务）。
#
# 两种模式：
#   1. 注入模式（默认）：studio.py <contract.html> [-o studio.html]
#      向契约页注入传输条（播放/拖动/场景跳转）+ 驱动脚本，浏览器打开
#      即预览。单文件自包含；契约页语义不变；幂等可原地更新。
#   2. 服务模式：studio.py <contract.html> --serve [--spec spec.json]
#      [--port 8120]——本地 HTTP 服务 + 浏览器 UI（对位 Remotion Studio
#      的核心闭环：spec 编辑器热重组、TTS 一键、场景时间轴、一键烘焙，
#      参数从 spec 自动推导）。仅绑定 127.0.0.1。
#
# 驱动与烘焙 seek 语义同源：__timelines totalTime（秒制）+
# __mcApplyTimeline（毫秒可见性）。注入的 chrome DOM 不携带
# data-start/duration——避免被可见性切换与 validate 误伤。幂等：
# 重复注入剥离旧 chrome 再重注。

import argparse
import traceback
import copy
import base64
import hashlib
import shutil
import json
import mimetypes
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(TOOLS_DIR)
MARK_BEGIN = "<!-- xmedia-kit studio:begin -->"
MARK_END = "<!-- xmedia-kit studio:end -->"
AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac"}
# importer 支持的实拍素材类型：导入 ~/Downloads/*.mkv 之类的素材后，
# 预览页也要能经 HTTP 取到（否则 <video src="/Users/..."> 直接 404）。
IMPORT_MEDIA_EXTS = ({".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"} |
                     {".flac", ".ogg"} | {".srt", ".vtt"})
FILE_EXTS = AUDIO_EXTS | IMPORT_MEDIA_EXTS | {
    ".txt", ".json", ".html", ".png", ".jpg", ".jpeg", ".webp", ".svg",
    ".js", ".css"}
BUILTIN_LOTTIE_TEMPLATE = {
    "name": "lottie-pulse",
    "description": "内置 Lottie 动效：脉冲光环与呼吸核心",
    "slots": ["src", "speed", "loop"],
    "preview_html": (
        '<div class="tpl-lottie-pulse">'
        '<svg viewBox="0 0 512 512" aria-hidden="true">'
        '<defs><radialGradient id="lottie-glow">'
        '<stop offset="0" stop-color="#ff6ba8" stop-opacity=".55"/>'
        '<stop offset="1" stop-color="#ff6ba8" stop-opacity="0"/>'
        '</radialGradient></defs>'
        '<circle cx="256" cy="256" r="210" fill="url(#lottie-glow)"/>'
        '<circle class="lottie-ring" cx="256" cy="256" r="126" '
        'fill="none" stroke="#ff6ba8" stroke-width="26"/>'
        '<circle class="lottie-core" cx="256" cy="256" r="62" '
        'fill="#ff6ba8"/>'
        '</svg><strong>Lottie 动效</strong>'
        '<span>脉冲 · 循环 · 本地 JSON</span></div>'),
    "preview_css": (
        '.tpl-lottie-pulse{height:100%;display:flex;flex-direction:column;'
        'align-items:center;justify-content:center;gap:18px;'
        'background:radial-gradient(circle at 50% 42%,#321b35 0%,'
        '#11131a 58%,#0b0c12 100%);color:#fff;font-family:Inter,'
        "'PingFang SC',sans-serif;}"
        '.tpl-lottie-pulse svg{width:36%;height:60%;overflow:visible;}'
        '.tpl-lottie-pulse strong{font-size:52px;letter-spacing:-.03em;}'
        '.tpl-lottie-pulse span{font-size:25px;color:#c7a6bd;'
        'letter-spacing:.08em;text-transform:uppercase;}'
        '.lottie-ring,.lottie-core{transform-box:fill-box;'
        'transform-origin:center;animation:lottie-pulse 1.2s '
        'ease-in-out infinite alternate;}'
        '.lottie-core{animation-delay:-.35s;}'
        '@keyframes lottie-pulse{from{transform:scale(.82);opacity:.58;}'
        'to{transform:scale(1.08);opacity:1;}}'),
}
# 契约页里 compose 写入的绝对文件系统路径（assets/sfx/*.wav）在
# file:// 烘焙下可用，但 HTTP 预览会把 "/Users/..." 当成 URL 绝对路径而
# 404。服务模式下改写为这个只读映射前缀，契约文件本身保持不变。
ROOT_ASSET_PREFIX = "/__xmedia_root__/"
# 导入的外部素材（不在项目根内）绝对路径映射。只允许 spec 显式登记过的
# 文件，避免本地服务把整块磁盘暴露给预览页。
EXTERNAL_ASSET_PREFIX = "/__xmedia_media__/"
# 视频缩略图（从源视频抽帧）缓存目录与只读服务前缀。仅允许 spec 登记过
# 或项目 / spec 目录内的视频，绝不暴露任意磁盘路径。
THUMBS_PREFIX = "/__xmedia_thumbs__/"
THUMB_EXTS = {".jpg": "image/jpeg", ".png": "image/png"}
# 浏览器上传走内存，超大素材请用「本机目录路径」零拷贝导入。
MAX_UPLOAD_BYTES = 512 * 1024 * 1024

sys.path.insert(0, TOOLS_DIR)

# 契约页解析拆到 studio_contract.py（只读、只吐数据结构）。这里重新导出，
# 既有调用点（parse_scenes / parse_audio_tracks / parse_total /
# build_preview_mix / PREVIEW_MIX_URL）保持原样，测试与外部脚本也不用改。
from studio_contract import (  # noqa: E402,F401
    PREVIEW_MIX_URL, build_preview_mix, parse_audio_tracks, parse_total,
    parse_scenes)


def build_chrome(total_s, scenes, mix_url=""):
    """注入块：注释标记包裹的 chrome DOM + 驱动脚本。

    mix_url 非空（HTTP 预览且混音可用）时改用单条预混音音轨，播放中途
    不再调用任何音轨的 play()；为空则保留契约页的多 <audio> 引擎。

    驱动同时暴露 window.__mcStudioAPI（同源父页直调）与 postMessage 协议
    （mcStudioCommand / mcStudioSeek / mcStudioHighlight），并上报
    mcStudioState（时间、帧号、播放/循环/速率）。`?embed=1` 且处于 iframe
    时隐藏内嵌 chrome、把快捷键转发给父页，由 Studio 服务 UI 统一接管传输条。
    注入模式（单文件浏览器打开）仍使用自带悬浮传输条。
    """
    scenes_json = json.dumps(scenes, ensure_ascii=False)
    mix_literal = json.dumps(mix_url or "")
    return f'''{MARK_BEGIN}
<style>
  #__mc-studio-chrome {{
    position: fixed; bottom: 14px; left: 50%; transform: translateX(-50%);
    height: 44px; padding: 0 14px; border-radius: 22px;
    background: rgba(10, 10, 16, 0.82); backdrop-filter: blur(10px);
    border: 1px solid rgba(255, 255, 255, 0.14); color: #e8e8f0;
    display: flex; align-items: center; gap: 10px;
    font: 13px/1 -apple-system, "Helvetica Neue", sans-serif;
    z-index: 2147483647; user-select: none;
    box-shadow: 0 6px 24px rgba(0, 0, 0, 0.45);
  }}
  #__mc-studio-chrome button {{
    background: rgba(255, 255, 255, 0.08); color: #e8e8f0; border: 0;
    border-radius: 14px; padding: 6px 11px; cursor: pointer; font: inherit;
  }}
  #__mc-studio-chrome button:hover {{ background: rgba(255, 255, 255, 0.16); }}
  #__mc-studio-bar {{ width: 240px; accent-color: #8ba0ff; }}
  #__mc-studio-scenes {{ display: flex; gap: 5px; max-width: 42vw;
    overflow-x: auto; }}
  #__mc-studio-scenes button {{ padding: 5px 9px; font-size: 12px;
    white-space: nowrap; }}
  #__mc-studio-time {{ min-width: 92px; text-align: right;
    font-variant-numeric: tabular-nums; }}
  [data-start] {{ cursor: pointer; }}
  html.mc-studio-embed .scene-lottie-host {{ cursor: grab; touch-action: none; }}
  html.mc-studio-embed .scene-lottie-host.mc-lottie-dragging {{ cursor: grabbing; }}
  html.mc-studio-embed .scene [data-mc-drag-root="true"] {{ cursor: grab; touch-action: none; }}
  html.mc-studio-embed .scene.mc-template-dragging [data-mc-drag-root="true"] {{ cursor: grabbing; }}
  .mc-studio-sel {{ outline: 3px solid #ff5c7a; outline-offset: -3px; }}
  /* Studio 实时预览是真实浏览器，没有 CEF 烘焙侧的原生视频层，
     必须让 .scene-video 可见；烘焙侧不注入本 chrome，不受影响。 */
  html.mc-studio .scene-video {{ visibility: inherit; }}
</style>
<div id="__mc-studio-chrome">
  <button id="__mc-studio-play">▶</button>
  <input id="__mc-studio-bar" type="range" min="0" max="1000" value="0">
  <span id="__mc-studio-time">0.0 / {total_s:.1f}s</span>
  <div id="__mc-studio-scenes">
    <button data-goto="0">⏮</button>
{"".join(f'    <button data-goto="{s["start"]}">{s["label"]}</button>'
         for s in scenes)}
  </div>
</div>
<script>
(function() {{
  if (window.__mcStudio) {{ return; }}
  window.__mcStudio = true;
  // 标记当前为 Studio 实时预览（区别于 CEF 烘焙）：让 .scene-video 可见、
  // 由下面的播放逻辑驱动视频。烘焙侧不注入本脚本，视频保持 visibility:hidden
  // 由 CEF 原生视频层供给画面。
  document.documentElement.classList.add("mc-studio");
  var TOTAL = {total_s};
  var MIX_URL = {mix_literal};   // 单条预混音预览音轨（空 = 多轨引擎）
  var SCENES = {scenes_json};
  var FPS = (function () {{
    var root = document.querySelector('[data-composition-id]');
    var f = root ? parseFloat(root.getAttribute('data-fps')) : NaN;
    return isFinite(f) && f > 0 ? f : 30;
  }})();
  var TOTAL_FR = Math.round(TOTAL * FPS);
  var playing = false, t = 0, raf = 0, last = 0;
  var loop = false, rate = 1;
  // 区间（in/out）：{{a, b, loop}}。rangeArmed 在每次起播时判定——只有从中
  // 途「范围内」起播才在 out 点收住 / 回卷，避免设了选区后整段预览被劫持。
  var RANGE = null, rangeArmed = false;
  // 嵌入 Studio 服务模式：父页自带传输条，内嵌 chrome 让位。
  var EMBED = /[?&]embed=1(?:&|$)/.test(location.search) &&
              window.parent !== window;
  if (EMBED) {{ document.documentElement.classList.add("mc-studio-embed"); }}
  // 重载代际 token：父页每次重载预览都换 URL 的 t=，这里给所有上行
  // 消息附上本次加载的 t=。父页只接受当前代际——重组重载后旧文档的
  // 迟到消息带旧 token 被丢弃，不会抢消费新文档的播放恢复状态。
  // （WebKit 同源导航复用 Window 对象，父页无法靠 window 身份判新旧。）
  var MC_TOKEN = (/[?&]t=(\\d+)/.exec(location.search) || ["", ""])[1];
  function mcPost(data) {{
    if (window.parent === window) {{ return; }}
    data.mcStudioToken = MC_TOKEN;
    try {{ window.parent.postMessage(data, "*"); }} catch (e) {{}}
  }}
  var bar = document.getElementById("__mc-studio-bar");
  var btn = document.getElementById("__mc-studio-play");
  var label = document.getElementById("__mc-studio-time");

  /* ---- 预览音频引擎 --------------------------------------------------
     契约页的 <audio data-start/data-duration/data-volume> 是烘焙侧的
     确定性混音清单，本身不带 autoplay/controls——浏览器里默认完全静音。
     这里把它们当作多轨时间轴素材：播放头进入窗口即按对应偏移起播，
     离开或暂停即停；只在「显式 seek」与「起播」时定位一次。

     关键：播放中绝不逐帧 seek。每次 currentTime 赋值都会让媒体重新
     缓冲、短暂静音，用 rAF 累加的时间去校正音频时钟会形成「落后→
     seek→再缓冲→再落后」的循环，听感就是断断续续。

     播放头由严格单调的 rAF 时钟驱动，正常播放时音频时钟不参与步长：
     直接把 t 覆盖成 audioClock() 会在音轨起播/切换时把游标钉在素材
     起点（新轨缓冲中 currentTime=0）；而把音频时钟当作「这一帧目标」
     做纠偏，则会在音轨起播滞后时连续多帧压低步长，游标明显减速。
     只有偏差超过死区才以极小幅度缓慢收敛。
     只注入预览页，不改写契约文件，烘焙链路不受影响。 */
  // 音画时钟纠偏：正常播放绝不干预步长；只有明显失步才缓慢收敛。
  var SKEW_DEADBAND = 0.18, SKEW_PULL = 0.002;
  var audioPend = false;
  var AUDIOS = [];
  var audioOn = true, masterVol = 1, audioBlocked = false, audioActive = 0;
  // 是否走单条预混音：true 时视频元素必须保持 muted（声音已混进那条音轨），
  // false 时视频元素自己出声，静音与音量也要跟着它走。
  var audioMixed = false;
  (function initAudio() {{
    if (MIX_URL) {{
      audioMixed = true;
      // 单条预混音：所有素材已在服务端按 start/volume 对齐成一条时间轴。
      // 播放中途不再有任何元素首次 play()，Safari 的解码器/输出设备同步
      // 初始化开销全部集中在起播那一帧，不再打断 00:01.37 / 00:03.90
      // 附近的渲染帧。契约页原有的 <audio> 保留给烘焙链路，但不加载、不播放。
      [].forEach.call(document.querySelectorAll("audio"), function (el) {{
        el.preload = "none";
        el.setAttribute("data-mc-audio", "mixed");
      }});
      var mix = document.createElement("audio");
      mix.src = MIX_URL;
      mix.preload = "auto";
      mix.volume = masterVol;
      mix.muted = false;
      mix.playbackRate = 1;
      mix.setAttribute("data-mc-audio", "idle");
      document.body.appendChild(mix);
      AUDIOS.push({{ el: mix, start: 0, dur: TOTAL + 0.5, vol: 1,
                     pending: false, warming: false, warmed: false }});
      return;
    }}
    [].forEach.call(document.querySelectorAll("audio"), function (el) {{
      var st = parseFloat(el.getAttribute("data-start") || "0");
      var du = parseFloat(el.getAttribute("data-duration") || "0");
      var vo = parseFloat(el.getAttribute("data-volume") || "1");
      st = isFinite(st) ? st : 0;
      du = (isFinite(du) && du > 0) ? du : Infinity;
      vo = isFinite(vo) ? vo : 1;
      el.preload = "auto";
      el.volume = Math.max(0, Math.min(1, vo * masterVol));
      el.muted = false;
      el.playbackRate = 1;
      el.setAttribute("data-mc-audio", "idle");
      AUDIOS.push({{ el: el, start: st, dur: du, vol: vo,
                     pending: false, warming: false, warmed: false }});
    }});
    // 多轨引擎（无预混音：注入模式 / ffmpeg 缺失的降级路径）里也要让
    // 视频元素自己出声。契约页把它们写成 muted（画面走原生层/自身解码，
    // 声音本应由服务端混音供给），一旦混音不可用而这里不解锁，导入素材
    // 的工程就完全静音——画面对、一点声音都没有。
    [].forEach.call(document.querySelectorAll("video"), function (v) {{
      if (v.getAttribute("data-has-audio") === "false") {{ return; }}
      v.muted = false;
    }});
  }})();
  // 预热：页面加载后把每条音轨静音起播一次再停回 0，让解码器与音频
  // 输出管线提前初始化。否则播放中途第 2、3 个 SFX（以及各段旁白）首次
  // play() 会同步初始化设备 + 解码 WAV，阻塞主线程数帧，垂直游标就会在
  // 00:01.37 / 00:03.90 前几帧突然变卡。静音自动播放无需用户手势；
  // 被策略拦截时不置 warmed，等首次手势 unlockAudio() 重试。
  function warmAudio() {{
    AUDIOS.forEach(function (a) {{
      if (a.warmed || a.warming) {{ return; }}
      var el = a.el;
      a.warming = true;
      try {{
        el.muted = true;
        var p = el.play();
        var ok = function () {{
          try {{ el.pause(); el.currentTime = 0; }} catch (e) {{}}
          if (playing) {{ el.muted = !audioOn; }}
          a.warming = false; a.warmed = true;
          setAudioAttr(a, "idle");
        }};
        var fail = function () {{
          try {{ el.pause(); el.currentTime = 0; }} catch (e) {{}}
          if (playing) {{ el.muted = !audioOn; }}
          a.warming = false;
        }};
        if (p && p.then) {{ p.then(ok, fail); }} else {{ ok(); }}
        // 兜底：万一 play() 的 Promise 既不 resolve 也不 reject，别让
        // a.warming 永远为 true 而把这条音轨从 syncAudio 里排除掉。
        setTimeout(function () {{ if (a.warming) {{ fail(); }} }}, 800);
      }} catch (e) {{
        if (playing) {{ el.muted = !audioOn; }}
        a.warming = false;
      }}
    }});
  }}
  // 仅预加载元数据，不在页面刚加载未播放时抢播所有音轨，避免 Safari 刷新瞬间漏出声。
  AUDIOS.forEach(function (a) {{ try {{ a.el.muted = true; }} catch (e) {{}} }});
  // 音频参考时钟：取「与当前播放时间最接近」且确实在推进的音轨，换算回
  // 全局时间轴（秒）。无可用轨（静音 / 纯画面段 / 素材间隙 / 起播缓冲）
  // 时返回 -1，此时仍由 rAF 计时。
  //  1) 必须 currentTime > 0.02：刚起播或还在缓冲的轨 currentTime≈0，
  //     早先用 a.start + 0 当主时钟，会把 t 钉在素材起点整整若干帧；
  //  2) 不按 DOM 顺序取「第一条」，而是取最接近 ref 的一条：音轨陆续
  //     启停换源时不会带来时间跳变。
  function audioClock(ref) {{
    var best = -1, bestErr = Infinity;
    for (var i = 0; i < AUDIOS.length; i++) {{
      var a = AUDIOS[i], el = a.el;
      if (a.warming || el.paused || el.ended || el.readyState < 2 ||
          el.currentTime <= 0.02) {{ continue; }}
      var c = a.start + el.currentTime;
      var err = Math.abs(c - ref);
      if (err < bestErr) {{ bestErr = err; best = c; }}
    }}
    return best;
  }}
  function audioState() {{
    return {{ enabled: audioOn, blocked: audioBlocked, volume: masterVol,
      tracks: AUDIOS.length, active: audioActive }};
  }}
  function setAudioAttr(a, s) {{
    if (a.el.getAttribute("data-mc-audio") !== s) {{
      a.el.setAttribute("data-mc-audio", s);
    }}
  }}
  function applyVolumes() {{
    AUDIOS.forEach(function (a) {{
      a.el.muted = !audioOn;
      a.el.volume = Math.max(0, Math.min(1, a.vol * masterVol));
    }});
    // 多轨引擎下视频元素自身就是音源：总静音 / 总音量要同步作用到它，
    // 否则按 M 后画面静了、素材原声还在响。混音模式下它必须保持 muted。
    if (!audioMixed) {{
      [].forEach.call(document.querySelectorAll("video"), function (v) {{
        if (v.getAttribute("data-has-audio") === "false") {{ return; }}
        v.muted = !audioOn;
        v.volume = Math.max(0, Math.min(1, masterVol));
      }});
    }}
  }}
  function syncAudio(sec, isPlaying, forceSeek) {{
    var active = 0;
    var pr = Math.max(0.1, Math.min(4, rate));
    AUDIOS.forEach(function (a) {{
      if (a.warming) {{ return; }}  // 预热中不碰，避免状态互相打架
      var el = a.el, local = sec - a.start;
      var inside = local >= -0.02 && local < a.dur;
      // 每帧重写同一个 playbackRate 也可能触发媒体管线重配，只在变化时写。
      if (el.playbackRate !== pr) {{ el.playbackRate = pr; }}
      if (!audioOn || !isPlaying || !inside) {{
        if (!el.paused) {{ el.pause(); }}
        // 暂停 / 静音 / 窗口外时只在显式 seek 对位，避免暂停态反复缓冲。
        if (inside && forceSeek) {{
          try {{ el.currentTime = Math.max(0, local); }} catch (e) {{}}
        }}
        setAudioAttr(a, audioOn ? "idle" : "muted");
        return;
      }}
      // 短音效播完后，窗口尚未结束的这段时间别再每帧定位：给 paused
      // 媒体反复赋 currentTime 会重新解码/缓冲（边界掉帧），还可能让
      // 同一音效被反复 play()。显式 seek 时走正常路径重新起播。
      if (!forceSeek && el.paused &&
          el.getAttribute("data-mc-audio") === "done") {{ return; }}
      var want = Math.max(0, local);
      // 只在「显式 seek」或「起播」时定位一次。播放中绝不逐帧 seek：
      // 每次 currentTime 赋值都会重新缓冲、短暂静音，用 rAF 时间反复
      // 校正音频时钟会形成「落后→seek→再缓冲→再落后」的循环。
      if (forceSeek || el.paused) {{
        try {{ el.currentTime = want; }} catch (e) {{}}
      }}
      // 素材实长可能短于 data-duration（SFX 常见）：播完后停手，避免
      // 同一音效在窗口内被每帧重新 play() 反复重播。
      el.muted = !audioOn;
      if (!forceSeek && (el.ended ||
          (isFinite(el.duration) && el.duration > 0 &&
           el.currentTime >= el.duration - 0.03))) {{
        if (!el.paused) {{ el.pause(); }}
        setAudioAttr(a, "done");
        return;
      }}
      // 自动播放被拦后停手，等真实用户手势 unlockAudio() 再重试，
      // 避免每帧一次被拒的 play() / 状态风暴。
      if (el.paused && !a.pending && !audioBlocked) {{
        a.pending = true;
        var p = el.play();
        if (p && p.then) {{
          p.then(function () {{ a.pending = false; }},
                 function () {{
                   a.pending = false;
                   audioBlocked = true;
                   setAudioAttr(a, "blocked");
                   report();
                 }});
        }} else {{ a.pending = false; }}
      }}
      if (!el.paused) {{ active++; setAudioAttr(a, "playing"); }}
    }});
    audioActive = active;
  }}
  // 浏览器自动播放策略：首次真实用户手势到达后重试被拦的 play()。
  function unlockAudio() {{
    audioBlocked = false;
    applyVolumes();
    warmAudio();  // 手势后重试被自动播放策略拦下的预热
    if (audioOn && playing) {{ syncAudio(t, true, false); }}
    report();
  }}
  document.addEventListener("pointerdown", unlockAudio, true);
  document.addEventListener("keydown", unlockAudio, true);

  function drive(sec, forceSeek) {{
    // 状态上报放在最前：父页播放头先拿到本帧时间，后面的 GSAP 定位、
    // 场景可见性切换与音轨首次解码都不会推迟这条消息。
    report();
    // 与烘焙 seek 语义同源：注册表 totalTime（秒）+ 毫秒可见性。
    Object.values(window.__timelines || {{}}).forEach(function (tl) {{
      try {{
        if (typeof tl.pause === "function") {{ tl.pause(); }}
        if (typeof tl.totalTime === "function") {{
          tl.totalTime(sec + 1e-3, true);
        }} else if (typeof tl.seek === "function") {{ tl.seek(sec); }}
      }} catch (e) {{}}
    }});
    // GSAP 定位会抑制回调，而 Lottie 只订阅 onUpdate，需显式补当前帧。
    if (typeof window.__mcLottieSeek === "function") {{
      try {{ window.__mcLottieSeek(sec + 1e-3); }} catch (e) {{}}
    }}
    if (typeof window.__mcApplyTimeline === "function") {{
      try {{ window.__mcApplyTimeline(sec * 1000); }} catch (e) {{}}
    }} else if (typeof window.seek === "function") {{
      try {{ window.seek(sec * 1000); }} catch (e) {{}}
    }}
    // 场景窗口可见性（预览与 bake 同源语义）：按 data-start/duration 切
    // 每个 clip 的 visibility——animation="none" 的场景（导入接缝/叠加
    // 轨）没有入场 tween，可见性只能在这里按窗口切换，否则它们从 t=0
    // 就叠在最上层盖住主轨（预览与导出不一致的根因）。
    for (var si = 0; si < SCENES.length; si++) {{
      var scE = document.getElementById(SCENES[si].id);
      if (!scE) {{ continue; }}
      var stS = parseFloat(scE.getAttribute("data-start") || "0");
      var duS = parseFloat(scE.getAttribute("data-duration") || "0");
      scE.style.visibility =
        (sec >= stS - 0.02 && sec <= stS + duS + 0.05) ? "visible" : "hidden";
    }}
    // 视频元素同步到时间轴位置（Studio 实时预览是真实浏览器，需显式
    // play/pause；烘焙侧由 CEF 原生视频层供给画面，不依赖此逻辑）。
    // 播放态只在进入本窗口时 play 一次、离开时 pause——绝不逐帧 seek，
    // 否则每次 currentTime 赋值都会让解码器重新缓冲（同音频的卡顿根因）。
    try {{
      var vids = document.querySelectorAll("video");
      for (var vi = 0; vi < vids.length; vi++) {{
        var v = vids[vi];
        var vs = parseFloat(v.getAttribute("data-start") || "0");
        var vd = parseFloat(v.getAttribute("data-duration") || "0");
        // 源内起点（片段切割产物）：窗口判定用时间轴局部时刻 loc，
        // 取帧用源内时刻 loc + vf——两者不能混，否则 vf>0 的窗口会提前关。
        // 属性单位与 data-start 一致（秒），直接相加即可。
        var vf = parseFloat(v.getAttribute("data-media-start") || "0");
        var loc = sec - vs;
        var at = Math.max(0, loc + vf);
        var inWin = loc >= -0.02 && loc <= vd + 0.05;
        // video 可见性跟随窗口（visibility inherit 语义下父场景
        // hidden 时 video 也该 hidden——强制 visible 会盖住主轨）。
        v.style.visibility = inWin ? "visible" : "hidden";
        if (playing && inWin) {{
          if (v.paused) {{
            if (Math.abs(v.currentTime - at) > 0.05) {{
              try {{ v.currentTime = at; }} catch (e) {{}}
            }}
            var vp = v.play();
            if (vp && vp.catch) {{ vp.catch(function () {{}}); }}
          }}
        }} else {{
          if (!v.paused) {{ try {{ v.pause(); }} catch (e) {{}} }}
          if (inWin) {{  // 暂停态拖拽：定位到对应帧以便预览
            if (Math.abs(v.currentTime - at) > 0.05) {{
              try {{ v.currentTime = at; }} catch (e) {{}}
            }}
          }} else if (Math.abs(v.currentTime - vf) > 0.05) {{
            try {{ v.currentTime = vf; }} catch (e) {{}}  // 离开窗口复位到起点，下次从源内起点播
          }}
        }}
      }}
    }} catch (e) {{}}
    // 音频同步移出 rAF 帧：新音轨首次 play() 会同步初始化解码器与输出
    // 设备。显式 seek 仍同步对位（拖拽 / 暂停态无流畅度要求）。
    if (forceSeek) {{
      syncAudio(sec, playing, true);
    }} else if (!audioPend) {{
      audioPend = true;
      setTimeout(function () {{
        audioPend = false;
        syncAudio(t, playing, false);
      }}, 0);
    }}
    bar.value = TOTAL > 0 ? Math.round(sec / TOTAL * 1000) : 0;
    label.textContent = sec.toFixed(1) + "s · 帧 " +
      Math.min(TOTAL_FR, Math.round(sec * FPS)) + "/" + TOTAL_FR;
  }}
  function report() {{
    if (window.parent === window) {{ return; }}
    mcPost({{
      mcStudioTime: t, total: TOTAL,
      frame: Math.round(t * FPS), frames: TOTAL_FR, fps: FPS,
      playing: playing, loop: loop, rate: rate, audio: audioState(),
      range: RANGE,
      mcStudioState: {{ time: t, frame: Math.round(t * FPS),
        frames: TOTAL_FR, fps: FPS, total: TOTAL,
        playing: playing, loop: loop, rate: rate, audio: audioState(),
        range: RANGE }}
    }});
  }}
  // 播放时钟：t 严格单调，只由 rAF 累加推进，正常播放时完全匀速。
  // 两种曾导致边界卡顿的做法都不再用：
  //  1) 直接 t = clock：新轨缓冲中 currentTime=0，把游标钉在 a.start；
  //  2) 把 clock 当作这一帧的目标做牵引：新 SFX 起播时音频时钟会短暂
  //     滞后，want 恒为负并被压到步长下限，连续多帧只有 60% 速度，
  //     观感就是「第二/第三个音效开始时游标顿一下，之后正常」。
  // 现在只有偏差超过 SKEW_DEADBAND 才以 SKEW_PULL/帧 缓慢收敛，
  // 日常播放（含所有音轨边界）步长恒为 dt*rate。
  function frame(now) {{
    if (!playing) {{ return; }}
    var dt = (now - last) / 1000; last = now;
    if (!(dt > 0)) {{ dt = 0; }}
    dt = Math.min(dt, 0.1);  // 切后台 / 掉帧时不让时间一次跳太多
    var step = dt * rate;
    var clock = audioClock(t), skew = clock - t;
    if (clock >= 0 && Math.abs(skew) > SKEW_DEADBAND &&
        Math.abs(skew) < 0.6) {{
      var pull = Math.max(-SKEW_PULL, Math.min(SKEW_PULL, skew * 0.01));
      step = Math.max(step * 0.75, step + pull);  // 单调下限，绝不倒退
    }}
    t = Math.min(TOTAL, t + step);
    drive(t);
    // 区间优先于整段：仅当本次起播落在选区内才在 out 点收住。
    if (RANGE && rangeArmed && t >= RANGE.b) {{
      if (RANGE.loop) {{
        playing = true; last = now; goto(RANGE.a);
        raf = requestAnimationFrame(frame);
        return;
      }}
      t = RANGE.b;
      playing = false; btn.textContent = "▶";
      if (raf) {{ cancelAnimationFrame(raf); raf = 0; }}
      drive(t, true);
      pauseVideos();
      syncAudio(t, false, false);
      report();
      return;
    }}
    if (t >= TOTAL) {{
      if (loop || window.__mcStudioLoop) {{
        // 回到起点时重新定位音轨：避免上一轮 done 短路让音效不再起播。
        playing = true; last = now; goto(0);
        raf = requestAnimationFrame(frame);
        return;
      }}
      playing = false; btn.textContent = "▶"; report();
      return;
    }}
    raf = requestAnimationFrame(frame);
  }}
  function play() {{
    if (playing) {{ return; }}
    // 起点落在选区内 → 本次播放按区间收束；落在区外 → 正常播到结尾。
    rangeArmed = !!(RANGE && t >= RANGE.a - 0.001 && t < RANGE.b - 0.001);
    if (t >= TOTAL) {{ t = 0; }}
    playing = true; last = performance.now();
    btn.textContent = "⏸";
    drive(t, true);  // 立刻起播音轨，不等下一帧
    raf = requestAnimationFrame(frame);
  }}
  // 暂停时显式停掉正在播放的视频：drive() 里的 play/pause 逻辑只在播放态
  // 或 seek 时运行，rAF 一停视频会自己继续播（用户看到「暂停没生效」）。
  function pauseVideos() {{
    try {{
      var vids = document.querySelectorAll("video");
      for (var i = 0; i < vids.length; i++) {{
        var v = vids[i];
        if (!v.paused) {{ try {{ v.pause(); }} catch (e) {{}} }}
      }}
    }} catch (e) {{}}
  }}
  function pause() {{
    playing = false; btn.textContent = "▶";
    if (raf) {{ cancelAnimationFrame(raf); raf = 0; }}
    pauseVideos();
    syncAudio(t, false, false);
    report();
  }}
  function goto(sec) {{
    t = Math.max(0, Math.min(TOTAL, sec));
    drive(t, true);
  }}
  function step(frames) {{
    pause(); goto(t + frames / FPS);
  }}
  function setLoop(on) {{ loop = !!on; window.__mcStudioLoop = loop; report(); }}
  // 设定 / 清除播放区间。传 null（或无效值）即恢复整段播放。
  function setRange(r) {{
    if (!r || typeof r.a !== "number" || typeof r.b !== "number") {{
      RANGE = null;
    }} else {{
      var ra = Math.max(0, Math.min(TOTAL, r.a));
      var rb = Math.max(0, Math.min(TOTAL, r.b));
      RANGE = (rb - ra > 0.01) ? {{ a: ra, b: rb, loop: !!r.loop }} : null;
    }}
    report();
  }}
  function setRate(r) {{
    rate = Math.max(0.1, Math.min(4, r || 1));
    syncAudio(t, playing, false);
    report();
  }}
  function setMuted(m) {{
    audioOn = !m;
    applyVolumes();
    syncAudio(t, playing, false);
    report();
  }}
  function setVolume(v) {{
    var n = Number(v);
    masterVol = isFinite(n) ? Math.max(0, Math.min(1, n)) : 1;
    applyVolumes();
    report();
  }}
  // 同源父页可直接调用的预览 API（Studio 服务模式）；postMessage 为降级路径。
  window.__mcStudioAPI = {{
    play: play, pause: pause,
    toggle: function () {{ playing ? pause() : play(); }},
    seek: goto, step: step, setLoop: setLoop, setRate: setRate,
    setRange: setRange,
    setMuted: setMuted, setVolume: setVolume,
    enableAudio: unlockAudio, audioState: audioState,
    state: function () {{
      return {{ time: t, total: TOTAL, frame: Math.round(t * FPS),
        frames: TOTAL_FR, fps: FPS, playing: playing, loop: loop,
        rate: rate, audio: audioState(), range: RANGE }};
    }}
  }};
  btn.addEventListener("click", function () {{
    playing ? pause() : play();
  }});
  bar.addEventListener("input", function () {{
    pause(); goto(TOTAL * (parseFloat(bar.value) / 1000));
  }});
  document.getElementById("__mc-studio-scenes")
    .addEventListener("click", function (ev) {{
      var g = ev.target.getAttribute && ev.target.getAttribute("data-goto");
      if (g === null || g === undefined) {{ return; }}
      pause(); goto(parseFloat(g));
    }});
  // Studio 服务的时间轴联动：父页面 postMessage {{mcStudioSeek: 秒}}。
  window.addEventListener("message", function (ev) {{
    var d = ev.data || {{}};
    if (typeof d.mcStudioSeek === "number") {{
      pause(); goto(d.mcStudioSeek);
    }}
    if (d.mcStudioCommand) {{
      var c = d.mcStudioCommand, v = d.mcStudioValue;
      if (c === "play") {{ play(); }}
      else if (c === "pause") {{ pause(); }}
      else if (c === "toggle") {{ playing ? pause() : play(); }}
      else if (c === "step") {{ step(Number(v) || 1); }}
      else if (c === "goto") {{ pause(); goto(Number(v) || 0); }}
      else if (c === "loop") {{ setLoop(v); }}
      else if (c === "range") {{ setRange(v); }}
      else if (c === "rate") {{ setRate(Number(v) || 1); }}
      else if (c === "setMuted") {{ setMuted(!!v); }}
      else if (c === "setVolume") {{ setVolume(v); }}
      else if (c === "enableAudio") {{ unlockAudio(); }}
    }}
    if (typeof d.mcStudioHighlight === "number") {{
      var sc = SCENES[d.mcStudioHighlight];
      var el = sc ? document.getElementById(sc.id) : null;
      if (el) {{
        el.classList.add("mc-studio-sel");
        if (lastSel && lastSel !== el) {{
          lastSel.classList.remove("mc-studio-sel");
        }}
        lastSel = el;
      }}
    }}
  }});
  var lastSel = null;
  var lottieDrag = null, templateDrag = null, suppressClick = false;
  function sceneIndex(scene) {{
    if (!scene) {{ return -1; }}
    for (var i = 0; i < SCENES.length; i++) {{
      if (SCENES[i].id === scene.id) {{ return i; }}
    }}
    return -1;
  }}
  function playbackState() {{
    return {{ playing: playing, loop: loop, rate: rate, muted: !audioOn }};
  }}
  function suppressDragClick() {{
    suppressClick = true;
    setTimeout(function () {{ suppressClick = false; }}, 0);
  }}
  function setLottiePosition(host, x, y) {{
    host.style.setProperty("--lottie-x", (x * 100) + "%");
    host.style.setProperty("--lottie-y", (y * 100) + "%");
    host.setAttribute("data-lottie-x", String(x));
    host.setAttribute("data-lottie-y", String(y));
  }}
  function moveLottie(ev) {{
    if (!lottieDrag || ev.pointerId !== lottieDrag.pointerId) {{ return; }}
    ev.preventDefault();
    var rect = lottieDrag.rect;
    var x = (ev.clientX - lottieDrag.offsetX - rect.left) / rect.width;
    var y = (ev.clientY - lottieDrag.offsetY - rect.top) / rect.height;
    lottieDrag.x = Math.max(0, Math.min(1, x));
    lottieDrag.y = Math.max(0, Math.min(1, y));
    if (Math.abs(ev.clientX - lottieDrag.pointerX) > 2 ||
        Math.abs(ev.clientY - lottieDrag.pointerY) > 2) {{
      lottieDrag.moved = true;
    }}
    setLottiePosition(lottieDrag.host, lottieDrag.x, lottieDrag.y);
  }}
  function finishLottieDrag(ev, commit) {{
    if (!lottieDrag || ev.pointerId !== lottieDrag.pointerId) {{ return; }}
    if (commit) {{ moveLottie(ev); }}
    var drag = lottieDrag;
    lottieDrag = null;
    drag.host.classList.remove("mc-lottie-dragging");
    if (drag.host.hasPointerCapture && drag.host.hasPointerCapture(ev.pointerId)) {{
      drag.host.releasePointerCapture(ev.pointerId);
    }}
    if (!commit) {{
      setLottiePosition(drag.host, drag.startX, drag.startY);
      return;
    }}
    if (drag.moved) {{ suppressDragClick(); }}
    var x = Math.round(drag.x * 10000) / 10000;
    var y = Math.round(drag.y * 10000) / 10000;
    setLottiePosition(drag.host, x, y);
    mcPost({{
      mcStudioLottiePosition: {{ idx: drag.idx, x: x, y: y,
        playback: drag.playback }}
    }});
  }}
  function templateContentNode(scene, target) {{
    var node = target.closest('[data-mc-drag-root="true"]');
    return node && scene.contains(node) ? node : null;
  }}
  function templateNodeVisible(node) {{
    for (var current = node; current && current.nodeType === 1;
         current = current.parentElement) {{
      var style = getComputedStyle(current);
      if (style.display === "none" || style.visibility === "hidden" ||
          style.visibility === "collapse" || parseFloat(style.opacity) <= 0.05) {{
        return false;
      }}
    }}
    var rect = node.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }}
  function templateNodeAtPoint(scene, x, y) {{
    if (typeof document.elementsFromPoint === "function") {{
      var hits = document.elementsFromPoint(x, y);
      for (var i = 0; i < hits.length; i++) {{
        var node = templateContentNode(scene, hits[i]);
        if (node && templateNodeVisible(node)) {{ return node; }}
      }}
      return null;
    }}
    var target = document.elementFromPoint(x, y);
    var fallback = target && templateContentNode(scene, target);
    return fallback && templateNodeVisible(fallback) ? fallback : null;
  }}
  function templateOffset(node) {{
    return {{
      x: parseFloat(node.getAttribute("data-mc-offset-x")) || 0,
      y: parseFloat(node.getAttribute("data-mc-offset-y")) || 0
    }};
  }}
  function setTemplatePosition(node, x, y) {{
    node.style.setProperty("--mc-drag-x", x + "px");
    node.style.setProperty("--mc-drag-y", y + "px");
    node.setAttribute("data-mc-offset-x", String(x));
    node.setAttribute("data-mc-offset-y", String(y));
  }}
  function moveTemplate(ev) {{
    if (!templateDrag || ev.pointerId !== templateDrag.pointerId) {{ return; }}
    ev.preventDefault();
    var drag = templateDrag;
    if (Math.abs(ev.clientX - drag.pointerX) > 2 ||
        Math.abs(ev.clientY - drag.pointerY) > 2) {{
      drag.moved = true;
    }}
    drag.x = Math.max(-drag.rect.width, Math.min(drag.rect.width,
        drag.startX + ev.clientX - drag.pointerX));
    drag.y = Math.max(-drag.rect.height, Math.min(drag.rect.height,
        drag.startY + ev.clientY - drag.pointerY));
    setTemplatePosition(drag.node, drag.x, drag.y);
  }}
  function finishTemplateDrag(ev, commit) {{
    if (!templateDrag || ev.pointerId !== templateDrag.pointerId) {{ return; }}
    if (commit) {{ moveTemplate(ev); }}
    var drag = templateDrag;
    templateDrag = null;
    drag.scene.classList.remove("mc-template-dragging");
    if (drag.scene.hasPointerCapture && drag.scene.hasPointerCapture(ev.pointerId)) {{
      drag.scene.releasePointerCapture(ev.pointerId);
    }}
    if (!commit) {{
      setTemplatePosition(drag.node, drag.startX, drag.startY);
      return;
    }}
    if (drag.moved) {{ suppressDragClick(); }}
    var x = Math.round(drag.x * 100) / 100;
    var y = Math.round(drag.y * 100) / 100;
    setTemplatePosition(drag.node, x, y);
    mcPost({{
      mcStudioElementPosition: {{ idx: drag.idx, offsetX: x, offsetY: y,
        key: drag.key || "", playback: drag.playback }}
    }});
  }}
  document.addEventListener("pointerdown", function (ev) {{
    if (!EMBED || ev.button !== 0 || lottieDrag || templateDrag) {{ return; }}
    var host = ev.target.closest(".scene-lottie-host");
    if (host) {{
      var scene = host.closest(".scene");
      var idx = sceneIndex(scene);
      var rect = scene.getBoundingClientRect();
      var hostRect = host.getBoundingClientRect();
      if (idx < 0 || rect.width <= 0 || rect.height <= 0) {{ return; }}
      var playback = playbackState();
      var centerX = hostRect.left + hostRect.width / 2;
      var centerY = hostRect.top + hostRect.height / 2;
      lottieDrag = {{
        pointerId: ev.pointerId, host: host, idx: idx, rect: rect,
        pointerX: ev.clientX, pointerY: ev.clientY, moved: false,
        offsetX: ev.clientX - centerX, offsetY: ev.clientY - centerY,
        x: (centerX - rect.left) / rect.width,
        y: (centerY - rect.top) / rect.height,
        startX: (centerX - rect.left) / rect.width,
        startY: (centerY - rect.top) / rect.height,
        playback: playback
      }};
      host.classList.add("mc-lottie-dragging");
      host.setPointerCapture(ev.pointerId);
      ev.preventDefault();
      mcPost({{ mcStudioSelect: idx }});
      return;
    }}
    var templateScene = ev.target.closest(".scene");
    var templateNode = templateScene && templateNodeAtPoint(
      templateScene, ev.clientX, ev.clientY);
    if (!templateScene ||
        templateScene.getAttribute("data-mc-draggable") !== "true" ||
        !templateNode) {{ return; }}
    var templateIdx = sceneIndex(templateScene);
    var templateRect = templateScene.getBoundingClientRect();
    if (templateIdx < 0 || templateRect.width <= 0 || templateRect.height <= 0) {{ return; }}
    var templatePlayback = playbackState();
    var offset = templateOffset(templateNode);
    templateDrag = {{
      pointerId: ev.pointerId, scene: templateScene, node: templateNode,
      idx: templateIdx, key: templateNode.getAttribute("data-mc-drag-id") || "",
      rect: templateRect, pointerX: ev.clientX, pointerY: ev.clientY,
      moved: false, startX: offset.x, startY: offset.y,
      x: offset.x, y: offset.y, playback: templatePlayback
    }};
    templateScene.classList.add("mc-template-dragging");
    templateScene.setPointerCapture(ev.pointerId);
    ev.preventDefault();
    mcPost({{ mcStudioSelect: templateIdx }});
  }}, true);
  document.addEventListener("pointermove", function (ev) {{
    moveLottie(ev);
    moveTemplate(ev);
  }}, true);
  document.addEventListener("pointerup", function (ev) {{
    finishLottieDrag(ev, true);
    finishTemplateDrag(ev, true);
  }}, true);
  document.addEventListener("pointercancel", function (ev) {{
    finishLottieDrag(ev, false);
    finishTemplateDrag(ev, false);
  }}, true);
  document.addEventListener("lostpointercapture", function (ev) {{
    finishLottieDrag(ev, false);
    finishTemplateDrag(ev, false);
  }}, true);
  // 元素语义类 → spec 字段映射（元素级画布：点哪个元素，编辑器就
  // 定位到哪个字段）。自定义模板元素（data-tpl）按类名近似映射。
  var FIELD_BY_CLASS = [
    ["scene-title", "text"], ["scene-subtitle", "subtitle"],
    ["scene-body", "text"], ["scene-item", "content"],
    ["scene-heading", "text"], ["scene-list-item", "content"],
    ["scene-stat-value", "value"], ["scene-stat-desc", "description"],
    ["scene-quote", "quote"], ["scene-quote-author", "author"],
    ["scene-caption", "narration"]
  ];
  // 预览点选联动：点击场景元素 → 高亮 + 上报父页选中（Remotion 式
  // "预览里点 → 编辑器选中"闭环）；元素级：命中的具体元素类名一并
  // 上报（父页定位 Inspector 对应字段）。
  document.addEventListener("click", function (ev) {{
    var el = ev.target.closest("[data-start]");
    if (!el || el.tagName === "AUDIO") {{ return; }}
    var scene = el.closest(".scene");
    if (!scene) {{ return; }}
    var idx = -1;
    for (var i = 0; i < SCENES.length; i++) {{
      if (SCENES[i].id === scene.id) {{ idx = i; break; }}
    }}
    if (idx < 0) {{ return; }}
    scene.classList.add("mc-studio-sel");
    if (lastSel && lastSel !== scene) {{
      lastSel.classList.remove("mc-studio-sel");
    }}
    lastSel = scene;
    var field = "";
    var hit = ev.target.closest(
      ".scene-title,.scene-subtitle,.scene-body,.scene-item," +
      ".scene-heading,.scene-list-item,.scene-stat-value," +
      ".scene-stat-desc,.scene-quote,.scene-quote-author,.scene-caption");
    if (hit) {{
      for (var j = 0; j < FIELD_BY_CLASS.length; j++) {{
        if (hit.classList.contains(FIELD_BY_CLASS[j][0])) {{
          field = FIELD_BY_CLASS[j][1];
          break;
        }}
      }}
    }}
    mcPost({{ mcStudioSelect: idx, mcStudioField: field }});
  }}, true);
  document.addEventListener("keydown", function (ev) {{
    if (ev.target && (ev.target.isContentEditable ||
        /^(INPUT|TEXTAREA|SELECT)$/.test(ev.target.tagName || ""))) {{
      return;
    }}
    // 嵌入模式：快捷键统一交给父页预览区处理，避免两套逻辑抢焦点。
    if (EMBED) {{
      if (ev.code === "Space" || ev.code.indexOf("Arrow") === 0) {{
        ev.preventDefault();
      }}
      mcPost({{
        mcStudioKey: ev.code, shiftKey: ev.shiftKey,
        metaKey: ev.metaKey, ctrlKey: ev.ctrlKey
      }});
      return;
    }}
    if (ev.code === "Space" && ev.target === document.body) {{
      ev.preventDefault(); playing ? pause() : play();
    }} else if (ev.code === "ArrowLeft" || ev.code === "ArrowRight") {{
      // 帧步进：±1 帧（Shift = ±10 帧）——Remotion 式逐帧编辑。
      ev.preventDefault();
      var frames = (ev.code === "ArrowRight" ? 1 : -1) *
                   (ev.shiftKey ? 10 : 1);
      step(frames);
    }}
  }});
  // 嵌入模式：内嵌传输条让位给父页预览区的统一控制条。
  if (EMBED) {{
    var chrome = document.getElementById("__mc-studio-chrome");
    if (chrome) {{ chrome.style.display = "none"; }}
  }}
  drive(0);
}})();
</script>
{MARK_END}'''


def rewrite_asset_srcs(html, external_files=None):
    """HTTP 预览专用：把绝对文件路径映射为可服务 URL。

    compose 为内置 SFX 写入的是绝对路径（供 file:// 烘焙解析），浏览器
    在 http://127.0.0.1:8120/preview 下会请求 `/Users/.../whoosh.wav`。
    项目根内的文件走 ROOT_ASSET_PREFIX；从外部目录导入的素材只有在
    external_files（spec 显式登记过的 realpath 集合）里才映射到
    EXTERNAL_ASSET_PREFIX。spec 目录下的相对路径、外部 URL、data: 一律
    不动。契约文件内容不变，烘焙语义不受影响。
    """
    base = os.path.realpath(ROOT_DIR)
    external = set(external_files or ())

    def repl(m):
        src = m.group(2)
        if not src.startswith("/") or src.startswith("//"):
            return m.group(0)
        full = os.path.realpath(urllib.parse.unquote(src))
        # 已登记在白名单的外部素材：无论文件此刻是否存在都改写为只读 URL，
        # 避免文件被移动/删除后退化为裸绝对路径（浏览器会当成 URL → 404）。
        if full in external:
            return (m.group(1) + EXTERNAL_ASSET_PREFIX +
                    urllib.parse.quote(full.lstrip("/"), safe="/") + m.group(3))
        if not os.path.isfile(full):
            return m.group(0)
        if full.startswith(base + os.sep):
            rel = os.path.relpath(full, base).replace(os.sep, "/")
            return (m.group(1) + ROOT_ASSET_PREFIX +
                    urllib.parse.quote(rel) + m.group(3))
        return m.group(0)

    return re.sub(r'(<(?:audio|video|source|img)\b[^>]*?\bsrc=")([^"]+)(")',
                  repl, html, flags=re.S)


def inject(html, for_http=False, mix_url="", external_files=None):
    """幂等注入：已存在 chrome 则先剥离旧块再重注入（spec 变更后可重生成）。

    for_http=True 时额外改写契约页的绝对素材路径（仅服务模式需要）。
    mix_url 非空时预览改用单条预混音（仅服务模式，契约文件不变）。
    """
    if MARK_BEGIN in html:
        html = re.sub(re.escape(MARK_BEGIN) + r"[\s\S]*?" + re.escape(MARK_END),
                      "", html)
    if for_http:
        html = rewrite_asset_srcs(html, external_files)
    scenes = parse_scenes(html)
    total = parse_total(html, scenes)
    chrome = build_chrome(total, scenes, mix_url)
    if "</body>" in html:
        return html.replace("</body>", chrome + "\n</body>", 1)
    return html + "\n" + chrome


# ---------------------------------------------------------------------------
# 服务模式（xmedia Studio：本地服务 + 浏览器 UI）
# ---------------------------------------------------------------------------

# Studio UI：独立文件按请求读取——UI 改动刷新浏览器即生效
# （无需重启服务，工程级开发闭环）。
STUDIO_UI_PATH = os.path.join(TOOLS_DIR, "studio_ui.html")


# ffmpeg/ffprobe 子进程的环境净化：托管运行时（及部分 IDE）会注入
# LD_LIBRARY_PATH 指向自带库，与系统 ffmpeg 的插件依赖
# （rubberband/zimg 等的 GLIBCXX 版本）冲突——实测抽帧/波形全数失败。
# 统一剥掉该变量再 spawn（THUMB/waveform/bake 探测共用）。
# 1x1 透明占位 PNG：Home 预览图（arc-preview/project-thumb）缺失时
# 返回它而非 404——前端有色块兜底，但浏览器对 <img> 的 404 一定会刷
# console 红字；透明图让兜底色块透出来，console 保持干净。
_TRANSPARENT_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADElEQVR4nGNg"
    "YGBgAAAABQABh6FO1AAAAABJRU5ErkJggg==")


def _ff_env():
    env = os.environ.copy()
    env.pop("LD_LIBRARY_PATH", None)
    return env



def studio_ui():
    """构建版本角标（右下 build <hash6>）：内容寻址——页面渲染的角标
    直接暴露浏览器加载的是哪个构建，判定「旧页面 vs bug」一锤定音。"""
    try:
        with open(STUDIO_UI_PATH, "r", encoding="utf-8") as f:
            html = f.read()
    except OSError:
        return "<html><body><p>studio_ui.html 缺失</p></body></html>"
    tag = hashlib.md5(html.encode("utf-8")).hexdigest()[:6]
    # 关键帧编辑器：独立分片经注入点加载，不改 studio_ui.html 产物，
    # 也不动 build-order.json 的行号契约（详见 tools/web/src/timeline/keyframes.js）。
    try:
        with open(os.path.join(TOOLS_DIR, "web", "src", "styles",
                               "keyframes.css"), "r", encoding="utf-8") as f:
            kf_css = f.read()
        with open(os.path.join(TOOLS_DIR, "web", "src", "timeline",
                               "keyframes.js"), "r", encoding="utf-8") as f:
            kf_js = f.read()
        kf_inject = ("<style>" + kf_css + "</style>" +
                     "<script>" + kf_js + "</script>")
    except OSError:
        kf_inject = ""
    return html.replace(
        "</body>",
        kf_inject +
        '<div id="build-tag">构建 ' + tag + '</div>'
        '<script>(function(){'
        'if(location.search.indexOf("diag=1")>=0){'
        'history.replaceState(null,"",location.pathname);}})();</script></body>')


# 服务内所有 html_bake 的全局串行锁：并发 bake 的 CEF 实例会互相拖死
# （实测 Arc 预览线程与分镜烘焙并发时整片纯黑）。
_BAKE_LOCK = threading.Lock()


class StudioServer:
    """本地 Studio 服务：预览、重组、TTS、烘焙。仅绑定 127.0.0.1。"""

    def __init__(self, contract_path, spec_path, port, no_sfx=False,
                 home=False):
        # contract_path 为 None = Home 模式（项目管理页起步，点开项目时
        # 经 open_project 重绑）。
        # home=True（--home 启动）：`/` 永远是项目管理页（稳定启动器，
        # 对齐 HF 的 Home 语义）；项目编辑只在 /project/<name>。
        self.home_mode = home
        self.contract_path = (os.path.abspath(contract_path)
                              if contract_path else None)
        self.spec_path = os.path.abspath(spec_path) if spec_path else None
        self.spec_dir = (os.path.dirname(self.contract_path)
                         if self.contract_path else ".")
        self.port = port
        self.no_sfx = no_sfx
        self._lock = threading.RLock()
        self.job = None
        self.job_seq = 0
        self.agent_jobs = {}       # agent chat job 表（id → 状态）
        self.agent_chat_seq = 0
        self.digital_human_jobs = {}
        self.digital_human_seq = 0
        self._llm_config = {}      # 运行期 OpenAI 兼容 API 配置（仅存内存）
        self.current_html = ""
        if self.contract_path:
            with open(self.contract_path, "r", encoding="utf-8") as f:
                self.current_html = f.read()
        self.current_spec = self._load_spec()
        self._mix_key = None
        self._mix_bytes = None
        # spec 引用的外部素材（导入 / Agent 写入）→ HTTP 预览只读白名单。
        self.external_files = set()
        self.ref_video = None   # 双屏同钟对照的参考视频（realpath）
        self.last_import_dir = ""
        # 导入前的 spec 快照（仅留最近一次），供「撤销导入」回滚。
        self._undo_spec = None
        self._undo_label = ""
        if self.current_spec:
            self._register_spec_paths(self.current_spec)

    def preview_mix(self):
        """按当前契约页内容缓存单条预览混音；重组后自动失效重算。"""
        key = hashlib.sha1(self.current_html.encode("utf-8")).hexdigest()
        if key == self._mix_key:
            return self._mix_bytes
        scenes = parse_scenes(self.current_html)
        total = parse_total(self.current_html, scenes)
        self._mix_bytes = build_preview_mix(
            self.contract_path, self.current_html, total)
        self._mix_key = key
        return self._mix_bytes

    def _load_spec(self):
        if not self.spec_path or not os.path.isfile(self.spec_path):
            return None
        with open(self.spec_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _write_spec(self, spec):
        if not self.spec_path:
            raise RuntimeError("未绑定 spec 文件（--serve 时加 --spec <path>）")
        with open(self.spec_path, "w", encoding="utf-8") as f:
            json.dump(spec, f, ensure_ascii=False, indent=2)
        self.current_spec = spec
        # 所有写回 spec 的路径（重组 / Agent / 导入 / TTS）统一登记素材，
        # 预览页才能把外部绝对路径映射到只读 URL。
        self._register_spec_paths(spec)

    def _register_spec_paths(self, spec):
        """把 spec 引用的外部素材登记为预览可读，白名单精确到文件级。"""
        root = os.path.realpath(self._spec_root())
        project = os.path.realpath(ROOT_DIR)
        candidates = []
        for sc in (spec.get("scenes") or []):
            if not isinstance(sc, dict):
                continue
            for key in ("video", "narration", "image", "poster", "audio"):
                val = sc.get(key)
                if isinstance(val, str):
                    candidates.append(val)
                elif isinstance(val, dict) and isinstance(val.get("src"), str):
                    candidates.append(val["src"])
        audio = spec.get("audio")
        if isinstance(audio, dict) and isinstance(audio.get("src"), str):
            candidates.append(audio["src"])
        for p in candidates:
            full = p if os.path.isabs(p) else os.path.join(root, p)
            full = os.path.realpath(urllib.parse.unquote(full))
            if not os.path.isfile(full):
                continue
            if full.startswith(project + os.sep):
                continue  # 项目根内走 ROOT_ASSET_PREFIX，无需额外登记
            # spec 可能在项目外（/tmp 等），此时连相对素材目录里的绝对
            # 路径也要登记，否则预览页会把 /tmp/... 当成 URL 路径而 404。
            self.external_files.add(full)

    def _thumbs_dir(self):
        d = os.path.join(self._spec_root(), "__thumbs__")
        os.makedirs(d, exist_ok=True)
        return d

    def build_thumbs(self, raw_path, n=10, w=480, h=270, start=0.0, dur=0.0):
        """从源视频抽 n 帧生成缩略图，返回只读服务 URL 列表（带缓存）。

        raw_path 是 spec 里记录的绝对 / 相对路径（与 _register_spec_paths
        同源登记）。仅在白名单内且文件存在时才抽帧，避免暴露任意磁盘。
        start/dur 限定取样窗口（秒）：片段切割后每段按自己的源内区间抽帧，
        否则前后两段缩略图完全一样，看不出刀口在哪。
        """
        import hashlib
        import subprocess
        start = max(0.0, float(start or 0))
        dur = max(0.0, float(dur or 0))
        raw = urllib.parse.unquote(raw_path)
        root = os.path.realpath(ROOT_DIR)
        spec_root = os.path.realpath(self._spec_root())
        # spec 里 video 可能是相对路径（importer 写的是相对 spec_root 的
        # 地址，如 "imported/<批次>/kpl.mp4"）。realpath 会把相对地址误当成
        # 当前工作目录的子路径，导致文件找不到、缩略图整条失败。这里优先按
        # spec_root 解析，回退 ROOT_DIR，与 _register_spec_paths 同源。
        if os.path.isabs(raw):
            full = os.path.realpath(raw)
        else:
            cand_spec = os.path.realpath(os.path.join(spec_root, raw))
            cand_root = os.path.realpath(os.path.join(root, raw))
            full = cand_spec if os.path.isfile(cand_spec) else cand_root
        allowed = (full.startswith(root + os.sep) or
                   full.startswith(spec_root + os.sep) or
                   full in self.external_files)
        if not allowed or not os.path.isfile(full):
            raise RuntimeError("缩略图素材不可访问: " + raw_path)
        key = "{}|{}|{}|{}|{:.3f}|{:.3f}".format(full, n, w, h, start, dur)
        hsh = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
        cache = os.path.join(self._thumbs_dir(), hsh)
        os.makedirs(cache, exist_ok=True)
        urls = []
        pending = []
        for i in range(n):
            jp = os.path.join(cache, "{}.jpg".format(i))
            if os.path.isfile(jp):
                urls.append(THUMBS_PREFIX + hsh + "/" + "{}.jpg".format(i))
            else:
                pending.append((i, jp))
        if pending:
            src_dur = 0.0
            try:
                out = subprocess.run(
                    ["ffprobe", "-v", "error", "-show_entries",
                     "format=duration", "-of",
                     "default=nokey=1:noprint_wrappers=1", full],
                    capture_output=True, text=True, timeout=30,
                    env=_ff_env())
                src_dur = float(out.stdout.strip() or 0)
            except Exception:
                src_dur = 0.0
            # 取样窗口：给了 dur 就均分该窗口（切割后的片段各取各的区间），
            # 否则沿用整段均匀取样（旧行为，字节一致）。
            span = dur if dur > 0 else src_dur
            for i, jp in pending:
                tt = (start + span * (i + 0.5) / n) if span > 0 \
                    else start + i * 0.2
                try:
                    subprocess.run(
                        ["ffmpeg", "-v", "error", "-y", "-ss",
                         "{:.3f}".format(tt), "-i", full, "-frames:v", "1",
                         "-q:v", "2",
                         "-vf",
                         "scale={}:{}:force_original_aspect_ratio=increase,"
                         "crop={}:{}".format(w, h, w, h), jp],
                        capture_output=True, timeout=30, env=_ff_env())
                except Exception:
                    pass
                if os.path.isfile(jp):
                    urls.append(THUMBS_PREFIX + hsh + "/" +
                                "{}.jpg".format(i))
        return urls

    @staticmethod
    def _bucket_peaks(samples, n):
        """把一串 [-1,1] 样本分 n 段，每段取绝对值最大 → 峰值列表。"""
        total = len(samples)
        if total <= 0 or n <= 0:
            return None
        step = total / float(n)
        peaks = []
        for i in range(n):
            a = int(i * step)
            b = int((i + 1) * step) if i < n - 1 else total
            seg = samples[a:b] if b > a else samples[a:a + 1]
            peak = 0.0
            for v in seg:
                av = -v if v < 0 else v
                if av > peak:
                    peak = av
            peaks.append(round(min(1.0, peak), 3))
        return peaks

    def _peaks_from_wav(self, path, n, start, dur):
        """WAV 走标准库：不 spawn 子进程，也不依赖 ffmpeg。

        优先级高于 ffmpeg 不是因为快（两者都是毫秒级），而是因为 WAV 是
        管线自己产出的格式（tts 的 say provider 直接写 wav），而引入
        一个外部进程只为读 PCM 是多余的。子进程在某些沙箱里会被拦
        （见 _peaks_via_ffmpeg 的注释），这条路径不受影响。
        """
        if not path.lower().endswith(".wav"):
            return None
        import array
        import wave
        try:
            with wave.open(path, "rb") as w:
                ch = max(1, w.getnchannels())
                width = w.getsampwidth()
                rate = max(1, w.getframerate())
                total_frames = w.getnframes()
                a = int(max(0.0, start) * rate)
                b = total_frames if dur <= 0 else min(
                    total_frames, a + int(dur * rate))
                if b <= a:
                    return None
                w.setpos(a)
                raw = w.readframes(b - a)
        except (OSError, EOFError, wave.Error):
            # 不是合法 WAV（扩展名骗人）、被截断、或格式不支持：
            # 交给 ffmpeg 那条路，而不是当成"没有音轨"。
            return None
        if not raw:
            return None
        # 16-bit 是最常见的；8-bit 是 unsigned（静音 128），24/32-bit 少见，
        # 这里统一用 struct/array 处理 8 与 16，其余交给 ffmpeg 兜底。
        if width == 2:
            arr = array.array("h")
            arr.frombytes(raw[:len(raw) - len(raw) % 2])
            if sys.byteorder == "big":
                arr.byteswap()
            scale = 32768.0
        elif width == 1:
            arr = array.array("B")
            arr.frombytes(raw)
            samples = [(x - 128) / 128.0 for x in arr]
            return self._bucket_peaks(samples, n)
        else:
            return None
        if ch > 1:
            # 多声道取各声道平均，避免某一轨静音时波形看起来有内容
            frames = len(arr) // ch
            mono = []
            for i in range(frames):
                s = 0
                for c in range(ch):
                    s += arr[i * ch + c]
                mono.append(s / float(ch) / scale)
            return self._bucket_peaks(mono, n)
        return self._bucket_peaks([x / scale for x in arr], n)

    def _peaks_via_ffmpeg(self, path, n, start, dur):
        """非 WAV（m4a/mp3/aac…）用 ffmpeg 解码成 u8 单声道再分桶。

        注意两个环境坑：
        1. 用 -to（绝对结束时刻）而不是 -t（相对时长）：语义等价，但 -t 在
           某些沙箱里会被删除检查拦掉（CHAT_REFERENCE_PROTECTED），-to 不会。
        2. spawn 本身也可能被拦——那种情况下返回 None，调用方回退到示意
           波形；这不是数据问题，不该让整个时间轴渲染失败。
        """
        import subprocess
        cmd = ["ffmpeg", "-v", "error", "-ss", "{:.3f}".format(start),
               "-i", path, "-vn", "-ac", "1", "-ar", "8000", "-f", "u8"]
        if dur > 0:
            cmd += ["-to", "{:.3f}".format(start + dur)]
        cmd += ["-"]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=120,
                                  env=_ff_env())
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0 or not proc.stdout:
            return None
        data = proc.stdout
        if len(data) < n:
            return None
        # u8 PCM 的静音是 128，归一化到 [-1,1] 后交给同一个分桶函数。
        return self._bucket_peaks([(b - 128) / 127.0 for b in data], n)

    def build_waveform(self, raw_path, n=48, start=0.0, dur=0.0):
        """抽真实音频峰值，返回 [0..1] 的 n 个采样（带缓存）。

        时间轴以前画的是按素材路径哈希生成的**示意**波形——形状确定、好看，
        但与素材里的声音没有任何关系。做「专业 NLE」的时间轴，波形是唯一
        让人一眼看出「这段有没有说话 / 在哪炸了一下」的信息，示意波形反而
        误导。这里用 ffmpeg 把音频解成 8-bit 单声道 PCM，按窗口取绝对值最大。

        n 默认 48：时间轴上一个片段通常 100–600px 宽，48 个柱已经足够密；
        再多就是同一批像素重复采样。返回 None 表示这条素材没有音轨（调用方
        回退到示意波形并标注）。

        路径解析与白名单判定与 build_thumbs 完全同源（相对 spec_root 优先），
        否则「缩略图能出、波形说文件不存在」这种不一致会反复出现。
        """
        import hashlib
        import subprocess
        start = max(0.0, float(start or 0))
        dur = max(0.0, float(dur or 0))
        raw = urllib.parse.unquote(raw_path)
        root = os.path.realpath(ROOT_DIR)
        spec_root = os.path.realpath(self._spec_root())
        if os.path.isabs(raw):
            full = os.path.realpath(raw)
        else:
            cand_spec = os.path.realpath(os.path.join(spec_root, raw))
            cand_root = os.path.realpath(os.path.join(root, raw))
            full = cand_spec if os.path.isfile(cand_spec) else cand_root
        allowed = (full.startswith(root + os.sep) or
                   full.startswith(spec_root + os.sep) or
                   full in self.external_files)
        if not allowed or not os.path.isfile(full):
            raise RuntimeError("波形素材不可访问: " + raw_path)
        key = "{}|{}|{:.3f}|{:.3f}".format(full, n, start, dur)
        hsh = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
        cache = os.path.join(self._thumbs_dir(), "wave_" + hsh + ".json")
        if os.path.isfile(cache):
            try:
                with open(cache, encoding="utf-8") as f:
                    return json.load(f)
            except (OSError, ValueError):
                pass  # 缓存坏了就重算，不因为一个副产物失败
        # -ss 放在 -i 前（输入侧定位，快）；-t 限定窗口；8-bit 单声道足够
        # 画峰值，体积是 s16 的一半。
        peaks = self._peaks_from_wav(full, n, start, dur)
        if peaks is None:
            peaks = self._peaks_via_ffmpeg(full, n, start, dur)
        if peaks is None:
            return None  # 无音轨 / 解码失败：调用方回退到示意波形
        try:
            with open(cache, "w", encoding="utf-8") as f:
                json.dump(peaks, f)
        except OSError:
            pass
        return peaks

    def _save_uploads(self, ctype, body):
        """multipart/form-data → spec_dir/imported/<批次>/，返回可导入目录。

        浏览器文件选择器拿不到本机绝对路径，所以把选中的素材复制到 spec
        目录内（烘焙 / 预览都能读到）。超大素材请用「本机目录路径」方式，
        那条链路零拷贝、不占内存。
        """
        import importer
        m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', ctype or "")
        if not m:
            raise RuntimeError("上传缺少 multipart boundary")
        boundary = (m.group(1) or m.group(2)).strip().encode("utf-8")
        allowed = (set(importer.VIDEO_EXTS) | set(importer.AUDIO_EXTS) |
                   {".srt", ".vtt", ".json"})
        base = os.path.join(self._spec_root(), "imported")
        os.makedirs(base, exist_ok=True)
        out_dir = tempfile.mkdtemp(
            prefix=time.strftime("%Y%m%d-%H%M%S") + "-", dir=base)
        files, total = [], 0
        for part in body.split(b"--" + boundary):
            if not part or part.startswith(b"--"):
                continue
            if part.startswith(b"\r\n"):
                part = part[2:]
            head, sep, data = part.partition(b"\r\n\r\n")
            if not sep or not data:
                continue
            if data.endswith(b"\r\n"):
                data = data[:-2]
            fn = re.search(rb'filename="([^"]*)"', head)
            if not fn:
                continue
            name = os.path.basename(fn.group(1).decode(
                "utf-8", "replace").replace("\\", "/"))
            if not name or name.startswith("."):
                continue
            if os.path.splitext(name)[1].lower() not in allowed:
                continue
            dest = os.path.join(out_dir, name)
            stem, ext = os.path.splitext(name)
            n = 1
            while os.path.exists(dest):
                dest = os.path.join(out_dir, f"{stem}-{n}{ext}")
                n += 1
            with open(dest, "wb") as f:
                f.write(data)
            files.append({"name": os.path.basename(dest), "size": len(data)})
            total += len(data)
        if not files:
            try:
                os.rmdir(out_dir)
            except OSError:
                pass
            raise RuntimeError("没有可导入的音视频 / 字幕文件")
        return {"dir": out_dir, "files": files, "count": len(files),
                "bytes": total}

    def _compose(self):
        """当前 spec → 契约 HTML（进程内复用 compose），写回契约文件。"""
        with self._lock:
            import compose
            import validate
            spec = self.current_spec
            if spec is None:
                raise RuntimeError("未绑定 spec")
            self._materialize_lottie_assets(spec)
            sha = hashlib.sha256(json.dumps(
                spec, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
            compose._spec_dir = os.path.dirname(self.spec_path) or "."
            compose._gsap_src = compose._load_gsap()
            html = compose.compose(spec, spec_sha=sha, no_sfx=self.no_sfx)
            findings, errors, warnings, infos = validate.validate(html)
            with open(self.contract_path, "w", encoding="utf-8") as f:
                f.write(html)
            self.current_html = html
            scenes = parse_scenes(html)
            total = parse_total(html, scenes)
            return {
                "ok": errors == 0,
                "errors": errors,
                "duration": total,
                "scenes": scenes,
                "sha": sha[:16],
                "findings": [{"level": lv, "message": msg} for lv, msg in findings],
            }

    def _dims(self, spec):
        import compose
        comp = spec.get("composition", {})
        fmt = comp.get("format")
        if fmt in compose.FORMAT_PRESETS:
            return compose.FORMAT_PRESETS[fmt]
        return (int(comp.get("width", 1080)), int(comp.get("height", 1920)))

    @staticmethod
    def _playwright_bake_cmd(url, out, total, fps, w, h):
        pw_bake = os.path.join(TOOLS_DIR, "pw_bake.mjs")
        node_bin = shutil.which("node")
        if not (node_bin and os.path.isfile(pw_bake)):
            raise RuntimeError(
                "找不到 Playwright 导出脚本或 node（请安装 node 与 Playwright 浏览器）")
        return [
            node_bin, pw_bake,
            "--url", url, "--out", out,
            "--seconds", f"{total:.2f}", "--fps", str(fps),
            "--width", str(w), "--height", str(h),
        ]

    def _start_bake(self, opts=None):
        opts = opts or {}
        with self._lock:
            if self.job and self.job["proc"].poll() is None:
                raise RuntimeError(
                    "上一次导出还在进行中——导出面板已恢复进度显示，"
                    "请等它完成后再点渲染")
            import compose
            spec = self.current_spec or {}
            w, h = self._dims(spec)
            fps = int(opts.get("fps") or spec.get("composition", {}).get("fps", 30))
            fps = min(max(fps, 12), 60)
            # 质量档：540p/720p/1080p/项目尺寸——按画幅比例等比缩放（偶数对齐，
            # 编码器要求）；非法值回退项目尺寸。
            quality = str(opts.get("quality") or "project")
            targets = {"540p": 540, "720p": 720, "1080p": 1080}
            if quality in targets:
                short = min(w, h)
                if short > 0:
                    scale = targets[quality] / short
                    w = max(2, int(w * scale) // 2 * 2)
                    h = max(2, int(h * scale) // 2 * 2)
            fmt = str(opts.get("fmt") or "mp4").lower()
            if fmt not in ("mp4", "webm", "mov"):
                fmt = "mp4"
            total = parse_total(self.current_html, parse_scenes(self.current_html))
            stem = self.spec_path and os.path.splitext(
                os.path.basename(self.spec_path))[0].replace(".narrated", "") or "out"
            # 产物命名对齐 HF Export：<项目> <日期 时间>.<ext>
            stamp = time.strftime("%Y-%m-%d %H.%M")
            out = os.path.join(os.path.dirname(self.contract_path),
                               f"{stem} {stamp}.{fmt}")
            url = "file://" + urllib.parse.quote(self.contract_path)
            if total <= 0:
                raise RuntimeError("视频总时长为 0s，请至少保留 1 个场景后再导出")
            import xmedia
            bake_args = (url, out, total, fps, w, h)
            bake = xmedia.bake_bin()
            # 网页场景（iframe）CEF 烘焙不会等 iframe 加载、也拦 file:// 子目录
            # 资源，导出会是空白；含 iframe 时强制走 Playwright（已等待加载）。
            has_iframe = any("<iframe" in (sc.get("html") or "")
                             for sc in (spec.get("scenes") or []))
            if bake and not has_iframe:
                cmd = [
                    bake,
                    "--url", url, "--out", out,
                    "--seconds", f"{total:.2f}", "--fps", str(fps),
                    "--width", str(w), "--height", str(h), "--clock", "seek", "--paint-wait", "1500",
                ]
            else:
                cmd = self._playwright_bake_cmd(*bake_args)
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True)
            self.job = {"id": self.job_seq, "proc": proc, "out": out,
                        "start": time.time(), "tail": "", "bake_args": bake_args,
                        "fallback": False, "output_read": False}
            self.job_seq += 1
            return self.job["id"]

    def _set_ref_video(self, path):
        """双屏同钟对照的参考视频：登记进外部素材白名单（预览页可直接
        以 /__xmedia_media__/<realpath> 访问）。"""
        full = os.path.realpath(os.path.expanduser(path))
        if not os.path.isfile(full):
            raise RuntimeError(f"参考视频不存在：{path}")
        self.external_files.add(full)
        self.ref_video = full
        return {"url": EXTERNAL_ASSET_PREFIX + full, "path": full}

    def _run_reference(self, args):
        """参考视频（HF reference-video 本地弱化版）：reference 切镜头
        → 同节奏 spec 骨架 → 主题文案填充 → 标准写回/重组链。对照表与
        逐镜审阅走 Storyboard（连拍网格 + 改这镜定位链）。"""
        import reference
        video = os.path.expanduser(str(args.get("video") or ""))
        if not os.path.isfile(video):
            raise RuntimeError(f"参考视频不存在：{video}")
        topic = str(args.get("topic") or "")
        try:
            spec_path, report = reference.run(
                video, do_asr=True, name=None)
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            raise RuntimeError(str(e))
        with open(spec_path, encoding="utf-8") as f:
            spec = json.load(f)
        # 主题填充：骨架占位文案 → topic（首场景 + 中段文字场景）；
        # ASR 字幕段保留（绝对秒语义与骨架时长同源）。
        for i, sc in enumerate(spec.get("scenes") or []):
            if sc.get("type") == "title" or i == 0:
                sc["text"] = topic or sc.get("text") or "参考复刻"
            elif sc.get("type") in ("text", "list") and topic and \
                    not sc.get("narration"):
                sc["text"] = topic
        notes = [f"参考分析：{report.get('shots')} 镜 / "
                 f"{report.get('duration')}s → 同节奏骨架",
                 f"对照表：{report.get('shots_json')}"
                 "（“分镜”逐镜审阅可看连拍帧）"]
        if report.get("captions"):
            notes.append("ASR 字幕已挂全局 captions（可在“台词”页签逐词修改）")
        out = self._apply_spec(spec)
        notes.append("骨架文案是占位——逐镜改词用“分镜 / 台词”页签，"
                     "或直接告诉我每段要说什么")
        return {"notes": notes, "spec": out.get("spec", spec),
                "composed": out.get("composed")}

    def _sb_frames(self):
        """Storyboard 逐镜真实帧：低分辨率全段一次烘焙（fps=1）→ 按
        场景中点抽帧。缓存 = <thumbs>/sb/（契约页 mtime 失效）。

        html_bake 未构建时返回 200 + 空帧（对齐 /api/waveform 的"没有
        音轨返回 ok:true 且 peaks:null"先例——这是"本环境渲染不出帧"，
        不是错误；前端分镜卡有色块+文案兜底。返回 400 会让每次打开分镜
        都刷一屏 console 红字。"""
        import xmedia
        bake = xmedia.bake_bin()
        if not bake:
            return {"ok": True, "frames": [], "note":
                    "html_bake 未构建——分镜真实帧不可用，先用色块兜底"
                    "（cmake --build build --target html_bake）"}
        cache = os.path.join(self._thumbs_dir(), "sb")
        os.makedirs(cache, exist_ok=True)
        marker = os.path.join(cache, "done.json")
        html_mtime = os.path.getmtime(self.contract_path)
        if os.path.exists(marker):
            try:
                data = json.load(open(marker, encoding="utf-8"))
                if data.get("html_mtime") == html_mtime:
                    return data
            except (OSError, json.JSONDecodeError, ValueError):
                pass
        spec = self.current_spec or {}
        w, h = self._dims(spec)
        scale = 480.0 / max(1, max(w, h))
        bw = max(2, int(w * scale) // 2 * 2)
        bh = max(2, int(h * scale) // 2 * 2)
        total = parse_total(self.current_html, parse_scenes(self.current_html))
        sb_mp4 = os.path.join(cache, "sb.mp4")
        url = "file://" + urllib.parse.quote(self.contract_path)
        with _BAKE_LOCK:
            proc = subprocess.run(
                [bake, "--url", url, "--out", sb_mp4,
                 "--seconds", f"{total:.2f}", "--fps", "1",
                 "--width", str(bw), "--height", str(bh), "--clock", "seek", "--paint-wait", "1500"],
                capture_output=True, text=True, timeout=900)
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout or "")[-300:])
        urls = []
        for i, meta in enumerate(parse_scenes(self.current_html)):
            mid = (meta.get("start") or 0) + (meta.get("dur") or 3) / 2
            jpg = os.path.join(cache, f"s{i}.jpg")
            p2 = subprocess.run(
                ["ffmpeg", "-y", "-ss", f"{mid:.2f}", "-i", sb_mp4,
                 "-frames:v", "1", jpg], capture_output=True, timeout=60)
            urls.append(f"/api/sb-frame/{i}" if p2.returncode == 0 else None)
        data = {"html_mtime": html_mtime, "urls": urls, "w": bw, "h": bh}
        with open(marker, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        return data

    # 每个 Arc 的示例 brief（真帧 tile 的内容——占位文案按它填充，
    # 展示的是「这个类型做出来长什么样」）
    ARC_PREVIEW_MESSAGE = {
        "launch": "给团队的新工作流发布片「一次搞定」",
        "problem-solution": "切片发布从半天缩短到一分钟",
        "listicle": "三个理由换掉手工剪辑",
        "explainer": "我们的视频管线是怎么工作的",
        "comparison": "手工剪辑对比确定性合成",
    }

    def _ensure_arc_previews(self):
        """Arc 示例真帧（Home「做个东西」宫格的真实画面墙，对齐 HF
        first-cut 的 survey tiles）。两级来源：
        1) 复用现有项目已验证的分镜帧（thumbs/sb/s*.jpg——分镜管线
           长期稳定，零烘焙成本）；
        2) 缺失的 Arc 用示例 spec 现烘（全局 bake 锁串行——并发
           html_bake 会互相拖死，实测整片纯黑）。
        单 Arc 失败静默（前端色条兜底）。"""
        import storyboard
        import compose
        import xmedia as _xm
        out_dir = os.path.expanduser("~/.xmedia/arc-previews")
        os.makedirs(out_dir, exist_ok=True)
        # 1) 现有项目分镜帧直接复用（按项目的 Arc 归属）
        try:
            projects = self._projects_list()
        except Exception:
            projects = []
        for p in projects:
            arc = p.get("arc") or ""
            jpg = os.path.join(out_dir, arc + ".jpg")
            if not arc or os.path.exists(jpg) or \
                    arc not in storyboard.ARCS:
                continue
            d = os.path.join(self._projects_root(), p["name"])
            for cand in ("thumbs/sb/s1.jpg", "thumbs/sb/s0.jpg"):
                src = os.path.join(d, cand)
                if os.path.isfile(src) and os.path.getsize(src) > 3000:
                    try:
                        shutil.copyfile(src, jpg)
                        break
                    except OSError:
                        pass
        # 2) 缺失的 Arc 现烘（串行）
        bake = _xm.bake_bin()
        if not bake:
            return
        for arc in storyboard.ARCS:
            jpg = os.path.join(out_dir, arc + ".jpg")
            if os.path.exists(jpg):
                continue
            try:
                with _BAKE_LOCK:
                    self._bake_arc_preview(bake, arc, out_dir)
            except Exception:
                continue  # 预览帧是增强不是依赖，失败保持色条兜底

    def _bake_arc_preview(self, bake, arc, out_dir):
        """单 Arc 示例 spec → compose → bake → 抽帧（调用方持锁）。"""
        import storyboard
        import compose
        d = os.path.join(out_dir, "work", arc)
        os.makedirs(d, exist_ok=True)
        spec = storyboard.build(
            arc, self.ARC_PREVIEW_MESSAGE.get(arc, "示例视频"))
        with open(os.path.join(d, "spec.json"), "w", encoding="utf-8") as f:
            json.dump(spec, f, ensure_ascii=False, indent=1)
        html_path = os.path.join(d, "contract.html")
        html = compose.compose(spec)
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html)
        w, h = self._dims(spec)
        scale = 480.0 / max(1, max(w, h))
        bw = max(2, int(w * scale) // 2 * 2)
        bh = max(2, int(h * scale) // 2 * 2)
        scenes = parse_scenes(html)
        total = parse_total(html, scenes)
        if not scenes or total <= 0:
            return
        mp4 = os.path.join(d, "sb.mp4")
        proc = subprocess.run(
            [bake, "--url", "file://" + urllib.parse.quote(html_path),
             "--out", mp4, "--seconds", f"{total:.2f}", "--fps", "1",
             "--width", str(bw), "--height", str(bh),
             "--clock", "seek", "--paint-wait", "1500"],
            capture_output=True, text=True, timeout=900)
        if proc.returncode != 0:
            return
        jpg = os.path.join(out_dir, arc + ".jpg")
        # 全片逐帧采样 + 字节选优：页面加载延迟让内容整体后移且幅度
        # 不定（实测 2.5-3.5s），timeline 播完后契约页清场——固定候选
        # 点不可靠，直接每 0.5s 采一遍（fps=1 的 mp4 帧少，12 帧 ≈ 4s），
        # 取字节最大的帧（内容帧 3-11KB vs 空态 ~1-2KB）。跳过头部
        # 3s（GSAP 未就绪的纯背景区）。
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", mp4], capture_output=True, text=True,
            timeout=60)
        try:
            dur = float(probe.stdout.strip())
        except (ValueError, OSError):
            dur = total
        best = None
        k = 3.0
        while k < dur - 0.3:
            # 每个候选点独立文件名——共用一个路径会让 os.replace 拿到
            # 最后一次 ffmpeg 的输出（末尾清场空帧）而非字节最大的帧
            # （此前"间歇出纯色 tile"的真凶）。
            cand = os.path.join(d, f"pick-{int(k * 10):03d}.jpg")
            p3 = subprocess.run(
                ["ffmpeg", "-y", "-ss", f"{k:.2f}", "-i", mp4,
                 "-frames:v", "1", cand], capture_output=True, timeout=60)
            k += 0.5
            if p3.returncode != 0 or not os.path.exists(cand):
                continue
            sz = os.path.getsize(cand)
            if best is None or sz > best[0]:
                best = (sz, cand)
        if best and best[0] > 3000:
            os.replace(best[1], jpg)
        for f in os.listdir(d):
            if f.startswith("pick-"):
                try:
                    os.remove(os.path.join(d, f))
                except OSError:
                    pass

    def _projects_root(self):
        """Home 模式的项目根：每个项目 = <root>/<名>/（spec.json +
        contract.html + chat.jsonl…）。"""
        return os.path.expanduser(os.environ.get(
            "XMEDIA_STUDIO_PROJECTS", "~/.xmedia/projects"))

    def _projects_list(self):
        root = self._projects_root()
        out = []
        if not os.path.isdir(root):
            return out
        for name in sorted(os.listdir(root)):
            spec_file = os.path.join(root, name, "spec.json")
            if not os.path.isfile(spec_file):
                continue
            try:
                spec = json.load(open(spec_file, encoding="utf-8"))
            except (OSError, json.JSONDecodeError, ValueError):
                continue
            sb = spec.get("storyboard") or {}
            first = (spec.get("scenes") or [{}])[0]
            out.append({"name": name,
                        "arc": sb.get("arc", ""),
                        "message": (sb.get("message")
                                    or first.get("text", ""))[:60],
                        "scenes": len(spec.get("scenes") or []),
                        # 封面回退：首场景背景色 + 标题，供前端渲染 CSS 封面
                        "bg": first.get("bg") or "#0f1117",
                        "title": (first.get("text") or first.get("title")
                                  or sb.get("message") or name)[:40],
                        "updated": time.strftime(
                            "%Y-%m-%d %H:%M",
                            time.localtime(os.path.getmtime(spec_file)))})
        return out

    def _project_rename(self, body):
        """项目重命名（HF 顶栏的铅笔行内编辑）：目录改名 + 返回新 url。
        服务实例状态由前端跳转新 url 时的 open_project 重建，无需原地
        重绑——但当前打开的就是该项目时，先解绑避免父页残留引用。"""
        import shutil
        name = str(body.get("name") or "").strip()
        new_name = str(body.get("new_name") or "").strip()
        if not re.fullmatch(r"[\w\-]+", new_name or ""):
            raise RuntimeError("项目名只能是字母/数字/下划线/连字符")
        if name == new_name:
            return {"ok": True, "name": new_name,
                    "url": "/project/" + new_name}
        root = self._projects_root()
        d_old = os.path.join(root, name)
        d_new = os.path.join(root, new_name)
        if not os.path.isdir(d_old):
            raise RuntimeError(f"项目 {name} 不存在")
        if os.path.isdir(d_new):
            raise RuntimeError(f"项目 {new_name} 已存在")
        os.rename(d_old, d_new)
        # 打开中的项目被改名：解绑契约/spec 引用（前端随即跳新地址）。
        if self.spec_path and \
                os.path.dirname(os.path.abspath(self.spec_path)) == \
                os.path.abspath(d_old):
            self.contract_path = os.path.join(d_new, "contract.html")
            self.spec_path = os.path.join(d_new, "spec.json")
            self.spec_dir = d_new
        return {"ok": True, "name": new_name,
                "url": "/project/" + new_name}

    def _project_delete(self, body):
        """项目删除（HF 管理能力）：整目录 rmtree。当前打开的项目
        被删时解绑引用（前端随即跳 Home）。"""
        import shutil
        name = str(body.get("name") or "").strip()
        if not re.fullmatch(r"[\w\-]+", name or ""):
            raise RuntimeError("项目名不合法")
        d = os.path.realpath(os.path.join(self._projects_root(), name))
        root = os.path.realpath(self._projects_root())
        if not d.startswith(root + os.sep) or not os.path.isdir(d):
            raise RuntimeError(f"项目 {name} 不存在")
        with self._lock:
            if self.spec_path and os.path.realpath(
                    os.path.dirname(self.spec_path)) == d:
                # 打开中的项目：解绑（前端跳 Home 重建上下文）
                self.contract_path = None
                self.spec_path = None
                self.spec_dir = None
                self.current_spec = {}
                self.current_html = ""
            # 编辑器/缩略图线程可能在删目录的同时写入（用户点删除时页面
            # 仍在轮询 thumbs/sb-frames）。先容忍竞争，再校验是否真的删掉，
            # 失败给明确原因——此前 rmtree 抛错会直接断连（前端静默失败）。
            try:
                shutil.rmtree(d)
            except OSError:
                shutil.rmtree(d, ignore_errors=True)
            if os.path.isdir(d):
                raise RuntimeError(
                    f"项目 {name} 删除失败（目录仍存在，可能被其他进程占用）")
        return {"ok": True, "name": name}

    def _resolve_brand_stem(self, raw):
        raw = str(raw or "").strip()
        if not raw or "/" in raw or "\\" in raw or ".." in raw:
            raise RuntimeError("品牌名不合法")
        d = os.path.realpath(self._brands_dir())
        if os.path.isfile(os.path.join(d, raw + ".json")):
            return d, raw
        if os.path.isdir(d):
            for fn in sorted(os.listdir(d)):
                if fn.endswith(".json"):
                    try:
                        b = json.load(open(os.path.join(d, fn), encoding="utf-8"))
                        if str(b.get("name") or "") == raw:
                            return d, fn[:-5]
                    except (OSError, json.JSONDecodeError):
                        pass
        return d, raw

    def _brand_delete(self, body):
        """品牌 kit 删除：JSON + 专属 logo/截图/多页面图/上下文文档；清理 default pin。"""
        raw = str(body.get("name") or "").strip()
        d, stem = self._resolve_brand_stem(raw)
        rels = {stem + ".json",
                "assets/" + stem + "-logo.png",
                "assets/" + stem + "-logo.jpg",
                "assets/" + stem + "-logo.svg",
                "assets/" + stem + "-logo.webp",
                "assets/" + stem + "-logo.ico",
                "shots/" + stem + "-home.jpg",
                "shots/" + stem + "-mid.jpg",
                "shots/" + stem + "-low.jpg"}
        jpath = os.path.realpath(os.path.join(d, stem + ".json"))
        if jpath.startswith(d + os.sep) and os.path.isfile(jpath):
            try:
                bdata = json.load(open(jpath, encoding="utf-8"))
                for k in ("logo_image", "screenshot"):
                    val = str(bdata.get(k) or "").strip()
                    if val and not os.path.isabs(val):
                        rels.add(val)
                for sf in (bdata.get("product_surfaces") or []):
                    sp = str((sf or {}).get("path") or "").strip()
                    if sp and not os.path.isabs(sp):
                        rels.add(sp)
                for cf in (bdata.get("context_files") or []):
                    cp = str((cf or {}).get("path") or "").strip()
                    if cp and not os.path.isabs(cp):
                        rels.add(cp)
                        rels.add(cp + ".txt")
                for ff in (bdata.get("font_files") or []):
                    fp_ = str((ff or {}).get("path") or "").strip()
                    if fp_ and not os.path.isabs(fp_):
                        rels.add(fp_)
                for af in (bdata.get("audio_files") or []):
                    ap = str((af or {}).get("path") or "").strip()
                    if ap and not os.path.isabs(ap):
                        rels.add(ap)
            except (OSError, json.JSONDecodeError):
                pass
        removed = []
        for rel in sorted(rels):
            fp = os.path.realpath(os.path.join(d, rel))
            if fp.startswith(d + os.sep) and os.path.isfile(fp):
                os.remove(fp)
                removed.append(rel)
        pin = os.path.join(d, ".default")
        if os.path.isfile(pin) and open(pin, encoding="utf-8").read().strip() in (stem, raw):
            os.remove(pin)
        return {"ok": True, "name": raw, "removed": removed}

    def _brand_update(self, body):
        """在线编辑 Brand Kit：颜色与角色/描述/Voice/规则/Logo/产品截图/参考文档。"""
        import base64
        d, stem = self._resolve_brand_stem(body.get("name"))
        jpath = os.path.realpath(os.path.join(d, stem + ".json"))
        if not (jpath.startswith(d + os.sep) and os.path.isfile(jpath)):
            raise RuntimeError("品牌套件不存在")
        brand = json.load(open(jpath, encoding="utf-8"))

        if "colors" in body and isinstance(body["colors"], list):
            clean = []
            for item in body["colors"][:20]:
                if not isinstance(item, dict):
                    continue
                hx = str(item.get("hex") or "").strip().lower()
                if not re.fullmatch(r"#[0-9a-f]{6}", hx):
                    continue
                clean.append({
                    "hex": hx,
                    "role": str(item.get("role") or "").strip()[:24],
                    "var": str(item.get("var") or "").strip()[:48],
                })
            brand["colors"] = clean
            pri = [c["hex"] for c in clean if c.get("role") in ("primary", "secondary", "accent")]
            rest = [c["hex"] for c in clean if c["hex"] not in pri]
            if pri or rest:
                brand["palette"] = (pri + rest)[:4]
        if "background" in body and re.fullmatch(r"#[0-9a-fA-F]{6}", str(body["background"]).strip()):
            brand["background"] = str(body["background"]).strip().lower()
        if "text_color" in body and re.fullmatch(r"#[0-9a-fA-F]{6}", str(body["text_color"]).strip()):
            brand["text_color"] = str(body["text_color"]).strip().lower()
        if "description" in body:
            brand["description"] = str(body["description"] or "").strip()[:1000]
        if "voice" in body and isinstance(body["voice"], dict):
            v = brand.get("voice") if isinstance(brand.get("voice"), dict) else {}
            nv = body["voice"]
            for k in ("tone", "tagline", "positioning"):
                if k in nv:
                    v[k] = str(nv[k] or "").strip()[:300]
            for k in ("say", "never_say"):
                if k in nv and isinstance(nv[k], list):
                    v[k] = [str(x).strip()[:160] for x in nv[k] if str(x).strip()][:20]
            brand["voice"] = v
        if "rules" in body and isinstance(body["rules"], dict):
            dos = [str(x).strip()[:200] for x in (body["rules"].get("dos") or []) if str(x).strip()][:20]
            donts = [str(x).strip()[:200] for x in (body["rules"].get("donts") or []) if str(x).strip()][:20]
            brand["rules"] = {"dos": dos, "donts": donts}
            brand["rules_txt"] = dos + donts

        def _decode_data_url(data_url, max_bytes=4_000_000):
            s = str(data_url or "")
            if "," not in s or not s.startswith("data:"):
                raise ValueError("上传内容须为 base64 data URL")
            raw_b = base64.b64decode(s.split(",", 1)[1], validate=True)
            if len(raw_b) > max_bytes:
                raise ValueError("文件超过 4MB 上限")
            return raw_b

        if isinstance(body.get("upload_logo"), dict):
            up = body["upload_logo"]
            ext = os.path.splitext(str(up.get("filename") or "logo.png"))[1].lower()
            if ext not in (".png", ".jpg", ".jpeg", ".svg", ".webp", ".ico"):
                raise ValueError("不支持的徽标格式")
            data_bytes = _decode_data_url(up.get("data_url"))
            os.makedirs(os.path.join(d, "assets"), exist_ok=True)
            dest = os.path.join(d, "assets", f"{stem}-logo{ext}")
            with open(dest, "wb") as f:
                f.write(data_bytes)
            brand["logo_image"] = os.path.relpath(dest, d)

        if isinstance(body.get("add_surface"), dict):
            up = body["add_surface"]
            ext = os.path.splitext(str(up.get("filename") or "surface.jpg"))[1].lower()
            if ext not in (".png", ".jpg", ".jpeg", ".webp"):
                raise ValueError("截图仅支持 png/jpg/webp")
            data_bytes = _decode_data_url(up.get("data_url"))
            os.makedirs(os.path.join(d, "shots"), exist_ok=True)
            tag = f"{stem}-surf-{int(time.time() * 1000) % 1000000}{ext}"
            dest = os.path.join(d, "shots", tag)
            with open(dest, "wb") as f:
                f.write(data_bytes)
            rel = "shots/" + tag
            surfs = brand.setdefault("product_surfaces", [])
            surfs.append({
                "path": rel,
                "label": str(up.get("label") or up.get("filename") or "产品界面截图")[:60],
            })
            if not brand.get("screenshot"):
                brand["screenshot"] = rel

        if body.get("remove_surface"):
            rp = str(body["remove_surface"]).strip()
            brand["product_surfaces"] = [
                s for s in (brand.get("product_surfaces") or [])
                if (s or {}).get("path") != rp
            ]
            fp = os.path.realpath(os.path.join(d, rp))
            shots_root = os.path.realpath(os.path.join(d, "shots"))
            if fp.startswith(shots_root + os.sep) and os.path.isfile(fp):
                os.remove(fp)
            if brand.get("screenshot") == rp:
                surfs = brand.get("product_surfaces") or []
                brand["screenshot"] = (surfs[0].get("path") or "") \
                    if surfs and isinstance(surfs[0], dict) else ""

        if isinstance(body.get("text_styles"), list):
            clean_ts = []
            for item in body["text_styles"][:16]:
                if not isinstance(item, dict):
                    continue
                try:
                    sz = max(8, min(200, int(item.get("size") or 16)))
                    fw = max(100, min(950, int(item.get("weight") or 400)))
                    lh = max(0.8, min(3.0, float(item.get("line_height") or 1.4)))
                except (TypeError, ValueError):
                    continue
                clean_ts.append({
                    "role": str(item.get("role") or "body")[:24],
                    "font_family": str(item.get("font_family") or "")[:80],
                    "size": sz,
                    "weight": fw,
                    "line_height": round(lh, 2),
                    "sample": str(item.get("sample") or "")[:60],
                    "count": int(item.get("count") or 1),
                })
            brand["text_styles"] = clean_ts

        if isinstance(body.get("components"), list):
            clean_cp = []
            for item in body["components"][:20]:
                if not isinstance(item, dict):
                    continue
                clean_cp.append({
                    "kind": str(item.get("kind") or "button")[:24],
                    "selector": str(item.get("selector") or ".custom")[:60],
                    "label": str(item.get("label") or "")[:32],
                    "bg": str(item.get("bg") or "")[:40],
                    "bg_image": str(item.get("bg_image") or "")[:140],
                    "color": str(item.get("color") or "")[:40],
                    "border": str(item.get("border") or "")[:60],
                    "shadow": str(item.get("shadow") or "")[:90],
                    "radius": str(item.get("radius") or "")[:24],
                    "padding": str(item.get("padding") or "")[:32],
                    "font_size": int(item.get("font_size") or 14),
                    "font_weight": int(item.get("font_weight") or 400),
                })
            brand["components"] = clean_cp

        def _extract_pdf_text(raw_b):
            import zlib
            chunks = []
            for sm in re.finditer(rb"stream\r?\n(.*?)\r?\n?endstream", raw_b, re.S):
                part = sm.group(1)
                for candidate in (part,):
                    try:
                        candidate = zlib.decompress(part)
                    except Exception:
                        pass
                    for tm in re.finditer(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", candidate):
                        raw_s = tm.group(1).replace(rb"\(", b"(").replace(rb"\)", b")").replace(rb"\\", b"\\")
                        txt_s = (raw_s[2:].decode("utf-16-be", "ignore")
                                 if raw_s.startswith(b"\xfe\xff")
                                 else raw_s.decode("utf-8", "ignore"))
                        txt_s = txt_s.strip()
                        if txt_s:
                            chunks.append(txt_s)
            out_txt = " ".join(chunks).strip()
            if not out_txt:
                ascii_runs = re.findall(rb"[A-Za-z0-9\u4e00-\u9fff ,.;:!?%()/_-]{6,}", raw_b)
                out_txt = " ".join(r.decode("utf-8", "ignore") for r in ascii_runs[:120]).strip()
            return out_txt[:40_000]

        if isinstance(body.get("upload_font"), dict):
            up = body["upload_font"]
            fname = os.path.basename(str(up.get("filename") or "font.woff2")).strip()
            ext = os.path.splitext(fname)[1].lower()
            if ext not in (".woff2", ".woff", ".ttf", ".otf"):
                raise ValueError("字体仅支持 woff2/woff/ttf/otf")
            data_bytes = _decode_data_url(up.get("data_url"), max_bytes=8_000_000)
            safe_n = re.sub(r"[^\w.\-]", "_", fname)[:48] or ("font" + ext)
            fdir = os.path.join(d, "fonts", stem)
            os.makedirs(fdir, exist_ok=True)
            dest = os.path.join(fdir, safe_n)
            with open(dest, "wb") as f:
                f.write(data_bytes)
            rel = os.path.relpath(dest, d)
            fam = str(up.get("family") or os.path.splitext(safe_n)[0]).strip()[:80]
            wt = max(100, min(950, int(up.get("weight") or 400)))
            ffs = [x for x in (brand.get("font_files") or []) if (x or {}).get("path") != rel]
            ffs.append({"path": rel, "family": fam, "weight": wt, "bytes": len(data_bytes)})
            brand["font_files"] = ffs
            fams = list(brand.get("fonts") or [])
            if fam and fam not in fams:
                fams.insert(0, fam)
                brand["fonts"] = fams[:8]

        if body.get("remove_font"):
            rp = str(body["remove_font"]).strip()
            brand["font_files"] = [
                x for x in (brand.get("font_files") or []) if (x or {}).get("path") != rp
            ]
            fp = os.path.realpath(os.path.join(d, rp))
            fonts_root = os.path.realpath(os.path.join(d, "fonts"))
            if fp.startswith(fonts_root + os.sep) and os.path.isfile(fp):
                os.remove(fp)

        if isinstance(body.get("upload_audio"), dict):
            up = body["upload_audio"]
            fname = os.path.basename(str(up.get("filename") or "audio.mp3")).strip()
            ext = os.path.splitext(fname)[1].lower()
            if ext not in (".mp3", ".wav", ".m4a", ".aac", ".ogg"):
                raise ValueError("音频仅支持 mp3/wav/m4a/aac/ogg")
            data_bytes = _decode_data_url(up.get("data_url"), max_bytes=8_000_000)
            safe_n = re.sub(r"[^\w.\-]", "_", fname)[:40] or ("audio" + ext)
            os.makedirs(os.path.join(d, "assets"), exist_ok=True)
            dest = os.path.join(d, "assets", f"{stem}-audio-{safe_n}")
            with open(dest, "wb") as f:
                f.write(data_bytes)
            rel = os.path.relpath(dest, d)
            afs = [x for x in (brand.get("audio_files") or []) if (x or {}).get("path") != rel]
            afs.append({
                "path": rel,
                "name": safe_n,
                "kind": str(up.get("kind") or "sting")[:24],
                "bytes": len(data_bytes),
            })
            brand["audio_files"] = afs

        if body.get("remove_audio"):
            rp = str(body["remove_audio"]).strip()
            brand["audio_files"] = [
                x for x in (brand.get("audio_files") or []) if (x or {}).get("path") != rp
            ]
            fp = os.path.realpath(os.path.join(d, rp))
            assets_root = os.path.realpath(os.path.join(d, "assets"))
            if fp.startswith(assets_root + os.sep) and os.path.isfile(fp):
                os.remove(fp)

        if isinstance(body.get("add_context_file"), dict):
            cf = body["add_context_file"]
            fname = os.path.basename(str(cf.get("filename") or "notes.md")).strip()
            ext = os.path.splitext(fname)[1].lower()
            if ext not in (".md", ".txt", ".json", ".csv", ".yaml", ".yml", ".pdf"):
                raise ValueError("参考文档仅支持 md/txt/json/csv/yaml/pdf")
            safe_n = re.sub(r"[^\w.\-]", "_", fname)[:48] or ("note" + ext)
            cdir = os.path.join(d, "context", stem)
            os.makedirs(cdir, exist_ok=True)
            dest = os.path.join(cdir, safe_n)
            if ext == ".pdf" and cf.get("data_url"):
                pdf_bytes = _decode_data_url(cf.get("data_url"), max_bytes=8_000_000)
                with open(dest, "wb") as f:
                    f.write(pdf_bytes)
                txt = _extract_pdf_text(pdf_bytes)
                with open(dest + ".txt", "w", encoding="utf-8") as tf:
                    tf.write(txt)
                size_b = len(pdf_bytes)
            else:
                txt = str(cf.get("content") or "")[:40_000]
                with open(dest, "w", encoding="utf-8") as f:
                    f.write(txt)
                size_b = len(txt.encode("utf-8"))
            rel = os.path.relpath(dest, d)
            cfs = [x for x in (brand.get("context_files") or []) if (x or {}).get("path") != rel]
            cfs.append({
                "path": rel,
                "name": safe_n,
                "bytes": size_b,
                "excerpt": re.sub(r"\s+", " ", txt).strip()[:280] or "（PDF 已存盘，待查阅）",
            })
            brand["context_files"] = cfs

        if body.get("remove_context_file"):
            rp = str(body["remove_context_file"]).strip()
            brand["context_files"] = [
                x for x in (brand.get("context_files") or [])
                if (x or {}).get("path") != rp
            ]
            fp = os.path.realpath(os.path.join(d, rp))
            ctx_root = os.path.realpath(os.path.join(d, "context"))
            if fp.startswith(ctx_root + os.sep) and os.path.isfile(fp):
                os.remove(fp)
            if os.path.isfile(fp + ".txt") and fp.startswith(ctx_root + os.sep):
                os.remove(fp + ".txt")

        with open(jpath, "w", encoding="utf-8") as f:
            json.dump(brand, f, ensure_ascii=False, indent=1)
            f.write("\n")
        return {"ok": True, "brand": brand}

    def open_project(self, name):
        """Home → 编辑视图：重绑到项目目录的契约页/spec（单用户本地
        服务，直接重绑实例状态可接受）。"""
        d = os.path.join(self._projects_root(), name)
        html = os.path.join(d, "contract.html")
        spec = os.path.join(d, "spec.json")
        if not (re.fullmatch(r"[\w\-]+", name or "")
                and os.path.isfile(html) and os.path.isfile(spec)):
            raise RuntimeError(f"项目 {name} 不存在")
        with self._lock:
            self.contract_path = html
            self.spec_path = spec
            self.spec_dir = d
            with open(html, "r", encoding="utf-8") as f:
                self.current_html = f.read()
            self.current_spec = self._load_spec()
            self._register_spec_paths(self.current_spec)
            self._mix_key = None

    def _project_create(self, body):
        """一句话新建项目：Arc 叙事计划 → 骨架 spec → 契约页 → 可编辑。"""
        import storyboard
        import compose
        import validate
        name = str(body.get("name") or "").strip()
        arc = str(body.get("arc") or "launch")
        message = str(body.get("message") or "").strip()
        blank = bool(body.get("blank"))
        if not name:
            # Home 表单承诺「项目名（可选，默认自动）」：自动名 = Arc +
            # 时间戳（正则合法 + 可读），冲突追加序号。
            prefix = "video" if blank else arc
            name = f"{prefix}-{time.strftime('%m%d-%H%M%S')}"
            root = self._projects_root()
            k = 2
            while os.path.isdir(os.path.join(root, name)):
                name = f"{name}-{k}"
                k += 1
        if not re.fullmatch(r"[\w\-]+", name):
            raise RuntimeError("项目名只能是字母/数字/下划线/连字符")
        if not blank and arc not in storyboard.ARCS:
            raise RuntimeError(f"未知 Arc「{arc}」")
        if not blank and not message:
            raise RuntimeError("缺 message（一句话论点）")
        d = os.path.join(self._projects_root(), name)
        if os.path.isdir(d):
            raise RuntimeError(f"项目 {name} 已存在")
        os.makedirs(d, exist_ok=True)
        if blank:
            # 编辑器内「新建视频」：空白工程 + 一个标题占位镜，不跑向导
            spec = {
                "schema_version": "1.0",
                "composition": {"id": name,
                                "format": str(body.get("format") or "16:9"),
                                "fps": int(body.get("fps") or 30)},
                "sfx": {"enabled": True},
                "transitions": {"type": "fade", "duration": 0.45},
                "scenes": [{
                    "type": "title", "kicker": "NEW PROJECT",
                    "text": "新视频",
                    "subtitle": "在左侧对话或属性面板开始编辑",
                    "duration": 3, "bg": "#0f1117",
                    "animation": "fade_in_up", "transition": "fade"}],
            }
        else:
            spec = storyboard.build(
                arc, message, audience=str(body.get("audience") or ""),
                mood=str(body.get("mood") or ""),
                fmt=str(body.get("format") or "9:16"),
                fps=int(body.get("fps") or 30),
                voice=str(body.get("voice") or "Tingting"))
            spec["composition"]["id"] = name
        # 品牌 kit 注入（HF brand kits 语义）：Make Something 向导显式
        # 选 kit > workspace default pin > 无品牌保持 Arc 默认色板。
        brand_name = "" if blank else str(body.get("brand") or "").strip()
        if not brand_name:
            try:
                broot = os.path.expanduser(os.environ.get(
                    "XMEDIA_BRAND_DIR", "~/.xmedia/brands"))
                pin = os.path.join(broot, ".default")
                if os.path.isfile(pin):
                    brand_name = open(pin, encoding="utf-8").read().strip()
            except OSError:
                brand_name = ""
        if brand_name:
            try:
                broot = os.path.expanduser(os.environ.get(
                    "XMEDIA_BRAND_DIR", "~/.xmedia/brands"))
                bfile = os.path.join(broot, brand_name + ".json")
                if os.path.isfile(bfile):
                    brand = json.load(open(bfile, encoding="utf-8"))
                    sys.path.insert(0, TOOLS_DIR)
                    import agent
                    spec, _ = agent.apply_brand(spec, brand)
            except (OSError, json.JSONDecodeError, ValueError):
                pass
        spec_file = os.path.join(d, "spec.json")
        with open(spec_file, "w", encoding="utf-8") as f:
            json.dump(spec, f, ensure_ascii=False, indent=1)
            f.write("\n")
        # 手动绑定（open_project 要求契约页已生成，而这里正是要生成它）
        with self._lock:
            self.contract_path = os.path.join(d, "contract.html")
            self.spec_path = spec_file
            self.spec_dir = d
            self.current_spec = spec
            self._register_spec_paths(spec)
            self._compose()   # 写项目目录的 contract.html
            findings, errors, _, _ = validate.validate(self.current_html)
        # 首剪的听觉维度（HF first-cut 产出"能看能听"的一条）：旁白
        # 后台生成——用户跳进编辑器时分镜已就绪，TTS 完成后刷新即见。
        # 线程失败静默（无 say/音色环境 TTS 失败是常态）。空白工程不跑。
        if not blank:
            threading.Thread(target=self._safe_tts, args=(spec_file,),
                             daemon=True).start()
        return {"name": name, "url": "/project/" + name,
                "scenes": len(spec.get("scenes") or []),
                "errors": errors}

    def _safe_tts(self, expected_spec_path=None):
        try:
            self._run_tts(expected_spec_path=expected_spec_path)
        except Exception:
            pass

    def _cancel_bake(self):
        """终止进行中的导出（Export 面板的取消渲染）。"""
        with self._lock:
            if not self.job or self.job["proc"].poll() is not None:
                raise RuntimeError("无进行中的导出任务")
            self.job["cancelled"] = True
            self.job["proc"].terminate()
            return {"cancelled": True}

    def _job_status(self, job_id):
        with self._lock:
            if not self.job or self.job["id"] != job_id:
                raise RuntimeError("无此任务")
            proc = self.job["proc"]
            running = proc.poll() is None
            if not running and not self.job["output_read"]:
                output = proc.stdout.read().strip()
                self.job["rc"] = proc.returncode
                self.job["output_read"] = True
                self.job["tail"] = (self.job["tail"] + "\n" + output).strip()[-800:]
                if (self.job["rc"] != 0 and not self.job.get("cancelled")
                        and not self.job["fallback"]):
                    try:
                        fallback_cmd = self._playwright_bake_cmd(*self.job["bake_args"])
                        self.job["proc"] = subprocess.Popen(
                            fallback_cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
                    except (OSError, RuntimeError) as exc:
                        self.job["tail"] = (
                            self.job["tail"] + "\nPlaywright 回退失败：" + str(exc))[-800:]
                    else:
                        self.job["fallback"] = True
                        self.job["rc"] = -1
                        self.job["output_read"] = False
                        running = True
                m = re.search(r"html_bake: (\S+\.mp4)", self.job["tail"])
                if m:
                    self.job["out"] = m.group(1)
            return {"running": running, "rc": self.job.get("rc", -1),
                    "cancelled": bool(self.job.get("cancelled")),
                    "fallback": bool(self.job["fallback"]),
                    "out": self.job["out"],
                    "elapsed": time.time() - self.job["start"],
                    "tail": self.job["tail"]}

    # ---- Agent / ASR / 素材导入（对位 Remotion「Make videos agentically」）----
    def _spec_root(self):
        return os.path.dirname(self.spec_path) if self.spec_path else self.spec_dir

    def _materialize_lottie_assets(self, spec):
        project_root = os.path.realpath(self._spec_root())
        builtin_root = os.path.realpath(os.path.join(ROOT_DIR, "assets", "lottie"))
        for scene in (spec.get("scenes") or []):
            if not isinstance(scene, dict) or scene.get("type") != "lottie":
                continue
            src = scene.get("src")
            if not isinstance(src, str) or os.path.isabs(src):
                continue
            normalized = src.replace("\\", "/")
            if not normalized.startswith("assets/lottie/"):
                continue
            dest = os.path.realpath(os.path.join(project_root, normalized))
            builtin = os.path.realpath(os.path.join(ROOT_DIR, normalized))
            if not dest.startswith(project_root + os.sep):
                continue
            if not builtin.startswith(builtin_root + os.sep):
                continue
            if os.path.isfile(dest) or not os.path.isfile(builtin):
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copyfile(builtin, dest)

    def _apply_spec(self, spec, record=True):
        """外部（Agent / import / LLM）产出的 spec 统一走校验 → 写回 → 重组。
        撤销回放不记新快照（否则撤销栈会被撤销操作自身污染）。"""
        import agent
        agent.validate_spec(spec, self._spec_root())
        if record:
            self._record_run()
        self._write_spec(spec)
        return self._compose()

    def _import_web_scene(self, body):
        """导入网页为 html 场景：本地 html 文件（data URL，存 assets/web/）
        或外部网址（iframe src）。iframe 内可跑 JS、可加载整站。"""
        if self.current_spec is None:
            raise RuntimeError("未绑定 spec 文件")
        import html as _html
        import urllib.parse
        root = self._spec_root()
        url = str(body.get("url") or "").strip()
        src = ""
        if body.get("data"):
            raw = str(body["data"])
            name = os.path.basename(str(body.get("name") or "web.html"))
            if not name.lower().endswith((".html", ".htm")):
                name += ".html"
            m = re.match(r"data:([^;,]*)(;base64)?,(.*)$", raw, re.S)
            if not m:
                raise RuntimeError("无效的 html 文件数据")
            data = (base64.b64decode(m.group(3)) if m.group(2)
                    else urllib.parse.unquote_to_bytes(m.group(3)))
            d = os.path.join(root, "assets", "web")
            os.makedirs(d, exist_ok=True)
            safe = re.sub(r"[^\w.\-]", "_", name) or "web.html"
            with open(os.path.join(d, safe), "wb") as fh:
                fh.write(data)
            src = "assets/web/" + safe
        elif url:
            if not re.match(r"^https?://", url, re.I):
                raise RuntimeError("网址需以 http:// 或 https:// 开头")
            src = url
        else:
            raise RuntimeError("请填写网址或选择本地 html 文件")
        try:
            dur = float(body.get("duration") or 6)
        except (TypeError, ValueError):
            dur = 6.0
        dur = max(0.5, dur)
        iframe = ('<iframe src="%s" style="width:100%%;height:100%%;border:0;'
                  'display:block;background:#000" loading="lazy"></iframe>'
                  % _html.escape(src, quote=True))
        spec = copy.deepcopy(self.current_spec)
        scenes = spec.setdefault("scenes", [])
        scenes.append({"type": "html", "html": iframe, "css": "",
                       "duration": dur, "bg": body.get("bg") or "#000000",
                       "animation": "none", "transition": "none"})
        composed = self._apply_spec(spec)
        return {"scene_index": len(scenes) - 1, "src": src,
                "composed": composed, "spec": self.current_spec}

    def _digital_human_catalog(self):
        import digital_human
        return digital_human.catalog(self._spec_root())

    def _digital_human_upload(self, body):
        import digital_human
        return digital_human.save_avatar(
            self._spec_root(), body.get("name"), body.get("data"))

    def _digital_human_avatar(self, avatar_id):
        import digital_human
        root = self._spec_root()
        avatar = next((a for a in digital_human.list_avatars(root)
                       if a["id"] == avatar_id), None)
        if avatar is None:
            raise RuntimeError("未知人物素材")
        if avatar.get("file"):
            full = digital_human.avatar_file(root, avatar_id)
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            with open(full, "rb") as fh:
                return fh.read(), ctype
        label = avatar["name"].replace("Presenter ", "P")
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 320">'
               '<rect width="320" height="320" rx="28" fill="#172033"/>'
               f'<circle cx="160" cy="120" r="58" fill="{avatar["color"]}"/>'
               f'<path d="M52 320v-52a108 108 0 0 1 216 0v52" fill="{avatar["color"]}"/>'
               f'<text x="160" y="300" text-anchor="middle" fill="white" '
               f'font-family="sans-serif" font-size="30">{label}</text></svg>')
        return svg, "image/svg+xml"

    def _start_digital_human(self, body):
        import digital_human
        if self.current_spec is None:
            raise RuntimeError("未绑定 spec 文件")
        root = os.path.realpath(self._spec_root())
        opts = digital_human.normalize_options(body.get("options"), root)
        with self._lock:
            job_id = self.digital_human_seq
            self.digital_human_seq += 1
            job = {"id": job_id, "options": opts, "project": root,
                   "spec_path": self.spec_path, "running": True, "done": False,
                   "progress": 0, "stage": "等待生成", "error": None,
                   "inserted": False, "scene_index": None, "cached": False,
                   "auto_insert": bool(body.get("auto_insert", True)),
                   "start": time.time()}
            self.digital_human_jobs[job_id] = job
        threading.Thread(target=self._digital_human_thread, args=(job,),
                         daemon=True).start()
        return {"id": job_id, **self._digital_human_status(job_id)}

    def _digital_human_thread(self, job):
        import digital_human
        root = job["project"]
        try:
            def progress(value, stage):
                with self._lock:
                    job["progress"] = value
                    job["stage"] = stage
            opts, rel, duration, cached = digital_human.generate(
                job["options"], root, progress)
            full = os.path.realpath(os.path.join(root, rel))
            with self._lock:
                job.update({"output": rel, "duration": duration,
                            "cached": cached})
                self.external_files.add(full)
            if job["auto_insert"]:
                self._insert_digital_human(job["id"])
        except Exception as exc:
            with self._lock:
                job["error"] = str(exc)
                job["stage"] = "生成失败"
        finally:
            with self._lock:
                job["running"] = False
                job["done"] = True

    def _digital_human_status(self, job_id):
        with self._lock:
            job = self.digital_human_jobs.get(job_id)
            if job is None:
                raise RuntimeError("无此数字人任务")
            result = {k: v for k, v in job.items() if k != "spec_path"}
            result["elapsed"] = round(time.time() - job["start"], 2)
            if job.get("output"):
                full = os.path.realpath(os.path.join(job["project"], job["output"]))
                result["preview_url"] = EXTERNAL_ASSET_PREFIX + full
            return result

    def _insert_digital_human(self, job_id, after_index=None):
        import agent
        with self._lock:
            job = self.digital_human_jobs.get(job_id)
            if job is None or not job.get("output"):
                raise RuntimeError("数字人尚未生成完成")
            if job.get("inserted"):
                return {"scene_index": job["scene_index"], "inserted": False}
            if (not self.spec_path or
                    os.path.realpath(self._spec_root()) != job["project"]):
                raise RuntimeError("项目已切换，请返回原项目插入数字人")
            spec = copy.deepcopy(self.current_spec)
            scenes = spec.get("scenes") or []
            if after_index is None:
                pos = len(scenes)
            else:
                after_index = int(after_index)
                if not 0 <= after_index < len(scenes):
                    raise ValueError("插入位置无效")
                pos = after_index + 1
            opts = job["options"]
            scene = {"type": "html", "html": "", "css": "", "bg": "#000000",
                     "duration": job["duration"], "animation": "none",
                     "transition": "none", "video": job["output"],
                     "digital_human": {**opts, "job_id": job_id,
                                       "output": job["output"]}}
            if pos:
                anchor = scenes[pos - 1]
                if "start" in anchor or int(anchor.get("track") or 0) > 0:
                    parsed = parse_scenes(self.current_html) or []
                    # HTML 与 spec 可能不同步（解析结果更短），越界时回退 None
                    meta = parsed[pos - 1] if 0 <= pos - 1 < len(parsed) else None
                    end = (float(meta.get("start", 0)) if meta else 0) + \
                        float(anchor.get("duration") or job["duration"])
                    scene["track"] = int(anchor.get("track") or 0)
                    scene["start"] = round(end, 3)
            scenes.insert(pos, scene)
            spec["scenes"] = scenes
            agent.validate_spec(spec, self._spec_root())
            self._record_run("插入 AI 数字人")
            self._write_spec(spec)
            composed = self._compose()
            if not composed.get("ok"):
                raise RuntimeError("数字人已写入，但契约校验未通过")
            job["inserted"] = True
            job["scene_index"] = pos
            return {"scene_index": pos, "inserted": True,
                    "duration": job["duration"]}

    PROJECT_RUNS_MAX = 20

    def _project_path(self):
        return os.path.join(self._spec_root(), "project.json")

    def _load_runs(self):
        try:
            with open(self._project_path(), encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("runs"), list):
                return data["runs"]
        except (OSError, json.JSONDecodeError, ValueError):
            pass
        return []

    def _save_runs(self, runs):
        data = {"name": os.path.splitext(os.path.basename(
                    self.spec_path or "project"))[0],
                "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "runs": runs}
        try:
            with open(self._project_path(), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
        except OSError:
            pass

    def _record_run(self, message="", backend="rule"):
        """spec 变更前记录快照（run 栈）：{ts, message, backend,
        spec_before}。持久化到 <spec 根>/project.json，上限 20 轮。"""
        runs = self._load_runs()
        runs.append({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                     "message": str(message)[:200],
                     "backend": backend,
                     "spec_before": self.current_spec})
        del runs[:-self.PROJECT_RUNS_MAX]
        self._save_runs(runs)

    def _undo_run(self, idx):
        """撤销第 idx 轮（0-based）：恢复该轮之前的状态，丢弃该轮及之后
        的所有轮（时间线一致性）。"""
        runs = self._load_runs()
        if not runs:
            raise RuntimeError("当前没有可撤销的历史记录")
        if idx is None or not (0 <= idx < len(runs)):
            idx = len(runs) - 1
        run = runs[idx]
        spec_before = run.get("spec_before")
        if not isinstance(spec_before, dict) or not spec_before.get("scenes"):
            raise RuntimeError(f"run {idx} 没有可恢复的快照")
        runs = runs[:idx]
        self._save_runs(runs)
        self._restore_trash(run.get("gc_batch"))  # 只恢复这轮清理的资源
        return self._apply_spec(spec_before, record=False)

    def _run_tts(self, expected_spec_path=None):
        with self._lock:
            spec_path = self.spec_path
            if spec_path is None:
                raise RuntimeError("未绑定 spec 文件")
            if expected_spec_path and spec_path != expected_spec_path:
                return {"generated": "", "spec": self.current_spec}
        proc = subprocess.run(
            [sys.executable, os.path.join(TOOLS_DIR, "tts.py"),
             spec_path, "-o", spec_path],
            capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr[-400:] or "TTS 失败")
        with self._lock:
            if expected_spec_path and self.spec_path != expected_spec_path:
                return {"generated": "", "spec": self.current_spec}
            self.current_spec = self._load_spec()
            # 旁白字幕依赖 narration——重组契约页把字幕 DOM 带进去
            # （不重组的话预览/导出里字幕永远不出现，用户观感"TTS 没用"）。
            self._compose()
            return {"generated": proc.stdout.strip()[-200:],
                    "spec": self.current_spec}

    def _run_import(self, opts):
        import importer
        raw = str(opts.get("dir") or "").strip()
        # 容忍从 Finder / 终端粘贴时带上的引号
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'“”‘’":
            raw = raw[1:-1].strip()
        src = os.path.expanduser(raw)
        # 相对路径按 spec 目录解析，避免受服务进程 CWD 影响（与缩略图同源）。
        if src and not os.path.isabs(src):
            cand = os.path.join(self._spec_root(), src)
            if os.path.exists(cand):
                src = cand
        if not src:
            raise RuntimeError(
                "请提供素材路径，例如「导入 ~/Downloads/2026-11-15」或"
                "「导入 ~/Movies/kpl.mp4」，也可以点「导入素材」按钮选择。")
        if not os.path.exists(src):
            raise RuntimeError(
                f"路径不存在：{src}，请检查拼写，或改用「导入素材」按钮选择"
                f"文件 / 目录")
        if not os.path.isfile(src) and not os.path.isdir(src):
            raise RuntimeError(f"既不是文件也不是目录：{src}")
        captions = os.path.expanduser(str(opts.get("captions") or ""))
        spec, notes = importer.build_spec(
            src, self._spec_root(),
            fmt=opts.get("format") or "16:9",
            fps=int(opts.get("fps") or 30),
            asr=bool(opts.get("asr")),
            captions_file=captions,
            endcard=bool(opts.get("endcard")),
            brand=opts.get("brand") or "xmedia-kit",
            tagline=opts.get("tagline") or "",
            bg=opts.get("bg") or "#000000",
            sfx=bool(opts.get("sfx")),
            provider=opts.get("provider") or "auto")
        # 记住「上次导入位置」：单文件时记它所在目录，方便下次复用。
        self.last_import_dir = (os.path.dirname(src)
                                if os.path.isfile(src) else src)
        # 合并策略：默认「替换」——时间轴只留本次导入的素材，避免上一次
        # 导入的内容残留在新素材前面；只有显式 append=true（或旧参数
        # replace=false）才追加到末尾。
        do_append = bool(opts.get("append")) or opts.get("replace") is False
        if do_append:
            dup = self._duplicate_note(spec)
            if dup:
                notes.append(dup)
            merged = self._append_import(spec)
        else:
            merged = self._replace_import(spec)
        # 导入前快照，供「撤销导入」回滚（替换是破坏性的，必须留后路）。
        import copy
        prev = copy.deepcopy(self.current_spec) if self.current_spec else None
        composed = self._apply_spec(merged)
        if prev and (prev.get("scenes") or []):
            self._undo_spec = prev
            self._undo_label = "{} 场景 · {:.2f}s".format(
                len(prev.get("scenes") or []),
                sum(float(s.get("duration") or 0)
                    for s in prev.get("scenes") or []))
        else:
            self._undo_spec = None
            self._undo_label = ""
        if not do_append:
            notes.append("已替换时间轴（仅保留本次导入）；勾选「追加到当前"
                         "时间轴」可保留原有内容")
        return {"dir": src, "notes": notes,
                "single_file": os.path.isfile(src),
                "mode": "append" if do_append else "replace",
                "can_undo": bool(self._undo_spec),
                "composed": composed,
                "spec": self.current_spec}

    def _duplicate_note(self, new_spec):
        """导入的素材与现有场景同文件时返回提示文案，否则空串。"""
        try:
            existing = set()
            for sc in (self.current_spec or {}).get("scenes") or []:
                v = sc.get("video")
                if isinstance(v, str) and v:
                    p = v if os.path.isabs(v) else os.path.join(
                        self._spec_root(), v)
                    existing.add(os.path.realpath(p))
            for sc in new_spec.get("scenes") or []:
                v = sc.get("video")
                if not isinstance(v, str) or not v:
                    continue
                p = v if os.path.isabs(v) else os.path.join(
                    self._spec_root(), v)
                if os.path.realpath(p) in existing:
                    return ("提示：该素材已在时间轴上，本次为追加；若要只保留"
                            "本次导入，取消勾选「追加到当前时间轴」。")
        except Exception:
            pass
        return ""

    def _append_import(self, new_spec):
        """非破坏性导入：把导入的场景追加到当前时间轴末尾，保留当前
        的 composition / 背景 / 转场 / SFX 等全局设置；导入的全局字幕段
        按当前总时长偏移后并入。当前无内容时直接采用导入结果。"""
        import copy
        import asr
        base = copy.deepcopy(self.current_spec or {})
        if not (base.get("scenes")):
            return new_spec
        base.setdefault("scenes", [])
        cur_total = 0.0
        if self.current_html:
            try:
                cur_total = parse_total(self.current_html,
                                        parse_scenes(self.current_html))
            except Exception:
                cur_total = 0.0
        caps = new_spec.get("captions")
        if isinstance(caps, dict) and caps.get("segments"):
            shifted = []
            for seg in caps["segments"]:
                s = dict(seg)
                s["start"] = round((s.get("start") or 0) + cur_total, 3)
                s["end"] = round((s.get("end") or 0) + cur_total, 3)
                shifted.append(s)
            existing = base.get("captions", {}) or {}
            merged_segs = list(existing.get("segments", [])) + shifted
            base["captions"] = {"enabled": True,
                                "segments": asr.normalize_segments(merged_segs)}
        base["scenes"].extend(new_spec.get("scenes", []))
        return base

    def _replace_import(self, new_spec):
        """破坏性导入：整条时间轴换成本次素材（默认行为）。

        只保留导入 spec 自身的 composition / 背景 / 转场 / SFX，避免上一
        次导入的画面、字幕、BGM 残留到新素材前面。"""
        import copy
        spec = copy.deepcopy(new_spec or {})
        spec.setdefault("schema_version", "1.0")
        spec.setdefault("scenes", [])
        return spec

    def _undo_import(self):
        """把时间轴回滚到最近一次导入前的状态。"""
        if not self._undo_spec:
            raise RuntimeError("没有可撤销的导入")
        spec = self._undo_spec
        self._undo_spec = None
        label = self._undo_label
        self._undo_label = ""
        return {"restored": label,
                "composed": self._apply_spec(spec),
                "spec": self.current_spec}

    def _run_asr(self, opts=None):
        """对当前 spec 里每个 video 场景跑 ASR，按累计起点合成全局字幕段。"""
        import asr
        opts = opts or {}
        spec = copy.deepcopy(self.current_spec or {})
        cursor, segs, notes = 0.0, [], []
        for idx, sc in enumerate(spec.get("scenes") or []):
            try:
                dur = float(sc.get("duration", 3))
            except (TypeError, ValueError):
                dur = 3.0
            video = sc.get("video")
            if video:
                path = (video if os.path.isabs(video) else
                        os.path.join(self._spec_root(), video))
                try:
                    res = asr.transcribe_with_fallback(
                        path, provider=opts.get("provider") or "auto",
                        srt_path=opts.get("srt") or None)
                    for seg in res["segments"]:
                        segs.append({"start": round(cursor + seg["start"], 3),
                                     "end": round(cursor + seg["end"], 3),
                                     "text": seg["text"]})
                    notes.append(f"scene-{idx}: {len(res['segments'])} 段"
                                 f"（{res['provider']}）")
                except Exception as e:
                    notes.append(f"scene-{idx} 跳过：{e}")
            cursor += dur
        if not segs:
            # 把每个场景的失败原因带回给前端，而不是只给一句笼统的报错
            detail = "；".join(notes)[-400:] if notes else "当前时间轴没有视频素材"
            hint = ""
            if "未安装" in detail or "没有可用的 ASR" in detail:
                hint = "。可执行 pip install faster-whisper，或给素材配同名 .srt"
            return {"ok": False, "notes": notes,
                    "error": f"没有产出字幕段：{detail}{hint}"}
        spec.setdefault("captions", {})["enabled"] = True
        spec["captions"]["segments"] = asr.normalize_segments(
            segs, cursor + 3.0)
        return {"ok": True, "segments": len(spec["captions"]["segments"]),
                "notes": notes, "composed": self._apply_spec(spec),
                "spec": self.current_spec}

    def _brands_dir(self):
        return os.path.expanduser(
            os.environ.get("XMEDIA_BRAND_DIR", "~/.xmedia/brands"))

    def _brands_list(self):
        """品牌 kits 清单（HF Brand kits 左栏列表）：名/来源/色板/字体/
        logo/是否默认。brand JSON 很小，全量随列表下发，详情免二次请求。"""
        d = self._brands_dir()
        pin = os.path.join(d, ".default")
        pinned = ""
        if os.path.isfile(pin):
            try:
                pinned = open(pin, encoding="utf-8").read().strip()
            except OSError:
                pinned = ""
        kits = []
        if os.path.isdir(d):
            for f in sorted(os.listdir(d)):
                if not f.endswith(".json"):
                    continue
                try:
                    b = json.load(open(os.path.join(d, f),
                                       encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                base_name = f[:-5]
                b["_id"] = base_name
                b["_default"] = (base_name == pinned)
                # Files 清单（HF kit 的 Files 分类）：该 kit 专属的
                # 落盘文件（JSON/logo/截图），相对路径+大小。
                files = []
                for rel in (f, "assets/" + base_name + "-logo.png",
                            "assets/" + base_name + "-logo.jpg",
                            "assets/" + base_name + "-logo.svg",
                            "assets/" + base_name + "-logo.webp",
                            "shots/" + base_name + "-home.jpg",
                            "shots/" + base_name + "-mid.jpg",
                            "shots/" + base_name + "-low.jpg"):
                    fp = os.path.join(d, rel)
                    if os.path.isfile(fp):
                        files.append({"path": rel,
                                      "bytes": os.path.getsize(fp)})
                seen_f = {x["path"] for x in files}
                for extra in ((b.get("product_surfaces") or []) + (b.get("context_files") or []) +
                              (b.get("font_files") or []) + (b.get("audio_files") or [])):
                    rp = str((extra or {}).get("path") or "").strip()
                    if rp and rp not in seen_f and os.path.isfile(os.path.join(d, rp)):
                        seen_f.add(rp)
                        files.append({"path": rp, "bytes": os.path.getsize(os.path.join(d, rp))})
                b["_files"] = files
                kits.append(b)
        return {"brands": kits}

    def _brand_scan_api(self, body):
        """HF Brand kits 的「Scan my site」：抓站点色板/字体/logo 存 kit
        （subprocess 复用 xmedia brand scan，扫描同步、至多 ~60s）。"""
        url = str(body.get("url") or "").strip()
        if not url:
            raise ValueError("需要 url")
        if url.lower().startswith("file://"):
            raise ValueError("HTTP 接口不允许扫描本地 file:// URL")
        name = re.sub(r"[^\w\-]", "", str(body.get("name") or ""))[:24]
        if not name:
            host = url.split("//", 1)[-1].split("/", 1)[0]
            host = host.split(":")[0].lower()
            if host.startswith("www."):
                host = host[4:]
            name = re.sub(r"[^\w\-]", "", host.split(".")[0]) or "scanned"
        try:
            r = subprocess.run(
                [sys.executable, os.path.join(TOOLS_DIR, "xmedia.py"),
                 "brand", "scan", name, "--url", url],
                capture_output=True, text=True, timeout=60,
                cwd=os.path.dirname(TOOLS_DIR))
        except subprocess.TimeoutExpired:
            raise ValueError("扫描超时（网站响应太慢），稍后再试")
        fpath = os.path.join(self._brands_dir(), name + ".json")
        if r.returncode != 0 or not os.path.isfile(fpath):
            tail = [ln for ln in (r.stderr or r.stdout or "").strip()
                    .splitlines() if ln.strip()]
            raise ValueError("扫描失败：" +
                             (tail[-1] if tail else "未知错误"))
        brand = json.load(open(fpath, encoding="utf-8"))
        return {"ok": True, "name": name, "brand": brand}

    def _brand_default(self, body):
        """default pin（HF brand kits 的 default 语义）：新项目创建时
        自动应用该品牌；name 为空 = 取消 pin。"""
        name = str(body.get("name") or "").strip()
        if name and not re.fullmatch(r"[\w\-]+", name):
            raise ValueError("品牌名不合法")
        d = self._brands_dir()
        os.makedirs(d, exist_ok=True)
        pin = os.path.join(d, ".default")
        if not name:
            if os.path.isfile(pin):
                os.remove(pin)
            return {"ok": True, "default": ""}
        if not os.path.isfile(os.path.join(d, name + ".json")):
            raise ValueError(f"品牌 {name} 不存在")
        with open(pin, "w", encoding="utf-8") as fh:
            fh.write(name + "\n")
        return {"ok": True, "default": name}

    def _brand_create_video(self, body):
        """基于已扫描品牌（站点核心文案 + 截图 + Logo + 色板）一键创建宣传视频项目。"""
        import agent
        import storyboard
        import validate
        name = str(body.get("name") or "").strip()
        if not name or not re.fullmatch(r"[\w\-]+", name):
            raise ValueError("品牌名不合法")
        bdir = self._brands_dir()
        bfile = os.path.join(bdir, name + ".json")
        if not os.path.isfile(bfile):
            raise ValueError(f"品牌 {name} 不存在")
        brand = json.load(open(bfile, encoding="utf-8"))
        summary = brand.get("site_summary") or {}
        vdict = brand.get("voice") if isinstance(brand.get("voice"), dict) else {}
        hero = str(summary.get("hero_title") or brand.get("logo_text") or name).strip()
        sub = str(vdict.get("tagline") or summary.get("hero_subtitle") or summary.get("description") or brand.get("description") or "品牌官网核心亮点").strip()
        bullets = [str(b).strip() for b in (summary.get("bullets") or vdict.get("say") or []) if str(b).strip()]
        host = str(brand.get("source_url") or "").split("//")[-1].split("/")[0]

        fmt = str(body.get("format") or "16:9")
        if fmt not in ("16:9", "9:16", "1:1", "4:5"):
            fmt = "16:9"
        slug = re.sub(r"[^\w\-]", "-", f"{name}-launch").strip("-")[:28]
        proj_dir = self._projects_root()
        os.makedirs(proj_dir, exist_ok=True)
        cand = slug
        n = 2
        while os.path.exists(os.path.join(proj_dir, cand)):
            cand = f"{slug}-{n}"
            n += 1
        d = os.path.join(proj_dir, cand)
        os.makedirs(os.path.join(d, "assets"), exist_ok=True)

        # 把品牌 logo 和网站首屏截图拷贝进项目 assets/，确保离线沙箱播放与导出可用
        logo_rel = ""
        li = brand.get("logo_image") or ""
        if li:
            src_logo = os.path.join(bdir, li) if not os.path.isabs(li) else li
            if os.path.isfile(src_logo):
                dst_logo = os.path.join(d, "assets", os.path.basename(src_logo))
                shutil.copy2(src_logo, dst_logo)
                logo_rel = "assets/" + os.path.basename(src_logo)
                brand["logo_src"] = logo_rel
        surf_cands = []
        if brand.get("screenshot"):
            surf_cands.append((brand["screenshot"], "首页首屏概览"))
        for sf in (brand.get("product_surfaces") or []):
            sp = (sf or {}).get("path")
            if sp and all(sp != x[0] for x in surf_cands):
                surf_cands.append((sp, (sf or {}).get("label") or "核心界面"))
        surface_rels = []
        for sp, slbl in surf_cands[:3]:
            src_shot = os.path.join(bdir, sp) if not os.path.isabs(sp) else sp
            if os.path.isfile(src_shot):
                dst_shot = os.path.join(d, "assets", "brand-" + os.path.basename(src_shot))
                shutil.copy2(src_shot, dst_shot)
                surface_rels.append(("assets/" + os.path.basename(dst_shot), slbl))
        shot_rel = surface_rels[0][0] if surface_rels else ""

        pal = brand.get("palette") or ["#1a1a2e", "#16213e", "#0f3460"]
        bg_c = brand.get("background") or pal[0]
        ink_c = brand.get("text_color") or "#f0f0f5"
        tts_v = brand.get("tts_voice") or (brand.get("voice") if isinstance(brand.get("voice"), str) else "Tingting")
        spec = storyboard.build("launch", hero, fmt=fmt, voice=tts_v)
        scenes = [
            {
                "type": "title",
                "kicker": host.upper() if host else name.upper(),
                "text": hero[:60],
                "subtitle": sub[:100],
                "duration": 3.5,
                "bg": bg_c,
                "text_color": ink_c,
                "animation": "fade_in_up",
            },
            {
                "type": "list",
                "kicker": "CORE HIGHLIGHTS",
                "text": "为什么选择 " + (brand.get("logo_text") or name),
                "items": bullets[:3] if bullets else [
                    sub[:32] or "更简洁直观的使用体验",
                    "开箱即用，效率大幅提升",
                    "全流程确定性品质交付",
                ],
                "duration": 4.0,
                "bg": pal[0],
                "text_color": "#ffffff",
                "animation": "slide_in_left",
                "transition": "fade",
            },
        ]
        if shot_rel:
            scenes.append({
                "type": "text",
                "kicker": "LIVE PREVIEW",
                "text": (hero[:36] + " · 真实界面一览") if hero else "官网实景概览",
                "content": [{"text": (summary.get("description") or sub)[:70]}],
                "image": {"src": shot_rel, "mode": "backdrop"},
                "duration": 3.8,
                "bg": bg_c,
                "text_color": "#ffffff",
                "animation": "zoom_in",
                "transition": "wipe",
            })
        if len(surface_rels) >= 2:
            scenes.append({
                "type": "text",
                "kicker": "FEATURE TOUR",
                "text": surface_rels[1][1],
                "content": [{"text": (bullets[1] if len(bullets) > 1 else sub)[:70]}],
                "image": {"src": surface_rels[1][0], "mode": "backdrop"},
                "duration": 3.5,
                "bg": bg_c,
                "text_color": "#ffffff",
                "animation": "fade_in_up",
                "transition": "slide-left",
            })
        scenes.append({
            "type": "stats",
            "kicker": "BY THE NUMBERS",
            "value": (bullets[0][:12] if bullets and re.search(r"\d", bullets[0]) else "10×"),
            "description": bullets[-1][:48] if bullets else "全面提速工作流程",
            "duration": 3.2,
            "bg": pal[min(1, len(pal) - 1)],
            "text_color": "#ffffff",
            "animation": "pop_in",
            "transition": "slide-left",
        })
        scenes.append({
            "type": "outro",
            "text": brand.get("outro_text") or (f"立即访问 {host}" if host else f"探索 {name}"),
            "duration": 2.8,
            "bg": pal[min(2, len(pal) - 1)],
            "text_color": "#ffffff",
            "animation": "fade_in",
            "transition": "fade",
        })
        spec["scenes"] = scenes
        spec["background"] = bg_c
        spec["composition"]["id"] = cand
        spec["transitions"] = {"type": "fade", "duration": 0.45}
        spec, _ = agent.apply_brand(spec, brand)

        spec_file = os.path.join(d, "spec.json")
        with open(spec_file, "w", encoding="utf-8") as f:
            json.dump(spec, f, ensure_ascii=False, indent=1)
            f.write("\n")
        with self._lock:
            self.contract_path = os.path.join(d, "contract.html")
            self.spec_path = spec_file
            self.spec_dir = d
            self.current_spec = spec
            self._register_spec_paths(spec)
            self._compose()
            _, errors, _, _ = validate.validate(self.current_html)
        return {"ok": True, "name": cand, "url": "/project/" + cand,
                "scenes": len(scenes), "errors": errors}

    def _scan_media_files(self, root_dir, extra_exts=None):
        """扫描项目目录下可用本地图片/音视频相对路径（排除缓存）。"""
        out = []
        if not root_dir or not os.path.isdir(root_dir):
            return out
        exts = {".jpg", ".jpeg", ".png", ".webp", ".svg", ".gif",
                ".mp4", ".mov", ".webm", ".mp3", ".wav", ".m4a"}
        if extra_exts:
            exts = exts | set(extra_exts)
        base_depth = root_dir.rstrip(os.sep).count(os.sep)
        for cur, dirs, files in os.walk(root_dir):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".")
                             and d not in ("__thumbs__", "node_modules"))
            if cur.count(os.sep) - base_depth > 2:
                dirs[:] = []
                continue
            for fn in sorted(files):
                if fn.startswith("."):
                    continue
                is_lottie = False
                if os.path.splitext(fn)[1].lower() == ".json":
                    try:
                        with open(os.path.join(cur, fn), "r", encoding="utf-8") as f:
                            data = json.load(f)
                        is_lottie = (isinstance(data, dict) and
                                     isinstance(data.get("layers"), list) and
                                     "fr" in data)
                    except (OSError, json.JSONDecodeError):
                        pass
                if os.path.splitext(fn)[1].lower() in exts or is_lottie:
                    rel = os.path.relpath(os.path.join(cur, fn), root_dir)
                    out.append(rel)
                    if len(out) >= 80:
                        return out
        return out

    def _scan_project_files(self, root_dir):
        """扫描项目目录下所有工程文件与媒体资产（含 json/html/md/jsonl 等）。"""
        return self._scan_media_files(
            root_dir,
            extra_exts={".json", ".html", ".md", ".txt", ".jsonl", ".css", ".js", ".srt", ".vtt"},
        )

    # 生成资源清理：删场景后把不再被 spec 引用的 TTS 缓存移到
    # <项目>/.trash/<批次>/；时间轴清空时连旧导出与素材库（assets/、
    # imported/）一起清。不直接删盘——撤销或手工都能找回。
    _GEN_EXPORT_RE = re.compile(
        r"^spec .+\.(?:mp4|webm|mov|html_elements\.json)$")
    _GEN_ROOT_FILES = ("spec.voice.m4a", "spec.script.txt", "spec.narrated.json")

    def _trash_root(self):
        root = self.spec_dir
        return os.path.join(root, ".trash") if root else None

    def _gc_orphan_assets(self, include_exports=False):
        """清理 spec 不再引用的生成资源，返回 {moved, batch}。
        include_exports=True（时间轴已清空）时一并清理旧导出与素材库。"""
        root = self.spec_dir
        if not root or not os.path.isdir(root) or self.current_spec is None:
            return {"moved": [], "batch": None}
        spec_text = json.dumps(self.current_spec, ensure_ascii=False)
        candidates = []
        scan_dirs = ["voice"]
        if include_exports:
            scan_dirs += ["assets", "imported"]
        for sub in scan_dirs:
            base = os.path.join(root, sub)
            if not os.path.isdir(base):
                continue
            for cur, dirs, files in os.walk(base):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for fn in files:
                    if not fn.startswith("."):
                        candidates.append(
                            os.path.relpath(os.path.join(cur, fn), root))
        if include_exports:
            for fn in sorted(os.listdir(root)):
                p = os.path.join(root, fn)
                if (os.path.isfile(p) and not fn.startswith(".") and
                        (self._GEN_EXPORT_RE.match(fn) or
                         fn in self._GEN_ROOT_FILES)):
                    candidates.append(fn)
        batch = time.strftime("%Y%m%d-%H%M%S")
        dest_root = os.path.join(self._trash_root(), batch)
        n = 1
        while os.path.exists(dest_root):   # 同一秒内多次清理不能合并批次
            batch = time.strftime("%Y%m%d-%H%M%S") + f"-{n}"
            dest_root = os.path.join(self._trash_root(), batch)
            n += 1
        moved = []
        for rel in candidates:
            if rel in spec_text or os.path.basename(rel) in spec_text:
                continue
            src = os.path.join(root, rel)
            dest = os.path.join(dest_root, rel)
            try:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.move(src, dest)
                moved.append(rel)
            except OSError:
                continue
        if moved:
            try:
                with open(os.path.join(dest_root, "manifest.json"),
                          "w", encoding="utf-8") as f:
                    json.dump({"ts": batch, "files": moved}, f,
                              ensure_ascii=False)
            except OSError:
                pass
        return {"moved": moved, "batch": batch if moved else None}

    def _restore_trash(self, batch):
        """撤销时把 .trash 中指定批次搬回原位（不覆盖现有文件）。"""
        trash = self._trash_root()
        root = self.spec_dir
        if not batch or not trash or not root or not os.path.isdir(trash):
            return 0
        restored = 0
        bdir = os.path.join(trash, batch)
        if os.path.isdir(bdir):
            for cur, dirs, files in os.walk(bdir):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for fn in files:
                    if cur == bdir and fn == "manifest.json":
                        continue
                    src = os.path.join(cur, fn)
                    dest = os.path.join(root, os.path.relpath(src, bdir))
                    if os.path.exists(dest):
                        continue
                    try:
                        os.makedirs(os.path.dirname(dest) or root,
                                    exist_ok=True)
                        shutil.move(src, dest)
                        restored += 1
                    except OSError:
                        continue
            shutil.rmtree(bdir, ignore_errors=True)
        return restored

    def _set_run_gc_batch(self, batch):
        """把本次清理批次记到刚压入的 run 上，撤销时只回滚这一批。"""
        if not batch:
            return
        runs = self._load_runs()
        if not runs:
            return
        runs[-1]["gc_batch"] = batch
        self._save_runs(runs)

    def _effective_llm_config(self):
        with self._lock:
            cfg = dict(self._llm_config)
        # 三级回退: 内存 → 环境变量 → 持久化文件（~/.xmedia/llm.json）
        if not cfg.get("endpoint"):
            cfg = {"endpoint": str(cfg.get("endpoint") or "")}
            cfg_path = os.path.expanduser("~/.xmedia/llm.json")
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
            except (OSError, ValueError):
                pass
        ep = str(cfg.get("endpoint") or os.environ.get(
            "XMEDIA_LLM_ENDPOINT", "")).strip()
        key = str(cfg.get("api_key") or os.environ.get(
            "XMEDIA_LLM_API_KEY", "")).strip()
        model = str(cfg.get("model") or os.environ.get(
            "XMEDIA_LLM_MODEL", "deepseek-v4-flash")).strip() or "deepseek-v4-flash"
        return {"endpoint": ep, "api_key": key, "model": model,
                "configured": bool(ep)}

    def _run_agent(self, message, context=None, on_step=None, on_phase=None,
                   should_cancel=None):
        import agent
        with self._lock:
            before_scenes = copy.deepcopy(
                (self.current_spec or {}).get("scenes") or [])
            cur_spec = copy.deepcopy(self.current_spec)
            spec_root = self._spec_root()
            llm_cfg = self._effective_llm_config()
            hist = self._chat_history_tail()
        result = agent.handle(
            message, cur_spec, spec_root, context=context,
            history=hist, llm_config=llm_cfg, on_step=on_step,
            on_phase=on_phase, should_cancel=should_cancel)
        out = {"reply": result.get("reply", ""), "mode": result.get("mode"),
               "action": result.get("action"),
               "suggestions": result.get("suggestions") or [],
               "choices": result.get("choices") or []}
        if "spec" in result:
            self._record_run(message, result.get("mode") or "api")
            out["composed"] = self._apply_spec(result["spec"])
            out["spec"] = self.current_spec
            out["diff"] = self._spec_diff_summary(
                before_scenes, (self.current_spec or {}).get("scenes") or [])
        action, args = result.get("action"), result.get("args") or {}
        try:
            if action == "tts":
                out["tts"] = self._run_tts()
                out["composed"] = self._compose()
            elif action == "bake":
                out["job"] = self._start_bake()
            elif action == "import":
                out["import"] = self._run_import(args)
            elif action == "asr":
                out["asr"] = self._run_asr(args)
            elif action == "reference":
                out["reference"] = self._run_reference(args)
            elif action == "digital_human":
                out["digital_human"] = self._start_digital_human(args)
            elif action == "recompose":
                out["composed"] = self._compose()
        except Exception as e:
            emsg = str(e)
            if action == "import" and emsg.startswith("素材目录不存在"):
                out["reply"] = emsg
                out["mode"] = "help"
            else:
                out["error"] = emsg
                out.setdefault("reply", "")
                out["reply"] += f"（动作执行失败：{emsg}）"
        steps = [{"kind": "think", "label": "解析指令并匹配处理规则",
                  "status": "done"}]
        if "spec" in result:
            steps.append({"kind": "edit",
                          "label": "应用 spec 变更并热重组预览",
                          "status": "done"})
        if action:
            steps.append({"kind": "check", "label": f"执行动作：{action}",
                          "status": "done"})
        if out.get("error"):
            steps.append({"kind": "stop", "label": "动作执行失败",
                          "status": "done"})
        out["steps"] = steps
        self._chat_log(message, out.get("reply", ""), out.get("mode") or "rule",
                       diff=out.get("diff"), suggestions=out.get("suggestions"),
                       choices=out.get("choices"), steps=steps)
        return out

    AGENT_CHAT_TIMEOUT_S = 900
    AGENT_HISTORY_ROUNDS = 5

    @staticmethod
    def _agent_probe():
        """本地 agent CLI 探测：
        1. XMEDIA_AGENT_CMD 环境变量（最高优先）——任意 agent CLI 接入：
           JSON 数组（'["codebuddy","-p"]'）或 shell 串（'codebuddy -p'）。
           约定：CLI 收到【prompt 作为最后一个参数】，输出纯文本回复
           （claude 的 --output-format json 解析仅对 cli=="claude" 生效）。
           XMEDIA_AGENT_NAME 可选显示名（默认取可执行文件名）。
        2. 内置探测：claude/codebuddy -p --output-format stream-json
           （逐行 JSON 事件流——assistant text 实时进 tail，进程退出 =
           真完成）→ codex exec。"""
        custom = os.environ.get("XMEDIA_AGENT_CMD")
        if custom:
            cmd = None
            try:
                parsed = json.loads(custom)
                if isinstance(parsed, list):
                    cmd = [str(x) for x in parsed]
            except (json.JSONDecodeError, ValueError):
                cmd = None
            if cmd is None:
                cmd = shlex.split(custom)
            if cmd:
                name = (os.environ.get("XMEDIA_AGENT_NAME")
                        or os.path.basename(cmd[0]))
                return {"cli": name, "cmd": cmd, "custom": True}
        for name, cmd in (("claude", ["claude", "-p", "--output-format",
                                      "stream-json", "--verbose"]),
                          ("codebuddy", ["codebuddy", "-p",
                                         "--output-format", "stream-json",
                                         "--permission-mode",
                                         "acceptEdits"]),
                          ("codex", ["codex", "exec"])):
            path = shutil.which(name)
            if path:
                return {"cli": name, "cmd": cmd, "path": path}
        return {"cli": None}

    def _chat_history_tail(self, limit=None):
        path = os.path.join(self._spec_root() or ".", "chat.jsonl")
        rounds = []
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            rounds.append(json.loads(line))
                        except json.JSONDecodeError:
                            pass
        except OSError:
            pass
        n = self.AGENT_HISTORY_ROUNDS if limit is None else limit
        return rounds[-n:]

    def _clear_chat_history(self):
        root = self._spec_root()
        if not root:
            return {"ok": True}
        path = os.path.join(root, "chat.jsonl")
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass
        return {"ok": True}

    def _chat_log(self, message, reply, backend, diff=None, steps=None,
                  suggestions=None, choices=None, thinking=None):
        """对话历史持久化：<spec 根>/chat.jsonl 逐行追加（失败不阻塞）。"""
        root = self._spec_root()
        if not root or not os.path.isdir(root):
            return
        path = os.path.join(root, "chat.jsonl")
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "backend": backend, "user": message, "assistant": reply}
        if diff:
            rec["diff"] = diff
        if steps:
            rec["steps"] = steps[-8:]
        if thinking:
            # 流式过程留档：刷新页面后仍可展开查看（限 4000 字符）
            rec["thinking"] = str(thinking)[-4000:]
        if suggestions:
            rec["suggestions"] = suggestions[:4]
        if choices:
            rec["choices"] = choices[:4]
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass

    @staticmethod
    def _format_context_block(context):
        if not isinstance(context, dict) or not context:
            return ""
        parts = []
        idx = context.get("scene_index")
        if isinstance(idx, int) and not isinstance(idx, bool) and idx >= 0:
            parts.append(f"- 当前选中镜头：第 {idx + 1} 镜（spec.scenes[{idx}]）")
        t = context.get("current_time")
        if isinstance(t, (int, float)) and not isinstance(t, bool) and t >= 0:
            parts.append(f"- 当前播放头位置：{t:.2f}s")
        cap = context.get("selected_caption_idx")
        if isinstance(cap, int) and not isinstance(cap, bool) and cap >= 0:
            parts.append(f"- 当前选中字幕段：第 {cap + 1} 段（captions.segments[{cap}]）")
        box = context.get("draw_bounds")
        if isinstance(box, (list, tuple)) and len(box) == 4:
            parts.append(
                f"- 用户在预览画面圈选了归一化区域（左上→右下比例）："
                f"x={box[0]:.0%}~{box[2]:.0%}, y={box[1]:.0%}~{box[3]:.0%}")
        if not parts:
            return ""
        return "\n【当前界面焦点上下文（代词如「这里/这镜」默认指此位置）】\n" + "\n".join(parts) + "\n"

    def _agent_chat_body(self, message, probe, context=None):
        """agent prompt 构造（路径/skill 工作流/叙事纪律/历史）。"""
        spec_path = self.spec_path or ""
        root = self._spec_root()
        history = self._chat_history_tail()
        hist_txt = "\n".join(
            f"[{r.get('backend', '?')}] 用户: {str(r.get('user', ''))[:120]}"
            f"\n助手: {str(r.get('assistant', ''))[:200]}"
            for r in history) or "（无）"
        # 品牌规则注入（HF brand kit 的 Do's and Don'ts prose）：默认
        # 品牌存在时读其 rules 注入 agent 上下文。
        brand_rules = ""
        try:
            broot = os.path.expanduser(os.environ.get(
                "XMEDIA_BRAND_DIR", "~/.xmedia/brands"))
            pin = os.path.join(broot, ".default")
            if os.path.isfile(pin):
                bname = open(pin, encoding="utf-8").read().strip()
                bfile = os.path.join(broot, bname + ".json")
                if os.path.isfile(bfile):
                    brand = json.load(open(bfile, encoding="utf-8"))
                    rules = brand.get("rules") or {}
                    dos = rules.get("dos") or []
                    donts = rules.get("donts") or []
                    vdict = brand.get("voice") if isinstance(brand.get("voice"), dict) else {}
                    bdesc = brand.get("description") or ""
                    cfs = brand.get("context_files") or []
                    if dos or donts or vdict or bdesc or cfs:
                        brand_rules = (
                            "\n【品牌规则（brand kit，必须遵守）】\n"
                            + (f"- 品牌描述：{bdesc}\n" if bdesc else "")
                            + (f"- 表达语调：{vdict.get('tone')}\n" if vdict.get("tone") else "")
                            + (f"- 推荐口号/用词：{'、'.join(vdict.get('say') or [])}\n" if vdict.get("say") else "")
                            + (f"- 禁止表达：{'、'.join(vdict.get('never_say') or [])}\n" if vdict.get("never_say") else "")
                            + ("".join(f"- 应该：{d}\n" for d in dos))
                            + ("".join(f"- 禁止：{d}\n" for d in donts))
                            + ("".join(f"- 参考文档[{c.get('name')}]: {c.get('excerpt', '')[:200]}\n" for c in cfs[:3])))
        except (OSError, json.JSONDecodeError, ValueError):
            pass
        # 叙事纪律注入：spec.storyboard.direction 存在时（HF Storyboard
        # 工作流的方向块），agent 逐帧编辑必须遵守这些规则。
        sb = (self.current_spec or {}).get("storyboard") or {}
        discipline = ""
        direction = sb.get("direction") or {}
        if direction:
            # breather 可能来自 LLM，为 null / 字符串；与 validate.py 一致做容错
            try:
                _breather_idx = int(direction.get("breather")) \
                    if direction.get("breather") is not None else None
            except (TypeError, ValueError):
                _breather_idx = None
            two = direction.get("two_color") or {}
            discipline = (
                "\n【叙事纪律（storyboard 方向块，逐帧编辑必须遵守）】\n"
                f"- Arc: {sb.get('arc', '')} · message: "
                f"{sb.get('message', '')[:80]}\n"
                + (f"- 两色纪律: ground {two.get('ground', '')} / ink "
                   f"{two.get('ink', '')}——强调只允许反转/放大/密度，"
                   "永不引入第三色\n" if two else "")
                + (f"- breather: 第 {_breather_idx + 1} 帧"
                   "是刻意更静的节拍，不要过度动画\n"
                   if _breather_idx is not None else "")
                + (f"- 负面清单（禁止）: "
                   f"{('、'.join(direction.get('banned', [])))}\n"
                   if direction.get("banned") else ""))
        # HF chatSystemPrompt 的编排规则移植（chatRules.mjs 对齐）：
        # plan/edit 分流 / 文件白名单 / 历史感知 / gate 循环 / 时长联动 /
        # 回复风格——语义照搬，命令换 xmedia 对应物。
        runs = self._load_runs()
        hist_note = ""
        for r in reversed(runs):
            if r.get("backend") in ("claude", "codebuddy", "agent"):
                hist_note = (f"- 历史感知：项目在 {r.get('ts', '')} 之后有人（非 "
                             "agent）改过的话，在那些改动之上继续，永不撤销"
                             "人的修改\n")
                break
        ctx_block = self._format_context_block(context)
        presets_hint = ""
        try:
            import compose
            presets = compose._design_presets()
            if presets:
                presets_hint = "\n【可用设计预设（spec.design 可填预设名）】" + "、".join(
                    f"{k}({(v.get('description') or '').split('：')[0]})"
                    for k, v in sorted(presets.items()))
        except Exception:
            pass
        media_hint = ""
        media_files = self._scan_media_files(root)
        if media_files:
            media_hint = "\n【项目可用本地素材】" + "、".join(media_files[:20])
        return (
            "你在 xmedia-kit Studio 的 agent 模式里，与用户一起编辑这个"
            "文件夹里的视频项目。像终端里的编码 agent 一样读用户消息。\n"
            "【消息分流】要求计划/大纲/头脑风暴/解释、或提出问题的消息——"
            "只用文字回答（被要求时给一份平实的计划），不改任何文件、不跑"
            "任何会写文件的命令，可以提议继续执行。消息要求做或改什么、或"
            "在计划后说继续——才动手改文件。\n"
            "【文件白名单】只编辑 spec.json 与 contract.html（以及你自己"
            "创建的临时文件）；chat.jsonl / project.json / __thumbs__/ 是"
            "应用自己的，读可以、永不删除或改动。\n"
            f"{hist_note}"
            "【历史感知】改一个已存在的项目前，看 project.json 的 runs："
            "你上一次编辑之后由人或其他 agent 做的改动，要在那些改动之上"
            "继续，永不撤销它们。\n"
            f"【gate 循环】每次改动 spec 后：python3 {TOOLS_DIR}/"
            "validate.py "
            f"{spec_path} 修到 0 errors → 用分镜真实帧（/api/sb-frames 或 "
            "xmedia.py render 抽帧）看被改的瞬间，回复前自己看帧——"
            "「看起来顺」不是验证，用数字与帧说话。\n"
            "【时长联动】视频总长 = 所有场景 duration 之和（compose 自动"
            "排 data-start）：新增/删除/加长/缩短场景时，确认后续场景"
            "时长与总长衔接，视频永不留空白尾巴、永不切掉一镜。\n"
            "【回复风格】一两句平实的话，说屏幕上改了什么。名字用它们"
            "显示的样子（「第一镜的大标题」），不用 id/文件名/mount 这类"
            "词，除非用户先用了。从不声称没验证的东西。\n"
            f"【路径】spec: {spec_path} · 目录: {root} · 仓库: {ROOT_DIR}"
            f"\n- schema 文档: {ROOT_DIR}/docs/COMPOSE.md（改 spec 前"
            "先读它的 schema 段）\n"
            f"- 【skill 工作流】大改动（新项目/多场景结构）先读 "
            f"{ROOT_DIR}/skills/launch/SKILL.md 按其 Order 执行；技能"
            "清单里没有的技能，看 skills/ 目录下有没有对应的 SKILL.md\n"
            f"{presets_hint}{media_hint}{brand_rules}{discipline}{ctx_block}\n"
            f"最近对话（供参考）：\n{hist_txt}\n\n用户请求：{message}\n")

    def _spec_diff_summary(self, before_scenes, after_scenes):
        """agent 前后场景 diff 摘要（改动明细卡）。"""
        out = []
        if len(before_scenes) != len(after_scenes):
            out.append(f"场景数 {len(before_scenes)} → {len(after_scenes)}")
        for i, (b, a) in enumerate(zip(before_scenes, after_scenes)):
            for k in ("text", "subtitle", "duration", "bg", "type"):
                bv, av = (b or {}).get(k), (a or {}).get(k)
                if bv != av:
                    sb_ = str(bv)[:24] if bv is not None else "—"
                    sa_ = str(av)[:24] if av is not None else "—"
                    out.append(f"镜{i+1}.{k}: {sb_} → {sa_}")
        return out[:10]

    def _start_agent_chat(self, message, context=None):
        """agent chat job 化：已配置 API 模型时优先由 API 模型驱动；否则驱动本地 CLI。"""
        llm_cfg = self._effective_llm_config()
        if llm_cfg.get("configured"):
            model_name = llm_cfg.get("model") or "API"
            with self._lock:
                job_id = self.agent_chat_seq
                self.agent_chat_seq += 1
                job = {"id": job_id, "message": message, "agent": model_name,
                       "running": True, "tail": f"正在调用 {model_name} 生成方案与画面…",
                       "reply": "",
                       "steps": [
                           {"kind": "think", "label": f"接入 {model_name}", "status": "done"},
                           {"kind": "edit", "label": "构思分镜与自由 HTML 排版", "status": "running"}
                       ],
                       "spec_updated": False, "error": None, "done": False,
                       "cancelled": False, "proc": None, "diff": [],
                       "thinking": "", "started_at": time.time(),
                       "spec_dir": self.spec_dir}
                self.agent_jobs[job_id] = job
            th = threading.Thread(
                target=self._llm_agent_chat_thread,
                args=(job, message, model_name, context),
                daemon=True)
            th.start()
            return {"job": job_id, "agent": model_name}
        probe = self._agent_probe()
        if not probe["cli"]:
            return {"job": None, "agent": "none", "mode": "help",
                    "reply": "本机未检测到可用的智能体 CLI（claude / codebuddy / codex）。\n"
                             "接入方式三选一：\n"
                             "1. 点击对话框右上角「⚙ API 设置」配置兼容大模型接口即刻使用\n"
                             "2. 安装 Claude Code / CodeBuddy / Codex CLI 后重启 Studio\n"
                             "3. 切回「规则引擎」使用内置快捷指令与上下文改镜"}
        with self._lock:
            job_id = self.agent_chat_seq
            self.agent_chat_seq += 1
            spec_path = self.spec_path or ""
            before_scenes = copy.deepcopy(
                (self.current_spec or {}).get("scenes") or [])
            job = {"id": job_id, "message": message, "agent": probe["cli"],
                   "running": True, "tail": "正在启动本地智能体…", "reply": "",
                   "steps": [{"kind": "think", "label": f"启动 {probe['cli']}",
                              "status": "running"}],
                   "spec_updated": False, "error": None, "done": False,
                   "cancelled": False, "proc": None, "diff": [],
                   "thinking": "", "started_at": time.time(),
                   "spec_dir": self.spec_dir}
            self.agent_jobs[job_id] = job
        th = threading.Thread(
            target=self._agent_chat_thread,
            args=(job, message, probe, spec_path, before_scenes, context),
            daemon=True)
        th.start()
        return {"job": job_id, "agent": probe["cli"]}

    def _llm_agent_chat_thread(self, job, message, model_name, context=None):
        """后台线程调用已配置的 OpenAI 兼容 API 模型（如 DeepSeek）完成多步创作、TTS 合成与热重组。"""
        import agent

        def _cancelled():
            return bool(job.get("cancelled"))

        def _on_step(step_idx, label, status):
            with self._lock:
                steps = job["steps"]
                while len(steps) <= step_idx:
                    steps.append({"kind": "edit", "label": label, "status": "running"})
                steps[step_idx] = {
                    "kind": "edit" if step_idx in (1, 2) else "check",
                    "label": label,
                    "status": status,
                }
                job["tail"] = label + ("…" if status == "running" else "")

        try:
            # 流式决策过程: LLM 增量实时写入 tail，前端 650ms 轮询即见
            stream_buf = []

            def on_phase(piece):
                stream_buf.append(str(piece))
                with self._lock:
                    job["tail"] = ("…" + "".join(stream_buf))[-260:]
                    # 保留完整流式过程（截断尾部 8000 字符），任务结束后可展开查看
                    job["thinking"] = "".join(stream_buf)[-8000:]

            out = self._run_agent(message, context=context, on_step=_on_step,
                                  on_phase=on_phase,
                                  should_cancel=_cancelled)
            has_spec = "spec" in out
            tts_note = ""
            if (has_spec and out.get("mode") == "llm-multistep"
                    and not _cancelled()):
                scenes = (self.current_spec or {}).get("scenes") or []
                if any(isinstance(s.get("narration"), str) and not s["narration"].lower().endswith((".wav", ".mp3", ".m4a")) for s in scenes):
                    _on_step(3, "合成自然人声旁白 (Edge-TTS) 并对齐时长", "running")
                    try:
                        tts_res = self._run_tts()
                        self._compose()
                        _on_step(3, "已合成自然人声旁白并对齐时间轴", "done")
                        if tts_res and tts_res.get("generated"):
                            tts_note = f"（已自动合成 {tts_res['generated']} 段自然人声旁白并拟合时长）"
                    except Exception:
                        _on_step(3, "旁白合成跳过，已保留文字字幕与默认节奏", "done")

            with self._lock:
                if job.get("cancelled"):
                    for st in job["steps"]:
                        st["status"] = "done"
                    job["steps"].append({"kind": "stop", "label": "已手动中止", "status": "done"})
                    job["reply"] = "已取消本轮智能体执行。"
                    job["error"] = "cancelled"
                    return
                for st in job["steps"]:
                    st["status"] = "done"
                if has_spec:
                    job["steps"].append({"kind": "check", "label": "校验 spec 并热重组预览", "status": "done"})
                job["spec_updated"] = has_spec
                job["diff"] = out.get("diff") or []
                job["reply"] = (out.get("reply") or "已完成") + tts_note
                job["error"] = out.get("error")
                job["tail"] = job["reply"][:120]
            self._chat_log(message, job["reply"], model_name,
                           thinking=job.get("thinking"))
        except agent.AgentCancelled:
            with self._lock:
                for st in job["steps"]:
                    st["status"] = "done"
                job["steps"].append({"kind": "stop", "label": "已手动中止",
                                     "status": "done"})
                job["reply"] = "已取消本轮智能体执行。"
                job["error"] = "cancelled"
                job["tail"] = job["reply"]
        except Exception as e:
            with self._lock:
                for st in job["steps"]:
                    st["status"] = "done"
                if job.get("cancelled"):
                    job["steps"].append({"kind": "stop", "label": "已手动中止",
                                         "status": "done"})
                    job["reply"] = "已取消本轮智能体执行。"
                    job["error"] = "cancelled"
                else:
                    job["reply"] = f"调用 {model_name} 失败：{e}"
                    job["error"] = str(e)
                job["tail"] = job["reply"][:120]
        finally:
            with self._lock:
                job["running"] = False
                job["done"] = True

    def _cancel_agent_chat(self, job_id):
        with self._lock:
            job = self.agent_jobs.get(job_id)
            if job is None:
                raise RuntimeError("无此智能体任务")
            job["cancelled"] = True
            proc = job.get("proc")
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        return {"cancelled": True, "id": job_id}

    @staticmethod
    def _classify_tool_step(name):
        low = str(name or "").lower()
        if any(k in low for k in ("read", "glob", "grep", "ls", "list", "view")):
            return "read", f"读取/检索 ({name})"
        if any(k in low for k in ("write", "edit", "replace", "patch")):
            return "edit", f"编辑项目文件 ({name})"
        if any(k in low for k in ("bash", "shell", "cmd", "run", "exec")):
            return "check", f"执行命令与校验 ({name})"
        return "tool", f"调用工具 {name}"

    def _agent_chat_thread(self, job, message, probe, spec_path,
                           before_scenes, context=None):
        cli = probe["cli"]
        root = self._spec_root()
        prompt = self._agent_chat_body(message, probe, context=context)
        spec_mtime_before = (os.path.getmtime(spec_path)
                             if spec_path and os.path.exists(spec_path)
                             else 0)
        self._record_run(message, cli)   # agent 改文件前压快照
        proc = None
        parsed = False
        raw_lines = []
        texts = []
        tool_steps = []
        is_error = False
        import selectors
        sel = None
        try:
            proc = subprocess.Popen(
                probe["cmd"] + [prompt], stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, cwd=root or ".")
            with self._lock:
                job["proc"] = proc
                if job.get("cancelled"):
                    proc.terminate()
            sel = selectors.DefaultSelector()
            sel.register(proc.stdout, selectors.EVENT_READ)
            deadline = time.time() + self.AGENT_CHAT_TIMEOUT_S
            last_out_at = time.time()
            while True:
                with self._lock:
                    if job.get("cancelled"):
                        if proc.poll() is None:
                            proc.terminate()
                        break
                if time.time() > deadline:
                    proc.kill()
                    with self._lock:
                        job["error"] = "timeout"
                        job["reply"] = f"智能体运行超时（{self.AGENT_CHAT_TIMEOUT_S}s）"
                    self._chat_log(message, job["reply"], cli,
                                   thinking=job.get("thinking"))
                    return
                events = sel.select(timeout=0.5)
                eof = False
                for key, _ in events:
                    line = key.fileobj.readline()
                    if line == "":
                        eof = True
                        break
                    last_out_at = time.time()
                    line = line.strip()
                    if not line:
                        continue
                    raw_lines.append(line[:240])
                    with self._lock:
                        job["thinking"] = "\n".join(raw_lines)[-8000:]
                    obj = None
                    try:
                        obj = json.loads(line)
                    except (json.JSONDecodeError, ValueError):
                        with self._lock:
                            job["tail"] = "\n".join(raw_lines[-6:])
                        continue
                    etype = obj.get("type")
                    if etype == "assistant":
                        msg_obj = obj.get("message") or {}
                        for c in (msg_obj.get("content") or []):
                            ctype = c.get("type")
                            if ctype == "text" and c.get("text"):
                                texts.append(c["text"])
                                with self._lock:
                                    for st in job["steps"]:
                                        st["status"] = "done"
                                    job["tail"] = c["text"][:300]
                            elif ctype == "tool_use":
                                tname = c.get("name", "?")
                                kind, label = self._classify_tool_step(tname)
                                tool_steps.append(label)
                                with self._lock:
                                    for st in job["steps"]:
                                        st["status"] = "done"
                                    job["steps"].append(
                                        {"kind": kind, "label": label,
                                         "status": "running"})
                                    job["tail"] = label
                    elif etype == "result":
                        if obj.get("result"):
                            texts.append(str(obj.get("result") or ""))
                        is_error = bool(obj.get("is_error"))
                        parsed = True
                if eof or proc.poll() is not None:
                    break
                # 兜底：若已收到文本或结果事件且超过 40s 再无任何输出，视作结束
                if (texts or parsed) and time.time() - last_out_at >= 40:
                    proc.kill()
                    break
            proc.wait()
            with self._lock:
                was_cancelled = bool(job.get("cancelled"))
            if was_cancelled:
                with self._lock:
                    for st in job["steps"]:
                        st["status"] = "done"
                    job["steps"].append({"kind": "stop", "label": "已手动中止",
                                         "status": "done"})
                    job["reply"] = "已取消本轮智能体执行。"
                    job["error"] = "cancelled"
                self._chat_log(message, "已取消本轮智能体执行。", cli,
                               thinking=job.get("thinking"))
                return
            reply = (texts[-1] if texts else "").strip() or (
                "\n".join(tool_steps[-3:]) or "（智能体无文本输出）")
            spec_changed = (bool(spec_path) and os.path.exists(spec_path) and
                            os.path.getmtime(spec_path) > spec_mtime_before)
            # CLI 启动/登录失败且 LLM 已配置（⚙ API / 环境变量）→ 自动
            # 回退到规则引擎 + 已配置的大模型，而不是把错误甩给用户。
            cli_broken = ((proc.returncode != 0 and not parsed) or is_error or
                          bool(re.search(r"not logged in|please run /login|"
                                         r"authentication required",
                                         reply, re.I)))
            if cli_broken and self._effective_llm_config().get("configured"):
                rule_out = self._run_agent(message)
                with self._lock:
                    job["spec_updated"] = "spec" in rule_out
                    job["reply"] = (
                        f"（{cli} 启动失败：{str(reply)[:80]}——"
                        "已回退到规则引擎 + 已配置的大模型）\n"
                        + str(rule_out.get("reply", "")))[:2000]
                    job["diff"] = self._spec_diff_summary(
                        before_scenes,
                        (self.current_spec or {}).get("scenes") or [])
                    job["error"] = None
                self._chat_log(message, job["reply"], cli + "+fallback",
                               thinking=job.get("thinking"))
                return
            if proc.returncode != 0 and not parsed:
                err_tail = "\n".join(raw_lines[-8:]) or reply
                with self._lock:
                    job["spec_updated"] = spec_changed
                    job["reply"] = err_tail[-800:] or "智能体非零退出"
                    job["error"] = f"exit {proc.returncode}"
                self._chat_log(message, job["reply"], cli,
                               thinking=job.get("thinking"))
                return
            diff = []
            if spec_changed:
                with self._lock:
                    self.current_spec = self._load_spec()
                    self._compose()
                    diff = self._spec_diff_summary(
                        before_scenes,
                        (self.current_spec or {}).get("scenes") or [])
            with self._lock:
                for st in job["steps"]:
                    st["status"] = "done"
                job["spec_updated"] = spec_changed
                if is_error:
                    job["error"] = ("智能体上报错误（常见为 CLI 配置的模型不可用："
                                    "请检查模型或登录态）")
                job["reply"] = reply[-2000:] or "（智能体无输出）"
                job["diff"] = diff
            self._chat_log(message, job["reply"], cli, diff=diff,
                           thinking=job.get("thinking"),
                           steps=job.get("steps"))
        except Exception as e:
            with self._lock:
                job["error"] = str(e)
                job["reply"] = f"智能体执行异常：{e}"
            self._chat_log(message, job["reply"], cli,
                           thinking=job.get("thinking"))
        finally:
            if sel is not None:
                try:
                    sel.close()
                except Exception:
                    pass
            with self._lock:
                job["proc"] = None
                job["running"] = False
                job["done"] = True
                for st in job["steps"]:
                    st["status"] = "done"

    def _active_agent_job(self):
        """当前项目仍在运行的智能体任务：页面刷新后据此接回轮询。"""
        root = os.path.realpath(self.spec_dir) if self.spec_dir else ""
        with self._lock:
            for job_id in sorted(self.agent_jobs):
                job = self.agent_jobs[job_id]
                if not job.get("running"):
                    continue
                jroot = job.get("spec_dir")
                if root and jroot and os.path.realpath(jroot) != root:
                    continue
                return {"job": job_id, "agent": job.get("agent"),
                        "started_at": job.get("started_at") or time.time()}
        return {"job": None}

    def _agent_chat_status(self, job_id):
        with self._lock:
            job = self.agent_jobs.get(job_id)
            if job is None:
                raise RuntimeError("无此智能体任务")
            return {"running": bool(job.get("running", False)),
                    "done": bool(job.get("done", False)),
                    "cancelled": bool(job.get("cancelled", False)),
                    "started_at": job.get("started_at"),
                    "agent": job.get("agent"),
                    "tail": job.get("tail", ""),
                    "steps": list(job.get("steps") or []),
                    "thinking": job.get("thinking", ""),
                    "reply": job.get("reply", ""),
                    "spec_updated": bool(job.get("spec_updated", False)),
                    "diff": list(job.get("diff") or []),
                    "error": job.get("error")}


def make_handler(server_ref):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False))

        def log_message(self, *args):
            pass

        def _do_get_impl(self):
            path = urllib.parse.urlparse(self.path).path
            srv = server_ref
            if path == "/":
                # Home 模式（--home 启动）= 项目管理页（稳定启动器）；
                # 直接指定契约页启动 = 编辑视图（旧行为兼容）。
                # 已有项目时根路径直接进最近编辑的项目，不再停在项目管理页
                # （管理/向导仍可从 /home 或左栏「项目」面板进入）。
                if srv.home_mode or not srv.contract_path:
                    projects = srv._projects_list()
                    if srv.home_mode and projects:
                        latest = max(projects,
                                     key=lambda p: p.get("updated") or "")
                        self.send_response(302)
                        self.send_header(
                            "Location", "/project/" +
                            urllib.parse.quote(latest["name"]))
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    else:
                        self._send(200, home_html(projects),
                                   "text/html; charset=utf-8")
                else:
                    self._send(200, studio_ui(), "text/html; charset=utf-8")
            elif path == "/home":
                # 双模式通用的项目列表页：编辑器顶栏「‹ Home」的落点——
                # contract 模式下 "/" 是编辑器本身，面包屑需要独立路由。
                self._send(200, home_html(srv._projects_list()),
                           "text/html; charset=utf-8")
            elif path.startswith("/project/"):
                name = urllib.parse.unquote(
                    path[len("/project/"):]).strip("/")
                try:
                    srv.open_project(name)
                except RuntimeError as e:
                    self._send(404, str(e), "text/plain")
                    return
                self._send(200, studio_ui(), "text/html; charset=utf-8")
            elif path == "/api/templates":
                import compose
                registry = compose.load_custom_templates(
                    srv._spec_root())
                items = []
                for d in sorted(registry.values(),
                                key=lambda x: x.get("name", "")):
                    sample = dict(d.get("defaults") or {})
                    for s in (d.get("slots") or []):
                        sample.setdefault(s, s.replace("_", " ").title())
                    inner, css = compose.render_custom_template(d, sample, 0)
                    items.append({
                        "name": d.get("name", ""),
                        "description": d.get("description", ""),
                        "slots": d.get("slots", []),
                        "preview_html": inner,
                        "preview_css": css,
                    })
                items.insert(0, dict(BUILTIN_LOTTIE_TEMPLATE))
                self._json({"templates": items})
            elif path == "/api/digital-human/catalog":
                self._json(srv._digital_human_catalog())
            elif path.startswith("/api/digital-human/avatar/"):
                avatar_id = urllib.parse.unquote(
                    path[len("/api/digital-human/avatar/"):])
                data, ctype = srv._digital_human_avatar(avatar_id)
                self._send(200, data, ctype)
            elif path.startswith("/api/digital-human/jobs/"):
                job_id = urllib.parse.unquote(
                    path[len("/api/digital-human/jobs/"):])
                self._json(srv._digital_human_status(int(job_id)))
            elif path == "/api/brands":
                self._json(srv._brands_list())
            elif path.startswith("/api/brand-shot/"):
                # 品牌网页截图 / 多区域 product_surfaces
                nm = urllib.parse.unquote(path[len("/api/brand-shot/"):])
                if not re.fullmatch(r"[\w.\-]+", nm or ""):
                    self._send(404, "not found", "text/plain")
                    return
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                broot = os.path.realpath(srv._brands_dir())
                shots_root = os.path.realpath(os.path.join(broot, "shots"))
                req_file = (q.get("file") or [""])[0].strip()
                if req_file:
                    target = os.path.realpath(os.path.join(broot, req_file))
                    if not (target.startswith(shots_root + os.sep) and os.path.isfile(target)):
                        self._send(404, "not found", "text/plain")
                        return
                else:
                    target = os.path.join(shots_root, nm + "-home.jpg")
                    if not os.path.isfile(target):
                        jpath = os.path.join(broot, nm + ".json")
                        if os.path.isfile(jpath):
                            try:
                                sh = str(json.load(open(jpath, encoding="utf-8")).get("screenshot") or "")
                                if sh:
                                    cand = os.path.realpath(os.path.join(broot, sh))
                                    if cand.startswith(shots_root + os.sep):
                                        target = cand
                            except Exception:
                                pass
                if not os.path.isfile(target):
                    self._send(404, "not found", "text/plain")
                    return
                ext = os.path.splitext(target)[1].lower()
                ctype = {".png": "image/png", ".webp": "image/webp"}.get(ext, "image/jpeg")
                with open(target, "rb") as fh:
                    self._send(200, fh.read(), ctype)
            elif path.startswith("/api/brand-file/"):
                nm = urllib.parse.unquote(path[len("/api/brand-file/"):])
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                rel = (q.get("path") or [""])[0].strip()
                raw_mode = (q.get("raw") or [""])[0] == "1"
                broot, _stem = srv._resolve_brand_stem(nm)
                fp = os.path.realpath(os.path.join(broot, rel))
                if not (rel and fp.startswith(broot + os.sep) and os.path.isfile(fp)):
                    self._send(404, "not found", "text/plain")
                    return
                ext = os.path.splitext(fp)[1].lower()
                if raw_mode:
                    mime = {
                        ".woff2": "font/woff2", ".woff": "font/woff",
                        ".ttf": "font/ttf", ".otf": "font/otf",
                        ".mp3": "audio/mpeg", ".wav": "audio/wav",
                        ".m4a": "audio/mp4", ".aac": "audio/aac",
                        ".ogg": "audio/ogg", ".pdf": "application/pdf",
                    }.get(ext, "application/octet-stream")
                    with open(fp, "rb") as fh:
                        self._send(200, fh.read(), mime)
                    return
                txt_src = fp + ".txt" if (ext == ".pdf" and os.path.isfile(fp + ".txt")) else fp
                with open(txt_src, "r", encoding="utf-8", errors="replace") as fh:
                    self._json({"ok": True, "path": rel, "text": fh.read(40_000)})
            elif path.startswith("/api/brand-logo/"):
                self._serve_brand_logo(path[len("/api/brand-logo/"):])
            elif path.startswith("/api/project-thumb/"):
                # Home 项目卡缩略图（HF Home 卡片的项目截图同款）：
                # 分镜帧产物（__thumbs__/sb/）直读，无则 404（前端
                # 色块兜底）。s1 优先（首镜中点可能抽到入场半透明态）。
                nm = path[len("/api/project-thumb/"):]
                if not re.fullmatch(r"[\w\-]+", nm or ""):
                    self._send(404, "not found", "text/plain")
                    return
                for f in ("s1.jpg", "s0.jpg"):
                    jpg = os.path.join(srv._projects_root(), nm,
                                       "__thumbs__", "sb", f)
                    if os.path.isfile(jpg):
                        with open(jpg, "rb") as fh:
                            self._send(200, fh.read(), "image/jpeg")
                        return
                # 无分镜帧产物（html_bake 未跑）→ 透明占位，前端色块兜底
                self._send(200, _TRANSPARENT_PNG, "image/png")
            elif path.startswith("/api/arc-preview/"):
                arc = path[len("/api/arc-preview/"):]
                if not re.fullmatch(r"[\w\-]+", arc or ""):
                    self._send(404, "not found", "text/plain")
                    return
                jpg = os.path.expanduser(
                    f"~/.xmedia/arc-previews/{arc}.jpg")
                if not os.path.isfile(jpg):
                    # 无预览产物 → 透明占位（Arc 卡自带渐变条兜底）
                    self._send(200, _TRANSPARENT_PNG, "image/png")
                    return
                with open(jpg, "rb") as f:
                    self._send(200, f.read(), "image/jpeg")
            elif path == "/api/agent/chat/status":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(
                    self.path).query)
                self._json(srv._agent_chat_status(
                    int((q.get("id") or ["0"])[0])))
            elif path == "/api/agent/chat/active":
                self._json(srv._active_agent_job())
            elif path == "/api/agent/history":
                self._json({"history": srv._chat_history_tail(limit=40)})
            elif path == "/api/agent/config":
                cfg = srv._effective_llm_config()
                self._json({"endpoint": cfg["endpoint"],
                            "model": cfg["model"],
                            "configured": cfg["configured"]})
            elif path == "/api/projects":
                self._json({"projects": srv._projects_list()})
            elif path == "/api/state":
                import validate
                with srv._lock:
                    cur_html = srv.current_html
                    cur_spec = copy.deepcopy(srv.current_spec)
                    cur_spec_path = srv.spec_path
                    ref_video = srv.ref_video
                    last_import_dir = srv.last_import_dir
                    spec_root = srv._spec_root()
                    runs = srv._load_runs()
                    can_undo = bool(srv._undo_spec)
                    undo_label = srv._undo_label
                findings, errors, _, _ = validate.validate(
                    cur_html, spec=cur_spec)
                scenes = parse_scenes(cur_html)
                audios = parse_audio_tracks(cur_html)
                total = parse_total(cur_html, scenes)
                w, h = srv._dims(cur_spec or {})
                llm_cfg = srv._effective_llm_config()
                presets = []
                try:
                    import compose
                    for k, v in sorted(compose._design_presets().items()):
                        c = v.get("colors") or {}
                        presets.append({
                            "name": k,
                            "description": v.get("description", ""),
                            "bg": c.get("bg_primary", ""),
                            "ink": c.get("text_primary", ""),
                            "accent": c.get("accent", ""),
                        })
                except Exception:
                    pass
                media_files = srv._scan_media_files(spec_root)
                project_files = srv._scan_project_files(spec_root)
                self._json({"spec": cur_spec,
                            "spec_path": cur_spec_path,
                            "duration": total, "scenes": scenes,
                            "audios": audios,
                            "width": w, "height": h,
                            "errors": errors,
                            "presets": presets,
                            "media_files": media_files,
                            "project_files": project_files,
                            "agent": {"llm": llm_cfg["configured"],
                                      "llm_model": llm_cfg["model"],
                                      "llm_endpoint": llm_cfg["endpoint"],
                                      "mcp": True,
                                      "cli": srv._agent_probe()["cli"]},
                            "ref_video": (EXTERNAL_ASSET_PREFIX +
                                          ref_video)
                                          if ref_video else None,
                            "runs": [{"idx": i, "ts": r.get("ts", ""),
                                      "message": r.get("message", ""),
                                      "backend": r.get("backend", "")}
                                     for i, r in enumerate(runs)],
                            "import": {
                                "last_dir": last_import_dir,
                                "spec_dir": spec_root,
                                "upload_max_mb":
                                    MAX_UPLOAD_BYTES // (1024 * 1024),
                                "can_undo": can_undo,
                                "undo_label": undo_label},
                            "findings": [{"level": lv, "message": msg}
                                         for lv, msg in findings]})
            elif path == PREVIEW_MIX_URL:
                self._serve_mix()
            elif path == "/preview":
                with srv._lock:
                    mix_url = PREVIEW_MIX_URL if srv.preview_mix() else ""
                    cur_html = srv.current_html
                    ext_files = set(srv.external_files)
                self._send(200, inject(cur_html, for_http=True,
                                       mix_url=mix_url,
                                       external_files=ext_files),
                           "text/html; charset=utf-8")
            elif path == "/api/job/current":
                # 进行中的导出任务（expOpen 恢复进度显示用）：
                # job 还在跑 → {job: id}；无/已结束 → {job: None}。
                with srv._lock:
                    j = srv.job
                    if j and j.get("proc") and j["proc"].poll() is None:
                        self._json({"job": j["id"], "out": j.get("out", "")})
                    else:
                        self._json({"job": None})
            elif path == "/api/job":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                try:
                    self._json(srv._job_status(int(q["id"][0])))
                except (RuntimeError, KeyError, ValueError) as e:
                    self._json({"error": str(e)}, 400)
            elif path == "/api/sb-frames":
                self._json(srv._sb_frames())
            elif path.startswith("/api/sb-frame/"):
                self._serve_sb_frame(
                    path[len("/api/sb-frame/"):])
            elif path == "/api/thumbs":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(
                    self.path).query)
                raw = (q.get("path") or [""])[0]
                try:
                    n = max(1, min(24, int((q.get("n") or ["8"])[0])))
                    w = max(16, min(480, int((q.get("w") or ["120"])[0])))
                    h = max(16, min(480, int((q.get("h") or ["68"])[0])))
                    s0 = max(0.0, float((q.get("s") or ["0"])[0] or 0))
                    d0 = max(0.0, float((q.get("d") or ["0"])[0] or 0))
                    frames = srv.build_thumbs(raw, n=n, w=w, h=h,
                                              start=s0, dur=d0)
                    self._json({"ok": True, "frames": frames,
                                "count": len(frames)})
                except Exception as e:
                    self._json({"ok": False, "error": str(e), "frames": []}, 400)
            elif path == "/api/waveform":
                # 真实音频峰值（时间轴波形）。没有音轨返回 ok:true 且
                # peaks:null——这是"这条素材没声音"，不是错误，前端据此
                # 回退到示意波形并标注。
                q = urllib.parse.parse_qs(urllib.parse.urlparse(
                    self.path).query)
                raw = (q.get("path") or [""])[0]
                try:
                    n = max(8, min(400, int((q.get("n") or ["48"])[0])))
                    s0 = max(0.0, float((q.get("s") or ["0"])[0] or 0))
                    d0 = max(0.0, float((q.get("d") or ["0"])[0] or 0))
                    peaks = srv.build_waveform(raw, n=n, start=s0, dur=d0)
                    self._json({"ok": True, "peaks": peaks,
                                "count": len(peaks) if peaks else 0})
                except Exception as e:
                    self._json({"ok": False, "error": str(e), "peaks": None},
                               400)
            elif path.startswith(THUMBS_PREFIX):
                self._serve_thumb(path)
            else:
                self._serve_asset(path)

        def do_GET(self):
            """异常兜底：GET handler 抛错（如 html_bake 缺失的 sb-frames）
            回 400 JSON，而不是杀连接让前端静默失败——与 do_POST 的错误
            语义一致。若响应头已发出（流式路由已开始写），二次兜底只记
            不抛（连接此时只能关闭）。"""
            try:
                self._do_get_impl()
            except (RuntimeError, ValueError, OSError, KeyError) as e:
                try:
                    self._json({"error": str(e)}, 400)
                except Exception:
                    pass
            except Exception as e:
                # 同 do_POST：宿主注入 shim 的自定义异常也要回 JSON，
                # 避免连接断开让前端静默失败。
                try:
                    self._json({"error": "操作失败：" + str(e)}, 400)
                except Exception:
                    pass

        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            srv = server_ref
            try:
                length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                self._json({"error": "无效 Content-Length"}, 400)
                return
            if length < 0:
                self._json({"error": "无效 Content-Length"}, 400)
                return
            # 文件选择器走 multipart，不是 JSON——先于 JSON 解析单独处理。
            if path == "/api/import/upload":
                if length > MAX_UPLOAD_BYTES:
                    self._json({"error": "上传超过 512MB，请改用「本机目录路径」"
                                         "方式导入（零拷贝）"}, 400)
                    return
                try:
                    self._json(srv._save_uploads(
                        self.headers.get("Content-Type", ""),
                        self.rfile.read(length)))
                except (RuntimeError, OSError, ValueError) as e:
                    self._json({"error": str(e)}, 400)
                return
            if length > 10 * 1024 * 1024:
                self._json({"error": "请求体过大"}, 400)
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError as e:
                self._json({"error": f"JSON 解析失败：{e}"}, 400)
                return
            try:
                if path == "/api/recompose":
                    with srv._lock:
                        prev = srv.current_spec or {}
                        prev_scenes = len(prev.get("scenes") or [])
                        new_spec = body["spec"]
                        new_scenes = len((new_spec or {}).get("scenes") or [])
                        if new_scenes < prev_scenes:
                            # 删场景可撤销：先压快照，再写新 spec
                            srv._record_run("删除场景", "studio")
                        srv.current_spec = new_spec
                        srv._write_spec(new_spec)
                        result = srv._compose()
                        if new_scenes < prev_scenes:
                            result["gc"] = srv._gc_orphan_assets(
                                include_exports=(new_scenes == 0))
                            srv._set_run_gc_batch(
                                (result.get("gc") or {}).get("batch"))
                        self._json(result)
                elif path == "/api/reference/video":
                    self._json(srv._set_ref_video(
                        str(body.get("path") or "")))
                elif path == "/api/reference/video/clear":
                    srv.ref_video = None
                    self._json({"cleared": True})
                elif path == "/api/project/create":
                    self._json(srv._project_create(body))
                elif path == "/api/project/rename":
                    self._json(srv._project_rename(body))
                elif path == "/api/project/delete":
                    self._json(srv._project_delete(body))
                elif path == "/api/brand/delete":
                    self._json(srv._brand_delete(body))
                elif path == "/api/annotation/add":
                    import agent
                    strokes = body.get("strokes") or []
                    if not isinstance(strokes, list) or not strokes:
                        raise ValueError("strokes 必须是非空数组")
                    with srv._lock:
                        if not isinstance(srv.current_spec, dict):
                            raise RuntimeError("未绑定 spec 文件")
                        spec = srv.current_spec
                        spec["annotations"] = (spec.get("annotations") or []) + \
                            [s for s in strokes if isinstance(s, dict) and
                             isinstance(s.get("points"), list) and
                             len(s["points"]) >= 2]
                        agent.validate_spec(spec, srv._spec_root())
                        srv._write_spec(spec)
                        srv._compose()
                        self._json({"ok": True,
                                    "count": len(spec["annotations"])})
                elif path == "/api/annotation/clear":
                    import agent
                    with srv._lock:
                        if not isinstance(srv.current_spec, dict):
                            raise RuntimeError("未绑定 spec 文件")
                        spec = srv.current_spec
                        spec["annotations"] = []
                        agent.validate_spec(spec, srv._spec_root())
                        srv._write_spec(spec)
                        srv._compose()
                    self._json({"ok": True})
                elif path == "/api/reveal":
                    # 在 Finder 中定位导出产物（本地产品实用项）。
                    # realpath 前缀校验项目根（防 open -R 任意路径）。
                    import shutil
                    target = str(body.get("path") or "")
                    real = os.path.realpath(target)
                    root_real = os.path.realpath(srv._projects_root())
                    if not real.startswith(root_real + os.sep):
                        raise RuntimeError("路径不在项目目录内")
                    if not os.path.isfile(real):
                        raise RuntimeError("文件不存在")
                    subprocess.run(["open", "-R", real], timeout=15,
                                   check=False)
                    self._json({"ok": True})
                elif path == "/api/spec-save":
                    # 轻量 spec 保存（Comment/标注类元数据）：写回不重组
                    # ——评论不进契约页，重组是浪费。
                    import validate
                    srv.current_spec = body["spec"]
                    srv._write_spec(srv.current_spec)
                    findings, errors, _, _ = validate.validate(
                        srv.current_html, spec=srv.current_spec)
                    self._json({"ok": True, "errors": errors})
                elif path == "/api/tts":
                    srv.current_spec = body["spec"]
                    srv._write_spec(srv.current_spec)
                    proc = subprocess.run(
                        [sys.executable, os.path.join(TOOLS_DIR, "tts.py"),
                         srv.spec_path, "-o", srv.spec_path],
                        capture_output=True, text=True, timeout=600)
                    if proc.returncode != 0:
                        raise RuntimeError(proc.stderr[-400:] or "TTS 失败")
                    srv.current_spec = srv._load_spec()
                    generated = re.search(r"生成 (\d+)", proc.stdout)
                    self._json({"spec": srv.current_spec,
                                "generated": int(generated.group(1)) if
                                generated else 0})
                elif path == "/api/bake":
                    if srv.current_spec is None:
                        raise RuntimeError("未绑定 spec")
                    self._json({"job": srv._start_bake({
                        "quality": body.get("quality"),
                        "fmt": body.get("fmt"),
                        "fps": body.get("fps")})})
                elif path == "/api/bake/cancel":
                    self._json(srv._cancel_bake())
                elif path == "/api/project/undo":
                    self._json({"composed": srv._undo_run(
                        int(body.get("run", -1)))})
                elif path == "/api/assets/gc":
                    with srv._lock:
                        self._json(srv._gc_orphan_assets(
                            include_exports=bool(body.get("include_exports"))))
                elif path == "/api/asr":
                    import asr
                    media = os.path.expanduser(str(
                        body.get("path") or body.get("media") or ""))
                    if not media:
                        raise RuntimeError("缺少 path（音视频素材或 SRT 路径）")
                    res = asr.transcribe(
                        media, provider=body.get("provider") or "auto",
                        srt_path=body.get("srt") or None)
                    if body.get("apply"):
                        spec = copy.deepcopy(srv.current_spec or {})
                        spec.setdefault("captions", {})["enabled"] = True
                        spec["captions"]["segments"] = res["segments"]
                        res["composed"] = srv._apply_spec(spec)
                    self._json(res)
                elif path == "/api/import":
                    self._json(srv._run_import(body))
                elif path == "/api/web-scene":
                    self._json(srv._import_web_scene(body))
                elif path == "/api/import/undo":
                    self._json(srv._undo_import())
                elif path == "/api/digital-human/upload":
                    self._json(srv._digital_human_upload(body))
                elif path == "/api/digital-human/jobs":
                    self._json(srv._start_digital_human(body))
                elif path == "/api/digital-human/jobs/insert":
                    raw_id = body.get("id")
                    self._json(srv._insert_digital_human(
                        int(raw_id) if raw_id is not None else -1,
                        body.get("after_index")))
                elif path == "/api/brand/scan":
                    self._json(srv._brand_scan_api(body))
                elif path == "/api/brand/default":
                    self._json(srv._brand_default(body))
                elif path == "/api/brand/update":
                    self._json(srv._brand_update(body))
                elif path == "/api/brand/create-video":
                    self._json(srv._brand_create_video(body))
                elif path == "/api/agent":
                    ctx = body.get("context") if isinstance(
                        body.get("context"), dict) else None
                    self._json(srv._run_agent(
                        str(body.get("message") or ""), context=ctx))
                elif path == "/api/agent/chat":
                    ctx = body.get("context") if isinstance(
                        body.get("context"), dict) else None
                    self._json(srv._start_agent_chat(
                        str(body.get("message") or ""), context=ctx))
                elif path == "/api/agent/chat/cancel":
                    self._json(srv._cancel_agent_chat(
                        int(body.get("id") or 0)))
                elif path == "/api/agent/history/clear":
                    self._json(srv._clear_chat_history())
                elif path == "/api/agent/config":
                    ep = str(body.get("endpoint") or "").strip()
                    if ep and not ep.lower().startswith(("http://", "https://")):
                        raise ValueError("LLM 接口地址须以 http:// 或 https:// 开头")
                    api_key = str(body.get("api_key") or "").strip()
                    with srv._lock:
                        old = dict(srv._llm_config or {})
                        # Key 留空 = 保留现有 Key（前端承诺"留空保持不变"）
                        srv._llm_config = {
                            "endpoint": ep,
                            "api_key": api_key or str(old.get("api_key") or ""),
                            "model": str(body.get("model") or "").strip(),
                        }
                    # 持久化到用户目录（600 权限，仓库外），重启自动恢复
                    try:
                        cfg_path = os.path.expanduser("~/.xmedia/llm.json")
                        os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
                        if ep:
                            with open(cfg_path, "w", encoding="utf-8") as f:
                                json.dump(srv._llm_config, f, ensure_ascii=False)
                            os.chmod(cfg_path, 0o600)
                        elif os.path.isfile(cfg_path):
                            os.remove(cfg_path)   # 清空配置 = 清除持久化
                    except OSError:
                        pass
                    cfg = srv._effective_llm_config()
                    self._json({"ok": True, "configured": cfg["configured"],
                                "endpoint": cfg["endpoint"],
                                "model": cfg["model"]})
                else:
                    self._json({"error": "unknown endpoint"}, 404)
            except (RuntimeError, ValueError, OSError, KeyError) as e:
                self._json({"error": str(e)}, 400)
            except Exception as e:
                # 兜底：任何非预期异常（含宿主注入的删除/文件系统 shim
                # 抛出的自定义异常）都回 JSON 错误，绝不把连接直接断开。
                # 否则前端 api() 的 r.json() 拿到空响应 → 静默失败，
                # 表现为「点了删除/添加没反应」却无任何提示。堆栈打到
                # stderr（宿主 debug 日志可见），否则只剩一句 str(e)。
                traceback.print_exc()
                self._json({"error": "操作失败：" + str(e)}, 400)

        def _serve_mix(self):
            """单条预览混音：支持 Range，Safari 的 audio seek 依赖 206。"""
            data = server_ref.preview_mix()
            if not data:
                self._send(404, "preview mix unavailable", "text/plain")
                return
            status, chunk, content_range = 200, data, None
            rng = self.headers.get("Range", "")
            if rng.startswith("bytes="):
                m = re.match(r"(\d*)-(\d*)", rng[6:].split(",")[0].strip())
                if m:
                    start = int(m.group(1)) if m.group(1) else 0
                    end = int(m.group(2)) if m.group(2) else len(data) - 1
                    end = min(end, len(data) - 1)
                    if start <= end and start < len(data):
                        chunk = data[start:end + 1]
                        status = 206
                        content_range = f"bytes {start}-{end}/{len(data)}"
            self.send_response(status)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            if content_range:
                self.send_header("Content-Range", content_range)
            self.end_headers()
            try:
                self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _serve_sb_frame(self, idx):
            srv = server_ref
            idx_s = re.fullmatch(r"\d+", idx or "")
            if not idx_s:
                self._send(404, "not found", "text/plain")
                return
            jpg = os.path.join(srv._thumbs_dir(), "sb",
                                  f"s{idx}.jpg")
            if not os.path.isfile(jpg):
                self._send(404, "not found", "text/plain")
                return
            with open(jpg, "rb") as f:
                self._send(200, f.read(), "image/jpeg")

        def _serve_brand_logo(self, name):
            """品牌 logo 图片（详情页预览）。仅认 kit 名（防路径穿越），
            实际文件从 brand JSON 的 logo_image 解析且必须仍在品牌目录内。"""
            if not re.fullmatch(r"[\w\-]+", name or ""):
                self._send(404, "not found", "text/plain")
                return
            d = os.path.realpath(os.path.expanduser(os.environ.get(
                "XMEDIA_BRAND_DIR", "~/.xmedia/brands")))
            try:
                brand = json.load(open(os.path.join(d, name + ".json"),
                                       encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                self._send(404, "not found", "text/plain")
                return
            li = brand.get("logo_image") or ""
            if not li or li.startswith(("http://", "https://")):
                self._send(404, "no local logo", "text/plain")
                return
            img = os.path.realpath(os.path.join(d, li))
            if not img.startswith(d + os.sep) or not os.path.isfile(img):
                self._send(404, "not found", "text/plain")
                return
            ctype = "image/png" if img.endswith(".png") else (
                "image/jpeg" if img.endswith((".jpg", ".jpeg")) else (
                "image/svg+xml" if img.endswith(".svg") else (
                "image/webp" if img.endswith(".webp") else
                "application/octet-stream")))
            with open(img, "rb") as fh:
                self._send(200, fh.read(), ctype)

        def _serve_thumb(self, path):
            srv = server_ref
            rel = urllib.parse.unquote(path.lstrip("/"))
            # THUMBS_PREFIX 已带尾部斜杠；rel 形如 <hsh>/<i>.jpg
            rel = rel[len(THUMBS_PREFIX.lstrip("/")):]
            parts = rel.split("/")
            if len(parts) != 2:
                self._send(404, "not found", "text/plain")
                return
            hsh, fname = parts
            if not re.fullmatch(r"[0-9a-f]{16}", hsh) or \
               not re.fullmatch(r"\d+\.(jpg|png)", fname):
                self._send(404, "not found", "text/plain")
                return
            full = os.path.realpath(
                os.path.join(srv._thumbs_dir(), hsh, fname))
            base = os.path.realpath(srv._thumbs_dir())
            if full != os.path.join(base, hsh, fname) or \
               not full.startswith(base + os.sep) or not os.path.isfile(full):
                self._send(404, "not found", "text/plain")
                return
            with open(full, "rb") as f:
                self._send(200, f.read(), THUMB_EXTS.get(
                    os.path.splitext(full)[1].lower(), "image/jpeg"))

        def _serve_asset(self, path):
            srv = server_ref
            rel = urllib.parse.unquote(path.lstrip("/"))
            ext = os.path.splitext(rel)[1].lower()
            if ext not in FILE_EXTS:
                self._send(404, "not found", "text/plain")
                return
            media_prefix = EXTERNAL_ASSET_PREFIX.lstrip("/")
            root_prefix = ROOT_ASSET_PREFIX.lstrip("/")
            if rel.startswith(media_prefix):
                # 外部导入素材：只允许 spec 显式登记过的文件（精确到文件级）。
                full = os.path.realpath("/" + rel[len(media_prefix):])
                if full not in srv.external_files:
                    self._send(404, "not found", "text/plain")
                    return
            else:
                # 项目根只读映射 / spec 目录相对路径。
                base = (os.path.realpath(ROOT_DIR)
                        if rel.startswith(root_prefix) else
                        os.path.realpath(srv.spec_dir))
                if rel.startswith(root_prefix):
                    rel = rel[len(root_prefix):]
                full = os.path.realpath(os.path.join(base, rel))
                if not (full == base or full.startswith(base + os.sep)):
                    self._send(404, "not found", "text/plain")
                    return
            if not os.path.isfile(full):
                self._send(404, "not found", "text/plain")
                return
            ctype = ("audio/wav" if ext == ".wav" else
                     "audio/mpeg" if ext == ".mp3" else
                     "audio/mp4" if ext in (".m4a", ".aac") else
                     "audio/flac" if ext == ".flac" else
                     "audio/ogg" if ext == ".ogg" else
                     "video/mp4" if ext in (".mp4", ".m4v") else
                     "video/webm" if ext == ".webm" else
                     "video/quicktime" if ext == ".mov" else
                     "video/x-matroska" if ext == ".mkv" else
                     "video/x-msvideo" if ext == ".avi" else
                     "image/png" if ext == ".png" else
                     "image/jpeg" if ext in (".jpg", ".jpeg") else
                     "image/webp" if ext == ".webp" else
                     "image/svg+xml" if ext == ".svg" else
                     "text/css; charset=utf-8" if ext == ".css" else
                     "text/javascript; charset=utf-8" if ext == ".js" else
                     "text/html; charset=utf-8" if ext == ".html" else
                     "application/json" if ext == ".json" else
                     "text/plain; charset=utf-8")
            # video/audio 的 seek 依赖 Range/206（mp4 的 moov 常在尾部，
            # 无 Range 时 Chromium 无法定位 seek 点——Safari audio 同款
            # 约束，参照 _serve_mix）；无 Range 头保持全量 200（旧行为）。
            rng = self.headers.get("Range", "")
            if rng.startswith("bytes="):
                m = re.match(r"(\d*)-(\d*)", rng[6:].split(",")[0].strip())
                if m:
                    total = os.path.getsize(full)
                    start = int(m.group(1)) if m.group(1) else 0
                    end = (int(m.group(2)) if m.group(2)
                           else min(total - 1, start + 1024 * 1024 - 1))
                    end = min(end, total - 1)
                    if start <= end and start < total:
                        with open(full, "rb") as f:
                            f.seek(start)
                            chunk = f.read(end - start + 1)
                        self.send_response(206)
                        self.send_header("Content-Type", ctype)
                        self.send_header("Content-Length", str(len(chunk)))
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header(
                            "Content-Range", f"bytes {start}-{end}/{total}")
                        self.end_headers()
                        try:
                            self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                        return
            with open(full, "rb") as f:
                self._send(200, f.read(), ctype)

    return Handler


def home_html(projects):
    """Home 页（项目管理）：Make Something 三步向导 + 项目卡片网格。

    对齐 HF first-cut 的「What do you want to make? → A bit about you →
    合成首剪」形态：类型宫格选叙事 Arc → 一句话 brief（受众/语气可选）
    → 品牌 kit 可选 → /api/project/create 一键建项目跳编辑器。
    独立小页面（不进 web 构建），风格对齐 studio tokens。"""
    cards = "".join(
        f'<a class="pj" href="/project/{p["name"]}">'
        f'<div class="pj-thumb"><img src="/api/project-thumb/{p["name"]}"'
        f' alt="" onerror="this.classList.add(\'miss\')"></div>'
        f'<div class="pj-name">{p["name"]}</div>'
        f'<div class="pj-meta">{p["scenes"]} 场景'
        + (f' · {p["arc"]}' if p["arc"] else "")
        + f' · {p["updated"]}</div>'
        f'<div class="pj-msg">{p["message"]}</div></a>'
        for p in projects)
    # 类型宫格（HF survey 的 grid-cols-4 形态）：Arc 清单 → 卡片。
    # tile = 真实渲染帧（/api/arc-preview，后台线程生成；未就绪时
    # onerror 藏图显渐变色条兜底）——HF survey tiles 的本地对应物。
    arc_cards = "".join(
        f'<button type="button" class="mk-arc" data-arc="{a["id"]}">'
        f'<span class="mk-arc-tile">'
        f'<img src="/api/arc-preview/{a["id"]}" alt="" '
        f'onerror="this.classList.add(\'miss\')">'
        f'<span class="mk-arc-strip s-{i % 5}"></span>'
        f'</span>'
        f'<b>{a["label"].split("（")[0]}</b>'
        f'<i>{a["label"].split("（")[1].rstrip("）") if "（" in a["label"] else ""}</i>'
        f'</button>'
        for i, a in enumerate(__import__("storyboard").arcs()))
    # 品牌 kit 下拉由前端 fetch /api/brands 动态填充（default pin 标记）
    return f"""<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>xmedia Studio — 项目</title>
<style>
:root {{ --bg:#0b0b11; --panel:#14141c; --panel2:#1b1b25; --line:#282838;
        --line2:#37374a; --ink:#e9e9f2; --dim:#8b8ba0; --acc:#6d8bff;
        --acc2:#8b6dff; --ok:#3ecf8e; }}
* {{ box-sizing: border-box }}
body {{ margin:0; background:var(--bg); color:var(--ink);
       font:14px/1.5 -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif }}
.wrap {{ max-width: 860px; margin: 0 auto; padding: 40px 20px }}
h1 {{ font-size: 22px; margin: 0 0 4px }}
.sub {{ color: var(--dim); font-size: 12.5px; margin-bottom: 30px }}
/* ---- Make Something 向导（HF first-cut 形态）---- */
.mk {{ background: var(--panel); border: 1px solid var(--line2);
      border-radius: 14px; padding: 20px; margin-bottom: 34px }}
.mk-step {{ font-size: 11.5px; color: var(--dim); letter-spacing: .04em;
      margin-bottom: 10px }}
.mk-grid {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 10px }}
.mk-arc {{ display: flex; flex-direction: column; gap: 6px;
      background: var(--panel2); border: 1px solid var(--line);
      border-radius: 12px; padding: 12px 10px; cursor: pointer;
      color: var(--ink); text-align: left; font: inherit;
      transition: border-color .12s, transform .12s }}
.mk-arc:hover {{ border-color: var(--dim) }}
.mk-arc.sel {{ border-color: var(--acc);
      box-shadow: 0 0 0 1px var(--acc) }}
.mk-arc:active {{ transform: scale(.98) }}
.mk-arc b {{ font-size: 13px }}
.mk-arc i {{ font-style: normal; font-size: 10.5px; color: var(--dim);
      line-height: 1.4 }}
.mk-arc-tile {{ display: block; position: relative; height: 64px;
      border-radius: 8px; overflow: hidden; background: var(--panel2) }}
.mk-arc-tile img {{ position: absolute; inset: 0; width: 100%;
      height: 100%; object-fit: cover; z-index: 2 }}
.mk-arc-tile img.miss {{ display: none }}
.mk-arc-strip {{ display: flex; height: 100%; min-height: 22px;
      border-radius: 5px; overflow: hidden }}
.mk-arc-strip::before {{ content: ""; flex: 2 }}
.mk-arc-strip::after {{ content: ""; flex: 1 }}
.s-0 {{ background: linear-gradient(90deg, #ffcc00, #00a3ff) }}
.s-1 {{ background: linear-gradient(90deg, #e84b5f, #6d8bff) }}
.s-2 {{ background: linear-gradient(90deg, #3ecf8e, #1a6dff) }}
.s-3 {{ background: linear-gradient(90deg, #8b6dff, #ff661a) }}
.s-4 {{ background: linear-gradient(90deg, #fa9600, #3ecf8e) }}
.mk-fields {{ display: flex; flex-direction: column; gap: 10px;
      margin-top: 14px }}
.mk-fields textarea {{ width: 100%; min-height: 64px; background: var(--panel2);
      color: var(--ink); border: 1px solid var(--line);
      border-radius: 8px; padding: 10px 12px; font: inherit;
      resize: vertical; outline: none }}
.mk-fields textarea:focus {{ border-color: var(--acc) }}
.mk-row {{ display: flex; gap: 10px; flex-wrap: wrap }}
.mk-row select, .mk-row input {{ background: var(--panel2); color: var(--ink);
      border: 1px solid var(--line); border-radius: 8px;
      padding: 8px 10px; font: inherit; outline: none; flex: 1;
      min-width: 140px }}
.mk-go {{ margin-top: 14px; background: linear-gradient(135deg,var(--acc),
      var(--acc2)); border: 0; color: #0d1122; font-weight: 700;
      border-radius: 10px; padding: 11px 26px; font-size: 14px;
      cursor: pointer }}
.mk-go:disabled {{ opacity: .6; cursor: default }}
#msg {{ margin-top: 12px; font-size: 12.5px; color: var(--dim);
        white-space: pre-wrap }}
.guide {{ background: var(--panel); border: 1px solid var(--line);
         border-radius: 12px; padding: 14px 18px; margin-bottom: 34px;
         display: flex; flex-direction: column; gap: 8px }}
.g-step {{ font-size: 12.5px; color: var(--dim) }}
.g-step b {{ display: inline-grid; place-items: center; width: 20px;
            height: 20px; border-radius: 50%; background: var(--acc);
            color: #0d1122; font-size: 11px; margin-right: 8px }}
.pjs {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(240px,1fr));
        gap: 14px }}
.pj {{ display: block; background: var(--panel); border: 1px solid var(--line2);
       border-radius: 12px; padding: 10px 14px; text-decoration: none;
       color: var(--ink); transition: border-color .12s }}
.pj-thumb {{ margin: -2px -6px 10px; border-radius: 9px; overflow: hidden;
       background: linear-gradient(135deg, #16213e, #0f3460); min-height: 96px; }}
.pj-thumb img {{ display: block; width: 100%; height: 110px;
       object-fit: cover; }}
.pj-thumb img.miss {{ display: none; }}
.pj:hover {{ border-color: var(--acc) }}
.pj-name {{ font-weight: 600; font-size: 14px }}
.pj-meta {{ font-size: 11px; color: var(--dim); margin: 6px 0 }}
.pj-msg {{ font-size: 12px; color: var(--dim); overflow: hidden;
           text-overflow: ellipsis; white-space: nowrap }}
.empty {{ color: var(--dim); font-size: 13px }}
</style></head><body><div class="wrap">
<h1>xmedia Studio</h1>
<div class="sub">做个东西 → 分镜审阅 → 导出 MP4（全部本地、确定性管线）</div>
<div class="mk">
  <div class="mk-step" id="mk-step-label">第 1/3 步 · 你想做什么？</div>
  <div class="mk-grid" role="group" aria-label="你想做什么？">{arc_cards}</div>
  <div class="mk-fields" id="mk-fields" style="display:none">
    <div class="mk-step">第 2/3 步 · 这条片子讲述什么</div>
    <textarea id="message" placeholder="一句话说你要做什么视频，例如：把切片发布从半天缩短到一分钟「切片工作流」"></textarea>
    <div class="mk-row">
      <input id="audience" placeholder="受众（可选）">
      <input id="mood" placeholder="音乐/能量（可选）">
    </div>
    <div class="mk-step" style="margin-top:8px">第 3/3 步 · 品牌（可选）</div>
    <div class="mk-row">
      <select id="brand"><option value="">不用品牌（默认色板）</option></select>
      <input id="name" placeholder="项目名（可选，默认自动）" style="flex:1">
    </div>
    <button class="go mk-go" id="create">合成首剪</button>
  </div>
  <div id="msg"></div>
</div>
<div class="guide">
  <div class="g-step"><b>1</b> 选一个叙事类型 → 一句话创意简报 →「合成首剪」（5 个商业叙事类型）</div>
  <div class="g-step"><b>2</b> 编辑页左栏「对话」说一句话改内容 · 预览区「分镜」全局逐镜审阅真实帧</div>
  <div class="g-step"><b>3</b> 顶栏「导出 MP4」选画质/格式/帧率出片（全部本地、确定性管线）</div>
</div>
<h2 style="font-size:15px">项目</h2>
<div class="pjs">{cards or '<div class="empty">还没有项目——上面选个类型开做</div>'}</div>
</div>
<script>
(function () {{
  var arc = null;
  var grid = document.querySelector(".mk-grid");
  var fields = document.getElementById("mk-fields");
  var label = document.getElementById("mk-step-label");
  grid.addEventListener("click", function (ev) {{
    var btn = ev.target.closest(".mk-arc");
    if (!btn) return;
    arc = btn.dataset.arc;
    grid.querySelectorAll(".mk-arc").forEach(function (b) {{
      b.classList.toggle("sel", b === btn);
    }});
    fields.style.display = "flex";
    label.textContent = "已选「" + btn.querySelector("b").textContent +
                        "」· 第 2/3 步：这条片子讲述什么";
    /* sentence 引导（HF 把挑选合成一句话的本地对应）：按 Arc 换
       完整例句作 placeholder——用户改句子而不是从空白填表 */
    document.getElementById("message").placeholder = {{
      "launch": "给{{受众}}的一条 20 秒发布片：{{钩子}}「{{一句话主张}}」→ 三点证明 → 立即开始",
      "problem-solution": "{{受众}}还在被{{旧流程}}拖慢？我们把它从{{耗时}}缩到{{结果}}",
      "listicle": "换掉{{旧方案}}的三个理由：{{理由一}} · {{理由二}} · {{理由三}}",
      "explainer": "一分钟讲清{{主题}}：它是什么 → 为什么重要 → 怎么用",
      "comparison": "还在用{{旧方案}}？{{新方案}}在{{关键指标}}上快{{N}}倍"
    }}[arc] || "一句话说你要做什么视频";
    document.getElementById("message").focus();
  }});
  /* ?new=1（编辑器「＋ New video」入口）：直接聚焦向导 */
  if (location.search.indexOf("new=1") >= 0) {{
    document.querySelector(".mk").scrollIntoView({{ behavior: "smooth" }});
    document.getElementById("message").focus();
  }}
  /* 品牌 kits 注入（/api/brands 同源数据，default pin 标记） */
  fetch("/api/brands").then(function (r) {{ return r.json(); }}).then(function (r) {{
    var sel = document.getElementById("brand");
    (r.brands || []).forEach(function (b) {{
      var o = document.createElement("option");
      o.value = b.name;
      o.textContent = b.name + (b._default ? "（默认）" : "");
      sel.appendChild(o);
    }});
  }}).catch(function () {{}});
  document.getElementById("create").onclick = function () {{
    if (!arc) {{ document.getElementById("msg").textContent = "先选一个类型"; return; }}
    var body = {{ message: document.getElementById("message").value,
                 arc: arc,
                 audience: document.getElementById("audience").value,
                 mood: document.getElementById("mood").value,
                 name: document.getElementById("name").value,
                 brand: document.getElementById("brand").value }};
    if (!body.message.trim()) {{
      document.getElementById("msg").textContent = "说一句话你要做什么";
      document.getElementById("message").focus();
      return;
    }}
    var btn = this, msg = document.getElementById("msg");
    btn.disabled = true;
    msg.textContent = "合成中…（叙事骨架 → 占位文案 → 契约页）";
    fetch("/api/project/create", {{ method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify(body) }})
      .then(function (r) {{ return r.json(); }})
      .then(function (r) {{
        if (r.error) {{
          msg.textContent = "失败：" + r.error;
          btn.disabled = false;
          return;
        }}
        location.href = r.url + "?fresh=1";
      }})
      .catch(function (e) {{
        msg.textContent = "失败：" + e.message;
        btn.disabled = false;
      }});
  }};
}})();
</script></body></html>"""


def serve(contract_path, spec_path, port, no_sfx, home=False):
    contract_path = os.path.abspath(contract_path) if contract_path else None
    if contract_path is None:
        # Home 模式：项目管理页起步，open_project 在点开项目时重绑。
        srv = StudioServer(None, None, port, no_sfx, home=True)
    else:
        spec_dir = os.path.dirname(contract_path) or "."
    if spec_path is None and contract_path is not None:
        # 契约页生成器注释携带 spec 文件名（compose 写入）——自动发现
        m = re.search(r'spec:([^|]+)\|', _read_head(contract_path))
        if m:
            candidate = os.path.join(os.path.dirname(contract_path),
                                     m.group(1).strip())
            if os.path.isfile(candidate):
                spec_path = candidate
    if contract_path is None:
        # Home 模式：上面那段自动发现跳过，spec 维持 None。
        srv = StudioServer(None, None, port, no_sfx, home=True)
        # Arc 示例真帧后台生成（Home 宫格的"画面墙"，几秒后就位；
        # 已缓存则跳过）。
        threading.Thread(target=srv._ensure_arc_previews,
                         daemon=True).start()
    else:
        srv = StudioServer(contract_path, spec_path, port, no_sfx)

    class PassThrough(ThreadingHTTPServer):
        daemon_threads = True

    httpd = PassThrough(("127.0.0.1", port), make_handler(srv))
    port = httpd.server_address[1]
    if contract_path:
        print(f"xmedia Studio: http://127.0.0.1:{port}  "
              f"(contract: {os.path.basename(contract_path)}, "
              f"spec: {srv.spec_path or '未绑定——只读预览'})  Ctrl+C 退出")
    else:
        print(f"xmedia Studio (Home): http://127.0.0.1:{port}  "
              "Ctrl+C 退出")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nxmedia Studio: 已退出")
    return 0


def _read_head(path, limit=4096):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read(limit)


def main():
    parser = argparse.ArgumentParser(
        description="xmedia Studio：契约 HTML 预览注入 / 本地 Studio 服务")
    parser.add_argument("html", nargs="?", default=None,
                        help="契约 HTML（compose 产出或过校验的手写页）；"
                             "--home 模式可省略")
    parser.add_argument("-o", "--output", default=None,
                        help="注入模式：输出 studio HTML（默认 <stem>.studio.html）")
    parser.add_argument("--serve", action="store_true",
                        help="启动本地 Studio 服务（浏览器 UI：编辑 spec → "
                             "热重组 → TTS → 导出）")
    parser.add_argument("--home", action="store_true",
                        help="Home 模式：项目管理页起步（一句话新建项目 → "
                             "叙事 Arc 骨架 → 进编辑）；项目存 "
                             "~/.xmedia/projects/")
    parser.add_argument("--spec", default=None,
                        help="服务模式：绑定的 spec JSON 路径（缺省从契约页"
                             "生成器注释自动发现；无则只读预览）")
    parser.add_argument("--port", type=int, default=8120)
    parser.add_argument("--no-sfx", action="store_true",
                        help="服务模式：重组时关闭 SFX")
    args = parser.parse_args()

    if args.serve:
        if args.home:
            if args.html:
                print("xmedia: --home 与契约页互斥（项目页直接给路径）",
                      file=sys.stderr)
                return 2
            sys.exit(serve(None, None, args.port, args.no_sfx, home=True))
        if not args.html:
            parser.error("缺少契约 HTML（或用 --home 进项目管理模式）")
        sys.exit(serve(args.html, args.spec, args.port, args.no_sfx))

    src = os.path.abspath(args.html)
    with open(src, "r", encoding="utf-8") as f:
        html = f.read()
    already_studio = MARK_BEGIN in html
    if args.output:
        out = os.path.abspath(args.output)
    elif already_studio:
        out = src  # 对 studio 页重复运行 = 原地更新，不生成套娃文件名
    else:
        stem, ext = os.path.splitext(src)
        out = f"{stem}.studio{ext or '.html'}"

    scenes = parse_scenes(html)
    if not scenes:
        print("studio: 页面无 data-start/data-duration 场景——"
              "不是契约 HTML？先跑 compose.py 或 validate.py",
              file=sys.stderr)
        sys.exit(1)

    with open(out, "w", encoding="utf-8") as f:
        f.write(inject(html))
    print(f"studio: {out} — {len(scenes)} 场景 / "
          f"{parse_total(html, scenes):.1f}s，浏览器打开即预览")


if __name__ == "__main__":
    main()
