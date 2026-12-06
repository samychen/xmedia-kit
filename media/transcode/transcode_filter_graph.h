// Copyright 2026 The xmedia-kit Authors. All rights reserved.
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#ifndef XMEDIA_MEDIA_TRANSCODE_TRANSCODE_FILTER_GRAPH_H_
#define XMEDIA_MEDIA_TRANSCODE_TRANSCODE_FILTER_GRAPH_H_

#include <memory>
#include <string>
#include <vector>

#include "media/media_export.h"

// libav types stay out of this header (see the note atop
// ffmpeg_transcode_streams.h): callers pass/receive AVFrame* but never need
// avfilter.h. The .cc owns every graph detail.
struct AVFrame;

namespace xmedia::media {

// Multi-input libavfilter graph for the offline/live transcode path.
//
// FFmpegVideoFilter (media/ffmpeg) pins its output to the input geometry and
// takes a single input — the right contract for a render-side "vf" stage, but
// the wrong one here: a transcoder's filter_complex routinely rescales
// (`scale=`), changes pixel format, or overlays a watermark from a SECOND
// input. This graph therefore:
//   * accepts N inputs: input 0 is the decoded video stream, inputs 1..N are
//     still images (watermark logos) decoded once from local files;
//   * exposes exactly one output pad, whose geometry/format are read back
//     after configuration so the encoder can be sized to match.
//
// The filter string is an FFmpeg filtergraph. Both dialects are accepted:
//   * a bare chain ("drawtext=...", "scale=1280:720,fps=30") — one implicit
//     input and one implicit output, wired to input 0 / the sink;
//   * labelled multi-input ("[0:v]...[1:v]overlay=...") — "[0:v]" binds to
//     input 0, "[1:v]" to input 1, and so on. (These stream-specifier style
//     labels come from the ffmpeg CLI; libavfilter treats them as opaque
//     labels, which is exactly what we want.)
class XMEDIA_MEDIA_EXPORT TranscodeFilterGraph {
 public:
  // Format of ONE input pad. All fields mirror what a buffer source needs.
  struct InputSpec {
    int width = 0;
    int height = 0;
    int pix_fmt = -1;  // AVPixelFormat as int (no libav in this header)
    int time_base_num = 1;
    int time_base_den = 90000;
    int fps_num = 30;
    int fps_den = 1;
  };

  TranscodeFilterGraph();
  ~TranscodeFilterGraph();
  TranscodeFilterGraph(const TranscodeFilterGraph&) = delete;
  TranscodeFilterGraph& operator=(const TranscodeFilterGraph&) = delete;

  // |filter_spec|: the filtergraph string (empty means "no filtering" — the
  // caller should not construct one in that case). |main| describes input 0.
  // |image_paths| are decoded and bound to inputs 1..N in order; pass an empty
  // vector for a single-input graph. Returns false on parse/link/config
  // failure, with the reason logged.
  bool Initialize(const std::string& filter_spec, const InputSpec& main,
                  const std::vector<std::string>& image_paths);

  // Push one decoded frame into input 0. The frame is refcounted by the graph
  // (KEEP_REF), so the caller may unref it immediately after. Returns false if
  // the buffer source rejected it.
  bool PushMainFrame(AVFrame* frame);

  // Pull one filtered frame. On EAGAIN *out is set to null and true is
  // returned (no output yet). On a graph error false is returned. A non-null
  // *out is owned by the caller (av_frame_free).
  bool PullFrame(AVFrame** out);

  // Signal end-of-stream on input 0, then drain remaining frames. Flush() may
  // be called once; PullFrame() afterwards returns the tail.
  bool Flush();

  // Output geometry/format, valid only after a successful Initialize().
  int OutWidth() const;
  int OutHeight() const;
  int OutPixelFormat() const;  // AVPixelFormat
  int OutTimeBaseNum() const;
  int OutTimeBaseDen() const;
  int OutFrameRateNum() const;
  int OutFrameRateDen() const;

 private:
  struct Context;
  std::unique_ptr<Context> ctx_;
};

}  // namespace xmedia::media

#endif  // XMEDIA_MEDIA_TRANSCODE_TRANSCODE_FILTER_GRAPH_H_
