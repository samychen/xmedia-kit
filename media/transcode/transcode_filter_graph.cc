// Copyright 2026 The xmedia-kit Authors. All rights reserved.
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#include "media/transcode/transcode_filter_graph.h"

#include <cstdio>
#include <utility>

#include "base/logging.h"
#include "media/ffmpeg/av_includes.h"
#include "media/ffmpeg/compat.h"
#include "media/ffmpeg/video_convert.h"

namespace xmedia::media {
namespace {

namespace ff = ::xmedia::media::ffmpeg;

std::string BufferArgs(const TranscodeFilterGraph::InputSpec& spec) {
  return "video_size=" + std::to_string(spec.width) + "x" +
         std::to_string(spec.height) +
         ":pix_fmt=" + std::to_string(spec.pix_fmt) +
         ":time_base=" + std::to_string(spec.time_base_num) + "/" +
         std::to_string(spec.time_base_den) +
         ":pixel_aspect=1/1" +
         ":frame_rate=" + std::to_string(spec.fps_num) + "/" +
         std::to_string(spec.fps_den);
}

// Decodes the first video frame from an image file and returns it as an RGBA
// frame (the format every overlay/watermark graph wants, and the one the UI's
// filter string already asks for with format=rgba). Returns null on failure.
ff::FramePtr LoadImageRgba(const std::string& path, int* out_w, int* out_h) {
  AVFormatContext* fmt = nullptr;
  if (avformat_open_input(&fmt, path.c_str(), nullptr, nullptr) < 0) {
    LOG(ERROR) << "transcode filter: cannot open image \"" << path << "\"";
    return nullptr;
  }
  ff::FormatCtxPtr fmt_owner(fmt);
  if (avformat_find_stream_info(fmt, nullptr) < 0) {
    LOG(ERROR) << "transcode filter: image \"" << path << "\" has no streams";
    return nullptr;
  }
  int idx = av_find_best_stream(fmt, AVMEDIA_TYPE_VIDEO, -1, -1, nullptr, 0);
  if (idx < 0) {
    LOG(ERROR) << "transcode filter: image \"" << path << "\" has no video";
    return nullptr;
  }
  AVStream* st = fmt->streams[idx];
  const AVCodec* dec = avcodec_find_decoder(st->codecpar->codec_id);
  if (!dec) {
    LOG(ERROR) << "transcode filter: no decoder for image \"" << path << "\"";
    return nullptr;
  }
  AVCodecContext* cctx = avcodec_alloc_context3(dec);
  if (!cctx) return nullptr;
  ff::CodecCtxPtr cctx_owner(cctx);
  if (avcodec_parameters_to_context(cctx, st->codecpar) < 0 ||
      avcodec_open2(cctx, dec, nullptr) < 0) {
    LOG(ERROR) << "transcode filter: cannot open image decoder for \"" << path
               << "\"";
    return nullptr;
  }

  ff::FramePtr decoded = ff::MakeFrame();
  ff::PacketPtr pkt = ff::MakePacket();
  bool got = false;
  while (!got && av_read_frame(fmt, pkt.get()) >= 0) {
    if (pkt->stream_index != idx) {
      av_packet_unref(pkt.get());
      continue;
    }
    if (avcodec_send_packet(cctx, pkt.get()) >= 0) {
      if (avcodec_receive_frame(cctx, decoded.get()) >= 0) {
        got = true;
      }
    }
    av_packet_unref(pkt.get());
  }
  // Flush a decoder that buffered the only frame.
  if (!got && avcodec_send_packet(cctx, nullptr) >= 0) {
    got = avcodec_receive_frame(cctx, decoded.get()) >= 0;
  }
  if (!got || decoded->width <= 0 || decoded->height <= 0) {
    LOG(ERROR) << "transcode filter: image \"" << path << "\" decoded empty";
    return nullptr;
  }

  const int w = decoded->width;
  const int h = decoded->height;
  *out_w = w;
  *out_h = h;
  ff::FramePtr rgba = ff::MakeFrame();
  rgba->format = AV_PIX_FMT_RGBA;
  rgba->width = w;
  rgba->height = h;
  if (av_frame_get_buffer(rgba.get(), 0) < 0) {
    return nullptr;
  }
  ff::VideoConverter converter;
  if (!converter.Configure(w, h, static_cast<AVPixelFormat>(decoded->format), w,
                           h, AV_PIX_FMT_RGBA)) {
    LOG(ERROR) << "transcode filter: cannot convert image \"" << path
               << "\" to rgba";
    return nullptr;
  }
  uint8_t* dst[4] = {rgba->data[0], rgba->data[1], rgba->data[2],
                     rgba->data[3]};
  int dst_stride[4] = {rgba->linesize[0], rgba->linesize[1], rgba->linesize[2],
                       rgba->linesize[3]};
  if (!converter.Convert(*decoded, dst, dst_stride)) {
    LOG(ERROR) << "transcode filter: image conversion failed for \"" << path
               << "\"";
    return nullptr;
  }
  rgba->pts = 0;
  return rgba;
}

}  // namespace

struct TranscodeFilterGraph::Context {
  AVFilterGraph* graph = nullptr;
  std::vector<AVFilterContext*> srcs;  // one buffer source per input
  AVFilterContext* sink = nullptr;
  bool flushed = false;
  int in_w = 0;
  int in_h = 0;
  int in_pix_fmt = -1;
  ff::VideoConverter conv;
  ff::FramePtr scratch;
  int out_w = 0;
  int out_h = 0;
  int out_pix_fmt = -1;
  int out_tb_num = 1;
  int out_tb_den = 90000;
  int out_fps_num = 0;
  int out_fps_den = 0;

  ~Context() {
    if (graph) {
      avfilter_graph_free(&graph);
    }
  }
};

TranscodeFilterGraph::TranscodeFilterGraph() = default;
TranscodeFilterGraph::~TranscodeFilterGraph() = default;

bool TranscodeFilterGraph::Initialize(
    const std::string& filter_spec, const InputSpec& main,
    const std::vector<std::string>& image_paths) {
  if (filter_spec.empty()) {
    return false;
  }
  const AVFilter* buffer = avfilter_get_by_name("buffer");
  const AVFilter* buffersink = avfilter_get_by_name("buffersink");
  if (!buffer || !buffersink) {
    LOG(ERROR) << "transcode filter: avfilter endpoints missing from this "
                  "FFmpeg build";
    return false;
  }
  auto c = std::make_unique<Context>();
  c->in_w = main.width;
  c->in_h = main.height;
  c->in_pix_fmt = main.pix_fmt;
  c->graph = avfilter_graph_alloc();
  if (!c->graph) {
    return false;
  }

  // Decode the still-image inputs first: their geometry is needed to create
  // the matching buffer sources, and a missing logo must fail loudly rather
  // than produce an overlay of garbage.
  std::vector<ff::FramePtr> images;
  std::vector<InputSpec> image_specs;
  for (const auto& path : image_paths) {
    int w = 0;
    int h = 0;
    ff::FramePtr img = LoadImageRgba(path, &w, &h);
    if (!img) {
      avfilter_graph_free(&c->graph);
      return false;
    }
    InputSpec spec;
    spec.width = w;
    spec.height = h;
    spec.pix_fmt = AV_PIX_FMT_RGBA;
    spec.time_base_num = 1;
    spec.time_base_den = 90000;
    spec.fps_num = 30;
    spec.fps_den = 1;
    image_specs.push_back(spec);
    images.push_back(std::move(img));
  }

  // One buffer source per input: "in0" for the main stream, "in1".. for images.
  // Parse FIRST, then create only the buffer sources the graph actually
  // references. Creating a source per provided image up front would leave an
  // unconnected source whenever a watermark was supplied but the filter does
  // not use [1:v], and avfilter_graph_config rejects a dangling source.
  AVFilterInOut* user_in = nullptr;
  AVFilterInOut* user_out = nullptr;
  if (avfilter_graph_parse_ptr(c->graph, filter_spec.c_str(), &user_in,
                               &user_out, nullptr) < 0) {
    LOG(ERROR) << "transcode filter: graph \"" << filter_spec
               << "\" failed to parse";
    avfilter_inout_free(&user_in);
    avfilter_inout_free(&user_out);
    avfilter_graph_free(&c->graph);
    return false;
  }

  // Label → input index. Accepts a bare chain ("" or "in"), CLI stream
  // specifiers ("0:v", "10:v") and the buffer-source names ("in0", "in1").
  auto label_index = [](const std::string& label) -> int {
    if (label.empty() || label == "in") {
      return 0;
    }
    std::string digits;
    const size_t colon = label.find(':');
    if (colon != std::string::npos && colon > 0) {
      digits = label.substr(0, colon);
    } else if (label.rfind("in", 0) == 0) {
      digits = label.substr(2);
    }
    if (digits.empty()) {
      return -1;
    }
    char* end = nullptr;
    const long idx = std::strtol(digits.c_str(), &end, 10);
    if (end == digits.c_str() || *end != '\0' || idx < 0) {
      return -1;
    }
    return static_cast<int>(idx);
  };

  int max_idx = -1;
  std::vector<int> ref_indices;
  for (AVFilterInOut* io = user_in; io; io = io->next) {
    const int idx = label_index(io->name ? io->name : "");
    if (idx < 0) {
      LOG(ERROR) << "transcode filter: graph \"" << filter_spec
                 << "\" references unknown input label \""
                 << (io->name ? io->name : "") << "\"";
      avfilter_inout_free(&user_in);
      avfilter_inout_free(&user_out);
      avfilter_graph_free(&c->graph);
      return false;
    }
    ref_indices.push_back(idx);
    if (idx > max_idx) {
      max_idx = idx;
    }
  }
  if (max_idx < 0) {
    LOG(ERROR) << "transcode filter: graph \"" << filter_spec
               << "\" has no input pad";
    avfilter_inout_free(&user_in);
    avfilter_inout_free(&user_out);
    avfilter_graph_free(&c->graph);
    return false;
  }
  if (static_cast<size_t>(max_idx) > image_specs.size()) {
    LOG(ERROR) << "transcode filter: graph \"" << filter_spec
               << "\" references input " << max_idx << " but only "
               << image_specs.size() << " image(s) were provided";
    avfilter_inout_free(&user_in);
    avfilter_inout_free(&user_out);
    avfilter_graph_free(&c->graph);
    return false;
  }

  // Create a buffer source only for referenced indices (avoids dangling
  // unlinked sources if an input index is skipped).
  c->srcs.assign(static_cast<size_t>(max_idx) + 1, nullptr);
  for (const int idx : ref_indices) {
    const size_t uidx = static_cast<size_t>(idx);
    if (c->srcs[uidx]) {
      continue;
    }
    const InputSpec& spec = idx == 0 ? main : image_specs[uidx - 1];
    AVFilterContext* src = nullptr;
    const std::string name = "in" + std::to_string(idx);
    if (avfilter_graph_create_filter(&src, buffer, name.c_str(),
                                     BufferArgs(spec).c_str(), nullptr,
                                     c->graph) < 0) {
      LOG(ERROR) << "transcode filter: buffer source \"" << name
                 << "\" create failed";
      avfilter_inout_free(&user_in);
      avfilter_inout_free(&user_out);
      avfilter_graph_free(&c->graph);
      return false;
    }
    c->srcs[uidx] = src;
  }

  bool linked = true;
  for (AVFilterInOut* inout = user_in; inout; inout = inout->next) {
    const int idx = label_index(inout->name ? inout->name : "");
    AVFilterContext* src = c->srcs[static_cast<size_t>(idx)];
    if (avfilter_link(src, 0, inout->filter_ctx,
                      static_cast<unsigned>(inout->pad_idx)) < 0) {
      LOG(ERROR) << "transcode filter: cannot link input \""
                 << (inout->name ? inout->name : "") << "\"";
      linked = false;
      break;
    }
  }
  // Exactly one open output pad; wire it to the sink.
  if (linked) {
    if (!user_out || user_out->next) {
      LOG(ERROR) << "transcode filter: graph \"" << filter_spec
                 << "\" must have exactly one output pad";
      linked = false;
    } else if (avfilter_graph_create_filter(&c->sink, buffersink, "out",
                                            nullptr, nullptr, c->graph) < 0) {
      LOG(ERROR) << "transcode filter: buffersink create failed";
      linked = false;
    } else if (avfilter_link(user_out->filter_ctx,
                             static_cast<unsigned>(user_out->pad_idx),
                             c->sink, 0) < 0) {
      LOG(ERROR) << "transcode filter: cannot link graph output to sink";
      linked = false;
    }
  }
  avfilter_inout_free(&user_in);
  avfilter_inout_free(&user_out);
  if (!linked) {
    avfilter_graph_free(&c->graph);
    return false;
  }
  if (avfilter_graph_config(c->graph, nullptr) < 0) {
    LOG(ERROR) << "transcode filter: graph \"" << filter_spec
               << "\" failed to configure";
    avfilter_graph_free(&c->graph);
    return false;
  }

  c->out_w = av_buffersink_get_w(c->sink);
  c->out_h = av_buffersink_get_h(c->sink);
  c->out_pix_fmt = av_buffersink_get_format(c->sink);
  const AVRational tb = av_buffersink_get_time_base(c->sink);
  c->out_tb_num = tb.num > 0 ? tb.num : 1;
  c->out_tb_den = tb.den > 0 ? tb.den : 90000;
  const AVRational fr = av_buffersink_get_frame_rate(c->sink);
  if (fr.num > 0 && fr.den > 0) {
    c->out_fps_num = fr.num;
    c->out_fps_den = fr.den;
  }
  if (c->out_w <= 0 || c->out_h <= 0) {
    LOG(ERROR) << "transcode filter: graph \"" << filter_spec
               << "\" reported an empty output geometry";
    avfilter_graph_free(&c->graph);
    return false;
  }

  // Push each REFERENCED image once, then signal EOF on that pad. Overlay's
  // default eof_action=repeat then holds the still for every subsequent main
  // frame; WITHOUT the EOF it would instead wait for a second image frame and
  // stall the graph after the first output. Unreferenced images (a watermark
  // supplied but not used by the filter) get no source and are skipped.
  for (size_t i = 0; i + 1 < c->srcs.size() && i < images.size(); ++i) {
    AVFilterContext* src = c->srcs[i + 1];
    if (!src) {
      continue;
    }
    if (av_buffersrc_add_frame_flags(src, images[i].get(),
                                     AV_BUFFERSRC_FLAG_KEEP_REF) < 0) {
      LOG(ERROR) << "transcode filter: image input " << (i + 1)
                 << " rejected by buffersrc";
      avfilter_graph_free(&c->graph);
      return false;
    }
    if (av_buffersrc_add_frame_flags(src, nullptr,
                                     AV_BUFFERSRC_FLAG_KEEP_REF) < 0) {
      LOG(ERROR) << "transcode filter: image input " << (i + 1)
                 << " rejected the EOF signal";
      avfilter_graph_free(&c->graph);
      return false;
    }
  }

  ctx_ = std::move(c);
  return true;
}

bool TranscodeFilterGraph::PushMainFrame(AVFrame* frame) {
  if (!ctx_ || ctx_->srcs.empty() || !ctx_->srcs[0] || !frame) {
    return false;
  }
  AVFrame* input = frame;
  if (frame->format != ctx_->in_pix_fmt || frame->width != ctx_->in_w ||
      frame->height != ctx_->in_h) {
    const auto src_fmt = static_cast<AVPixelFormat>(frame->format);
    const auto dst_fmt = static_cast<AVPixelFormat>(ctx_->in_pix_fmt);
    if (!ctx_->conv.Configure(frame->width, frame->height, src_fmt, ctx_->in_w,
                              ctx_->in_h, dst_fmt)) {
      LOG(WARNING) << "transcode filter: cannot convert main frame";
      return false;
    }
    if (!ctx_->scratch) {
      ctx_->scratch = ff::MakeFrame();
      ctx_->scratch->format = ctx_->in_pix_fmt;
      ctx_->scratch->width = ctx_->in_w;
      ctx_->scratch->height = ctx_->in_h;
      if (av_frame_get_buffer(ctx_->scratch.get(), 0) < 0) {
        ctx_->scratch.reset();
        return false;
      }
    } else if (av_frame_make_writable(ctx_->scratch.get()) < 0) {
      LOG(WARNING) << "transcode filter: scratch frame not writable";
      return false;
    }
    uint8_t* dst[4] = {ctx_->scratch->data[0], ctx_->scratch->data[1],
                       ctx_->scratch->data[2], ctx_->scratch->data[3]};
    int stride[4] = {ctx_->scratch->linesize[0], ctx_->scratch->linesize[1],
                     ctx_->scratch->linesize[2], ctx_->scratch->linesize[3]};
    if (!ctx_->conv.Convert(*frame, dst, stride)) {
      LOG(WARNING) << "transcode filter: main frame conversion failed";
      return false;
    }
    ctx_->scratch->pts = frame->pts;
    input = ctx_->scratch.get();
  }
  if (av_buffersrc_add_frame_flags(ctx_->srcs[0], input,
                                   AV_BUFFERSRC_FLAG_KEEP_REF) < 0) {
    LOG(ERROR) << "transcode filter: main frame rejected by buffersrc";
    return false;
  }
  return true;
}

bool TranscodeFilterGraph::PullFrame(AVFrame** out) {
  if (!ctx_ || !out) {
    return false;
  }
  *out = nullptr;
  AVFrame* frame = av_frame_alloc();
  if (!frame) {
    return false;
  }
  const int ret = av_buffersink_get_frame(ctx_->sink, frame);
  if (ret == AVERROR(EAGAIN) || ret == AVERROR_EOF) {
    av_frame_free(&frame);
    return true;  // no output this round
  }
  if (ret < 0) {
    av_frame_free(&frame);
    LOG(ERROR) << "transcode filter: sink read failed";
    return false;
  }
  *out = frame;
  return true;
}

bool TranscodeFilterGraph::Flush() {
  if (!ctx_ || ctx_->flushed || ctx_->srcs.empty() || !ctx_->srcs[0]) {
    return true;
  }
  ctx_->flushed = true;
  if (av_buffersrc_add_frame_flags(ctx_->srcs[0], nullptr,
                                   AV_BUFFERSRC_FLAG_KEEP_REF) < 0) {
    LOG(ERROR) << "transcode filter: EOF signal rejected by buffersrc";
    return false;
  }
  return true;
}

int TranscodeFilterGraph::OutWidth() const { return ctx_ ? ctx_->out_w : 0; }
int TranscodeFilterGraph::OutHeight() const { return ctx_ ? ctx_->out_h : 0; }
int TranscodeFilterGraph::OutPixelFormat() const {
  return ctx_ ? ctx_->out_pix_fmt : -1;
}
int TranscodeFilterGraph::OutTimeBaseNum() const {
  return ctx_ ? ctx_->out_tb_num : 1;
}
int TranscodeFilterGraph::OutTimeBaseDen() const {
  return ctx_ ? ctx_->out_tb_den : 90000;
}
int TranscodeFilterGraph::OutFrameRateNum() const {
  return ctx_ ? ctx_->out_fps_num : 0;
}
int TranscodeFilterGraph::OutFrameRateDen() const {
  return ctx_ ? ctx_->out_fps_den : 0;
}

}  // namespace xmedia::media
