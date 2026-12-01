import { api } from "../shared/api-client.js";
import { $, log } from "../shared/dom.js";
import { refresh } from "../panels/status.js";
import { selectScene } from "../panels/scenes.js";
import { pvCmd } from "../preview/driver.js";

function node(tag, cls, text) {
  var el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
}

function field(label, control) {
  var row = node("label", "dh-field");
  row.appendChild(node("span", "dh-label", label));
  row.appendChild(control);
  return row;
}

function selectOption(select, value, label) {
  var opt = node("option", "", label);
  opt.value = value;
  select.appendChild(opt);
}

function avatarUrl(id) {
  return "/api/digital-human/avatar/" + encodeURIComponent(id);
}

var PRESETS = [
  { id: "product", name: "产品主讲", description: "清晰专业 · 竖屏口播",
    avatar_id: "presenter-01", voice: "zh-CN-XiaoxiaoNeural", shape: "9:16",
    script: "你好，欢迎了解我们的产品。接下来，用一分钟为你介绍它的核心功能与使用方式。" },
  { id: "course", name: "课程讲解", description: "自然亲切 · 横屏教学",
    avatar_id: "presenter-02", voice: "zh-CN-YunxiNeural", shape: "16:9",
    script: "欢迎来到今天的课程。我们先从一个常见问题出发，再通过三个步骤，一起理解并完成实际操作。" },
  { id: "news", name: "新闻播报", description: "简洁明快 · 方形画面",
    avatar_id: "presenter-03", voice: "zh-CN-XiaoyiNeural", shape: "1:1",
    script: "欢迎收看本期资讯。今天为大家带来三个重点消息，内容涵盖行业新动态、产品更新和实用技巧。" },
  { id: "welcome", name: "欢迎向导", description: "友好活力 · 活动开场",
    avatar_id: "presenter-01", voice: "en-US-AriaNeural", shape: "9:16",
    script: "Welcome! We are glad you are here. Let us show you around and help you get started in just a few simple steps." }
];

var PROVIDER_LABELS = {
  mock: "Mock · 测试占位（非真实数字人）",
  livetalking: "LiveTalking · 真人驱动",
  sadtalker: "SadTalker · 单图离线生成"
};
var SHAPE_LABELS = {
  "16:9": "横屏 16:9", "9:16": "竖屏 9:16", "1:1": "方形 1:1",
  portrait: "竖屏（兼容）", wide: "横屏（兼容）", circle: "方形（兼容）"
};
var LEGACY_SHAPES = { "16:9": "wide", "9:16": "portrait", "1:1": "circle" };

export function openDigitalHumanCard(job, prefill) {
  var box = $("ask-msgs");
  if (!box) return Promise.resolve(null);
  var card = node("section", "ask-human-card");
  card.appendChild(node("div", "dh-head", "AI 数字人"));
  card.appendChild(node("div", "dh-sub", "人物 · 声音 · 台词 · 画幅 · 模型"));
  var steps = node("div", "dh-steps");
  ["人物", "音色", "台词", "画幅", "模型", "计划", "生成"].forEach(function (label) {
    steps.appendChild(node("span", "dh-step", label));
  });
  card.appendChild(steps);
  var presetBox = node("div", "dh-presets");
  card.appendChild(presetBox);
  var activePreset = null;

  var avatarGrid = node("div", "dh-avatars");
  var voice = node("select");
  var script = node("textarea");
  script.rows = 4;
  script.placeholder = "填写数字人要说的台词…";
  var shape = node("select");
  var provider = node("select");
  var model = node("select");
  var upload = node("input");
  upload.type = "file";
  upload.accept = "image/png,image/jpeg,image/webp";
  upload.hidden = true;
  var uploadBtn = node("button", "dh-mini", "上传人物");
  uploadBtn.type = "button";
  uploadBtn.onclick = function () { upload.click(); };

  voice.dataset.control = "voice";
  script.dataset.control = "script";
  shape.dataset.control = "shape";
  provider.dataset.control = "provider";
  model.dataset.control = "model";

  var initial = Object.assign({}, prefill || {}, (job && job.options) || {});
  var currentAvatar = initial.avatar_id || "presenter-01";
  var currentProvider = initial.provider && initial.provider !== "mock" ? initial.provider : "";
  var pendingAvatarIds = [];
  var catalog = null;
  var generating = false;
  var hasResult = false;
  var status = node("div", "dh-status", "填写台词后点击生成");
  var providerState = node("div", "dh-provider-state");
  var plan = node("div", "dh-plan");
  var make = node("button", "dh-make", "生成数字人");
  make.type = "button";
  var actions = node("div", "dh-actions");
  var video = node("video");
  video.controls = true;
  video.muted = true;
  video.playsInline = true;
  video.preload = "metadata";
  video.className = "dh-video";
  video.hidden = true;

  function providerReady(value) {
    if (!catalog) return false;
    var name = value || currentProvider;
    if (name === "livetalking") {
      return !!(catalog.livetalking_configured && catalog.livetalking_avatar_configured &&
        (!catalog.livetalking_avatar_ids || catalog.livetalking_avatar_ids.includes(currentAvatar)));
    }
    if (name === "sadtalker") {
      return !!catalog.sadtalker_configured && String(currentAvatar).indexOf("local-") === 0;
    }
    return name === "mock" && !!catalog.allow_mock;
  }

  function updateMakeState() {
    make.disabled = generating || hasResult || !providerReady();
  }

  function availableAvatars(includePending) {
    if (!catalog) return [];
    var avatars = catalog.avatars || [];
    if (currentProvider === "livetalking" && catalog.livetalking_configured &&
        catalog.livetalking_avatar_ids) {
      return avatars.filter(function (avatar) {
        return catalog.livetalking_avatar_ids.includes(avatar.id) ||
          (includePending && pendingAvatarIds.includes(avatar.id));
      });
    }
    if (currentProvider === "sadtalker") {
      return avatars.filter(function (avatar) {
        return String(avatar.id).indexOf("local-") === 0;
      });
    }
    return avatars;
  }

  function updateProviderState() {
    providerState.textContent = "";
    if (!catalog) return;
    if (!currentProvider) {
      providerState.textContent = "未配置 LiveTalking，无法生成真实数字人";
    } else if (currentProvider === "mock") {
      providerState.textContent = "Mock 仅生成无声占位动画，不是真实数字人";
    } else if (currentProvider === "livetalking") {
      if (!catalog.livetalking_configured) {
        providerState.textContent = "需配置 XMEDIA_LIVETALKING_URL";
      } else if (!catalog.livetalking_avatar_configured) {
        providerState.textContent = "需配置 XMEDIA_LIVETALKING_AVATARS 人物映射";
      } else if (catalog.livetalking_avatar_ids &&
                 !catalog.livetalking_avatar_ids.includes(currentAvatar)) {
        providerState.textContent = "当前人物未配置 LiveTalking 映射，请选择已启用人物";
      }
    } else if (currentProvider === "sadtalker") {
      if (!catalog.sadtalker_configured) {
        providerState.textContent = "需部署 SadTalker 引擎（~/.xmedia/engines/SadTalker + sadtalker-venv）";
      } else if (String(currentAvatar).indexOf("local-") !== 0) {
        providerState.textContent = "SadTalker 需上传一张正面清晰的人物照片";
      }
    }
    updateMakeState();
  }

  function updatePlan() {
    var seconds = Math.max(2, Math.min(30, script.value.trim().length / 5 + 0.8));
    var source = !currentProvider ? "未配置真实生成服务" :
      currentProvider === "mock" ? "Mock 测试占位（无声，非真实数字人）" :
        currentProvider === "sadtalker" ? "SadTalker 单图口型 + Piper 本地语音（离线）" :
          "LiveTalking 真人口型与录音";
    plan.textContent = "计划 · " + seconds.toFixed(1) + " 秒 · " +
      (SHAPE_LABELS[shape.value] || shape.value || "横屏 16:9") + " · " + source;
  }

  function renderVoices(preferred) {
    var list = ((catalog || {}).provider_voices || {})[currentProvider] ||
      (catalog || {}).voices || [];
    voice.replaceChildren();
    list.forEach(function (v) { selectOption(voice, v, v); });
    var want = preferred || initial.voice;
    voice.value = Array.from(voice.options).some(function (option) {
      return option.value === want;
    }) ? want : (voice.options[0] || {}).value || "";
  }

  function renderPresets() {
    presetBox.replaceChildren();
    var label = node("div", "dh-label", "场景预设");
    presetBox.appendChild(label);
    var choices = node("div", "dh-preset-choices");
    PRESETS.forEach(function (preset) {
      var btn = node("button", "dh-preset" +
        (activePreset === preset.id ? " on" : ""), "");
      btn.type = "button";
      btn.dataset.preset = preset.id;
      btn.appendChild(node("span", "dh-preset-name", preset.name));
      btn.appendChild(node("span", "dh-preset-desc", preset.description));
      btn.onclick = function () {
        if (!catalog) {
          status.textContent = "人物库加载中，请稍候再套用预设";
          return;
        }
        activePreset = preset.id;
        var available = availableAvatars();
        var presetAvatar = available.some(function (avatar) {
          return avatar.id === preset.avatar_id;
        }) ? preset.avatar_id : (available[0] || {}).id;
        if (!presetAvatar) {
          activePreset = null;
          renderPresets();
          status.textContent = "当前提供方没有已配置的真实人物，请先配置人物映射";
          return;
        }
        currentAvatar = presetAvatar;
        renderVoices(preset.voice);
        script.value = preset.script;
        shape.value = preset.shape;
        renderAvatars();
        renderModels();
        renderPresets();
        status.textContent = "已套用「" + preset.name + "」预设，可继续修改";
      };
      choices.appendChild(btn);
    });
    presetBox.appendChild(choices);
  }

  function renderAvatars() {
    avatarGrid.replaceChildren();
    var avatars = availableAvatars(true);
    if (!avatars.some(function (avatar) { return avatar.id === currentAvatar; })) {
      currentAvatar = (avatars[0] || {}).id || "";
    }
    avatars.forEach(function (avatar) {
      var btn = node("button", "dh-avatar" +
        (avatar.id === currentAvatar ? " on" : ""));
      var pending = pendingAvatarIds.includes(avatar.id) && currentProvider === "livetalking" &&
        !(catalog.livetalking_avatar_ids || []).includes(avatar.id);
      btn.type = "button";
      btn.disabled = pending;
      btn.title = avatar.name + (pending ? "（待配置 LiveTalking 映射）" : "");
      var img = node("img");
      img.src = avatarUrl(avatar.id);
      img.alt = avatar.name;
      btn.appendChild(img);
      btn.appendChild(node("span", "", avatar.name));
      if (pending) btn.appendChild(node("small", "dh-avatar-pending", "待映射"));
      btn.onclick = function () {
        currentAvatar = avatar.id;
        markModified();
        renderAvatars();
        updateProviderState();
      };
      avatarGrid.appendChild(btn);
    });
    if (!avatars.length) {
      avatarGrid.appendChild(node("small", "dh-empty",
        "暂无已配置的真实人物，请先配置 LiveTalking 人物映射"));
    }
    var uploadRow = node("div", "dh-upload");
    uploadRow.appendChild(uploadBtn);
    uploadRow.appendChild(upload);
    avatarGrid.appendChild(uploadRow);
  }

  function renderModels(preferredModel) {
    model.replaceChildren();
    ((catalog.models || {})[currentProvider] || []).forEach(function (name) {
      selectOption(model, name, name);
    });
    var preferred = preferredModel || initial.model;
    model.value = Array.from(model.options).some(function (option) {
      return option.value === preferred;
    }) ? preferred : (model.options[0] || {}).value || "";
    model.disabled = currentProvider === "livetalking";
    updateProviderState();
    updatePlan();
  }

  function markModified() {
    if (!activePreset) return;
    activePreset = null;
    renderPresets();
  }

  function options() {
    var selectedShape = shape.value;
    if (catalog && catalog.legacy_shapes) {
      selectedShape = LEGACY_SHAPES[selectedShape] || selectedShape;
    }
    return { provider: currentProvider, avatar_id: currentAvatar,
      voice: voice.value, script: script.value, shape: selectedShape,
      model: model.value };
  }

  function playInPlace() {
    if (!job || !job.inserted || job.scene_index == null) return;
    selectScene(job.scene_index, true);
    pvCmd("play");
  }

  function openInEditor() {
    if (!job || !job.inserted || job.scene_index == null) return;
    selectScene(job.scene_index, true);
    var inspector = document.querySelector(".right");
    if (inspector) inspector.scrollIntoView({ block: "nearest" });
  }

  function exportClip() {
    if (!job || !job.preview_url) return;
    var link = node("a");
    link.href = job.preview_url;
    link.download = "digital-human-" + job.id + ".mp4";
    document.body.appendChild(link);
    link.click();
    link.remove();
    status.textContent = "已开始导出数字人片段";
  }

  function action(label, cls, handler) {
    var btn = node("button", cls, label);
    btn.type = "button";
    btn.onclick = handler;
    return btn;
  }

  function renderResult() {
    if (!job || !job.output) return;
    video.src = job.preview_url;
    video.hidden = false;
    actions.replaceChildren();
    var summary = node("div", "dh-result-head", "已就绪 · " +
      Number(job.duration || 0).toFixed(1) + " 秒 · " +
      (SHAPE_LABELS[job.options.shape] || job.options.shape));
    summary.appendChild(node("div", "dh-result-sub", job.inserted ?
      "已添加到项目，可继续叠加字幕、转场并统一导出" : "生成完成，尚未插入时间轴"));
    actions.appendChild(summary);
    if (job.inserted && job.scene_index != null) {
      actions.appendChild(action("在预览中播放", "dh-primary", playInPlace));
    } else {
      actions.appendChild(action("插入时间轴", "dh-primary", function () {
        this.disabled = true;
        api("/api/digital-human/jobs/insert", { id: job.id,
          after_index: selIdx >= 0 ? selIdx : null }).then(function (r) {
          job.inserted = true;
          job.scene_index = r.scene_index;
          status.textContent = "已插入时间轴 · " + job.duration.toFixed(1) + "s";
          return refresh(false, r.scene_index,
            (state.scenes[r.scene_index] || {}).start || 0);
        }).then(renderResult).catch(function (e) {
          status.textContent = e.message;
          renderResult();
        });
      }));
    }
    actions.appendChild(action("导出", "dh-mini", exportClip));
    if (job.inserted) actions.appendChild(action("在编辑器中打开", "dh-mini", openInEditor));
    actions.appendChild(action("再生成一条", "dh-mini", function () {
      job = null;
      hasResult = false;
      video.hidden = true;
      video.removeAttribute("src");
      actions.replaceChildren();
      updateMakeState();
      status.textContent = "修改配置后点击生成";
    }));
    actions.appendChild(action("关闭", "dh-mini", function () { card.remove(); }));
  }

  make.onclick = function () {
    if (!script.value.trim()) {
      status.textContent = "请先填写台词";
      script.focus();
      return;
    }
    if (!providerReady()) {
      status.textContent = providerState.textContent || "当前提供方尚未配置";
      return;
    }
    generating = true;
    updateMakeState();
    status.textContent = "正在创建数字人任务…";
    api("/api/digital-human/jobs", { options: options(), auto_insert: true })
      .then(function (created) {
        job = created;
        var poll = function () {
          return api("/api/digital-human/jobs/" + created.id).then(function (next) {
            job = next;
            status.textContent = (next.stage || "生成中") + " · " +
              Math.round(next.progress || 0) + "%";
            if (next.running) return new Promise(function (resolve) {
              setTimeout(resolve, 500);
            }).then(poll);
            if (next.error) throw new Error(next.error);
            return next;
          });
        };
        return poll();
      }).then(function (done) {
        generating = false;
        hasResult = true;
        status.textContent = done.options.provider === "mock" ?
          "已生成 Mock 测试占位视频（非真实数字人）" :
          "已生成并插入时间轴 · " + done.duration.toFixed(1) + "s";
        renderResult();
        updateMakeState();
        if (done.scene_index != null) {
          var start = ((state.scenes || [])[done.scene_index] || {}).start || 0;
          return refresh(false, done.scene_index, start + 0.01);
        }
      }).catch(function (e) {
        generating = false;
        status.textContent = "生成失败：" + e.message;
        updateMakeState();
        log("数字人生成失败：" + e.message, "err");
      });
  };

  api("/api/digital-human/catalog").then(function (data) {
    catalog = data;
    catalog.legacy_shapes = Array.isArray(catalog.shapes) &&
      catalog.shapes.includes("portrait") && !catalog.shapes.includes("16:9");
    var shapes = catalog.legacy_shapes ? ["16:9", "9:16", "1:1"] : catalog.shapes;
    shapes.forEach(function (s) {
      selectOption(shape, s, SHAPE_LABELS[s] || s);
    });
    if (initial.shape && !Array.from(shape.options).some(function (option) {
      return option.value === initial.shape;
    })) selectOption(shape, initial.shape, SHAPE_LABELS[initial.shape] || initial.shape);
    var availableProviders = (catalog.providers || []).filter(function (value) {
      return value !== "mock" || catalog.allow_mock;
    });
    if (currentProvider && !availableProviders.includes(currentProvider)) currentProvider = "";
    if (!currentProvider) {
      var readyRealProvider = availableProviders.find(function (value) {
        return value !== "mock" && providerReady(value);
      });
      currentProvider = readyRealProvider ||
        availableProviders.find(function (value) { return value !== "mock"; }) ||
        availableProviders.find(providerReady) || "";
    }
    provider.replaceChildren();
    if (!availableProviders.length) {
      selectOption(provider, "", "未配置真实 Provider");
    }
    availableProviders.forEach(function (value) {
      selectOption(provider, value, PROVIDER_LABELS[value] || value);
    });
    provider.value = currentProvider;
    provider.disabled = !availableProviders.length;
    renderVoices();
    shape.value = initial.shape || "16:9";
    script.value = initial.script || "你好，欢迎了解我们的产品。";
    renderAvatars();
    renderModels();
    renderPresets();
    updatePlan();
    if (initial.provider === "mock" && !catalog.allow_mock) {
      status.textContent = "原片段是 Mock 占位视频，请选择真实 Provider 后重新生成";
    }
    provider.onchange = function () {
      currentProvider = provider.value;
      markModified();
      renderVoices();
      renderAvatars();
      renderModels();
    };
    voice.onchange = markModified;
    shape.onchange = function () { markModified(); updatePlan(); };
    model.onchange = markModified;
    script.oninput = function () {
      markModified();
      updatePlan();
    };
    function showUploadStatus(message) {
      status.textContent = message;
      status.scrollIntoView({ block: "nearest" });
    }
    upload.onchange = function () {
      var file = upload.files && upload.files[0];
      if (!file) return;
      if (file.size > 8 * 1024 * 1024) {
        showUploadStatus("人物图片须小于 8MB");
        return;
      }
      if (!["image/png", "image/jpeg", "image/webp"].includes(file.type)) {
        showUploadStatus("人物图片须为 PNG / JPG / WebP");
        return;
      }
      var reader = new FileReader();
      var knownAvatarIds = (catalog.avatars || []).map(function (avatar) { return avatar.id; });
      reader.onerror = function () { showUploadStatus("人物图片读取失败，请重试"); };
      reader.onload = function () {
        api("/api/digital-human/upload", { name: file.name, data: reader.result })
          .then(function (r) {
            var uploaded = r.uploaded || r.avatars.find(function (avatar) {
              return !knownAvatarIds.includes(avatar.id);
            }) || r.avatars[r.avatars.length - 1];
            var mapped = uploaded && (currentProvider === "mock" ||
              (currentProvider === "sadtalker" &&
                String(uploaded.id).indexOf("local-") === 0) ||
              (currentProvider === "livetalking" &&
                (catalog.livetalking_avatar_ids || []).includes(uploaded.id)));
            catalog.avatars = r.avatars;
            if (uploaded && !pendingAvatarIds.includes(uploaded.id)) {
              pendingAvatarIds.push(uploaded.id);
            }
            var message = "人物图片已保存；当前提供方尚未配置该人物映射，暂不可生成";
            if (mapped) {
              currentAvatar = uploaded.id;
              markModified();
              message = "已选择人物「" + uploaded.name + "」";
            }
            renderAvatars();
            updateProviderState();
            showUploadStatus(message);
          }).catch(function (e) { showUploadStatus(e.message); });
      };
      reader.readAsDataURL(file);
    };
  }).catch(function (e) {
    status.textContent = e.message;
    updateMakeState();
  });

  var grid = node("div", "dh-grid");
  grid.appendChild(field("人物", avatarGrid));
  grid.appendChild(field("音色", voice));
  grid.appendChild(field("台词", script));
  grid.appendChild(field("画幅", shape));
  grid.appendChild(field("提供方", provider));
  grid.appendChild(field("模型", model));
  card.appendChild(grid);
  card.appendChild(providerState);
  card.appendChild(plan);
  card.appendChild(make);
  card.appendChild(status);
  card.appendChild(video);
  card.appendChild(actions);
  box.appendChild(card);
  box.scrollTop = box.scrollHeight;
  updatePlan();
  updateMakeState();
  if (job && job.output) {
    hasResult = true;
    status.textContent = "已生成 · " + Number(job.duration || 0).toFixed(1) + "s";
    renderResult();
    updateMakeState();
  }
  return Promise.resolve(job);
}

window.addEventListener("hf-digital-human", function (event) {
  openDigitalHumanCard(null, (event.detail || {}).options);
});
var quick = document.querySelector("[data-human]");
if (quick) quick.onclick = function () { openDigitalHumanCard(); };
