// Copyright 2026 The xmedia-kit Authors. All rights reserved.
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#include "examples/html_bake_lottie_layer.h"

#include <algorithm>
#include <cstdio>
#include <utility>

#include "base/time/time.h"

namespace xmedia {
namespace examples {
namespace {

std::string ResolveLottiePath(const std::string& src,
                              const std::string& page_dir) {
  if (src.rfind("file://", 0) == 0) {
    return src.substr(7);
  }
  if (src.rfind("/", 0) == 0) {
    return src;
  }
  return page_dir + "/" + src;
}

const media::HtmlElementMetaEntry* FindLottieMeta(
    const std::vector<media::HtmlElementMetaEntry>& elements,
    const std::string& id) {
  for (const auto& e : elements) {
    if (e.id == id) {
      return &e;
    }
  }
  return nullptr;
}

void FitRect(float x, float y, float w, float h, int src_w, int src_h,
             float* out_x, float* out_y, float* out_w, float* out_h) {
  const float scale = std::min(w / std::max(1, src_w),
                               h / std::max(1, src_h));
  *out_w = src_w * scale;
  *out_h = src_h * scale;
  *out_x = x + (w - *out_w) * 0.5f;
  *out_y = y + (h - *out_h) * 0.5f;
}

}  // namespace

std::vector<LottieElementLayer> BuildLottieLayers(
    media::GlScene* scene,
    const std::vector<media::HtmlElementMetaEntry>& entries,
    const std::string& page_dir, int canvas_w, int canvas_h) {
  std::vector<LottieElementLayer> layers;
#if defined(XMEDIA_HAS_LOTTIE) && XMEDIA_HAS_LOTTIE
  if (scene == nullptr || canvas_w <= 0 || canvas_h <= 0) {
    return layers;
  }
  for (const auto& e : entries) {
    if (!e.has_lottie_src || e.lottie_src.empty()) {
      continue;
    }
    lottie::LottieSourceParams params;
    params.path = ResolveLottiePath(e.lottie_src, page_dir);
    params.speed = e.has_playback_rate ? e.playback_rate : 1.0;
    params.loop = e.has_lottie_loop ? e.lottie_loop : true;
    auto anim = lottie::LottieAnimation::Open(
        params, std::max(canvas_w, canvas_h));
    if (!anim) {
      std::fprintf(stderr, "html_bake: Lottie 元素打开失败 %s\n",
                   e.lottie_src.c_str());
      continue;
    }
    LottieElementLayer ll;
    ll.anim = std::move(anim);
    ll.start_ms = static_cast<double>(e.start_ms);
    ll.dur_ms = e.has_duration ? static_cast<double>(e.duration_ms) : -1;
    ll.x = e.x;
    ll.y = e.y;
    ll.w = e.w;
    ll.h = e.h;
    ll.id = e.id;
    ll.layer = scene->AddVideoLayer(-1);
    if (ll.layer == media::GlScene::kNoLayer) {
      continue;
    }
    float dx = 0.f, dy = 0.f, dw = 0.f, dh = 0.f;
    FitRect(e.x, e.y, e.w, e.h, ll.anim->surface_width(),
            ll.anim->surface_height(), &dx, &dy, &dw, &dh);
    scene->SetLayerRect(ll.layer, dx / canvas_w, dy / canvas_h, dw / canvas_w,
                        dh / canvas_h);
    scene->SetLayerVisible(ll.layer, false);
    layers.push_back(std::move(ll));
  }
  if (!layers.empty()) {
    std::fprintf(stderr, "html_bake: Lottie 元素原生层 %zu 个\n",
                 layers.size());
  }
#else
  (void)scene;
  (void)entries;
  (void)page_dir;
  (void)canvas_w;
  (void)canvas_h;
#endif
  return layers;
}

void UpdateLottieLayers(
    media::GlScene* scene, std::vector<LottieElementLayer>* layers,
    const std::vector<media::HtmlElementMetaEntry>& elements, double t_ms,
    int canvas_w, int canvas_h) {
#if defined(XMEDIA_HAS_LOTTIE) && XMEDIA_HAS_LOTTIE
  if (scene == nullptr || layers == nullptr || canvas_w <= 0 || canvas_h <= 0) {
    return;
  }
  for (auto& ll : *layers) {
    const media::HtmlElementMetaEntry* meta = FindLottieMeta(elements, ll.id);
    const double local_ms = t_ms - ll.start_ms;
    const bool active = local_ms >= 0 &&
                        (ll.dur_ms < 0 || local_ms < ll.dur_ms);
    const float alpha = (meta != nullptr && meta->has_opacity)
                            ? static_cast<float>(meta->opacity)
                            : 1.f;
    if (!active || alpha <= 0.002f || !ll.anim) {
      scene->SetLayerVisible(ll.layer, false);
      continue;
    }
    const float mx = meta != nullptr ? meta->x : ll.x;
    const float my = meta != nullptr ? meta->y : ll.y;
    const float mw = meta != nullptr ? meta->w : ll.w;
    const float mh = meta != nullptr ? meta->h : ll.h;
    if (mw <= 0.f || mh <= 0.f) {
      scene->SetLayerVisible(ll.layer, false);
      continue;
    }
    float dx = 0.f, dy = 0.f, dw = 0.f, dh = 0.f;
    FitRect(mx, my, mw, mh, ll.anim->surface_width(),
            ll.anim->surface_height(), &dx, &dy, &dw, &dh);
    float vx0 = std::max(dx, 0.f);
    float vy0 = std::max(dy, 0.f);
    float vx1 = std::min(dx + dw, static_cast<float>(canvas_w));
    float vy1 = std::min(dy + dh, static_cast<float>(canvas_h));
    if (meta != nullptr && meta->has_clip) {
      vx0 = std::max(vx0, meta->clip_x);
      vy0 = std::max(vy0, meta->clip_y);
      vx1 = std::min(vx1, meta->clip_x + meta->clip_w);
      vy1 = std::min(vy1, meta->clip_y + meta->clip_h);
    }
    const float vw = vx1 - vx0;
    const float vh = vy1 - vy0;
    if (vw <= 0.5f || vh <= 0.5f) {
      scene->SetLayerVisible(ll.layer, false);
      continue;
    }
    scene->SetLayerOpacity(ll.layer, alpha);
    scene->SetLayerRect(ll.layer, vx0 / canvas_w, vy0 / canvas_h, vw / canvas_w,
                        vh / canvas_h);
    const float sx = std::clamp((vx0 - dx) / dw, 0.f, 1.f);
    const float sy = std::clamp((vy0 - dy) / dh, 0.f, 1.f);
    const float sw = std::min(vw / dw, 1.f - sx);
    const float sh = std::min(vh / dh, 1.f - sy);
    if (sw > 0.f && sh > 0.f) {
      scene->SetLayerSourceRect(ll.layer, sx, sy, sw, sh);
    }
    auto frame = ll.anim->RenderAtMs(static_cast<int64_t>(local_ms));
    if (!frame) {
      scene->SetLayerVisible(ll.layer, false);
      continue;
    }
    scene->Upload(ll.layer, *frame);
    scene->SetLayerVisible(ll.layer, true);
  }
#else
  (void)scene;
  (void)layers;
  (void)elements;
  (void)t_ms;
  (void)canvas_w;
  (void)canvas_h;
#endif
}

}  // namespace examples
}  // namespace xmedia
