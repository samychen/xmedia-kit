// Copyright 2026 The xmedia-kit Authors. All rights reserved.
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#ifndef XMEDIA_EXAMPLES_HTML_BAKE_LOTTIE_LAYER_H_
#define XMEDIA_EXAMPLES_HTML_BAKE_LOTTIE_LAYER_H_

#include <memory>
#include <string>
#include <vector>

#include "media/base/html_element_meta.h"
#include "media/gl/gl_scene.h"
#include "media/lottie/lottie_animation.h"

namespace xmedia {
namespace examples {

struct LottieElementLayer {
#if defined(XMEDIA_HAS_LOTTIE) && XMEDIA_HAS_LOTTIE
  std::unique_ptr<lottie::LottieAnimation> anim;
#endif
  media::GlScene::LayerId layer = media::GlScene::kNoLayer;
  double start_ms = 0;
  double dur_ms = -1;
  float x = 0.f, y = 0.f, w = 0.f, h = 0.f;
  std::string id;
};

std::vector<LottieElementLayer> BuildLottieLayers(
    media::GlScene* scene,
    const std::vector<media::HtmlElementMetaEntry>& entries,
    const std::string& page_dir, int canvas_w, int canvas_h);

void UpdateLottieLayers(
    media::GlScene* scene, std::vector<LottieElementLayer>* layers,
    const std::vector<media::HtmlElementMetaEntry>& elements, double t_ms,
    int canvas_w, int canvas_h);

}  // namespace examples
}  // namespace xmedia

#endif  // XMEDIA_EXAMPLES_HTML_BAKE_LOTTIE_LAYER_H_
