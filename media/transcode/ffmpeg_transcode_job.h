// Copyright 2026 The xmedia-kit Authors. All rights reserved.
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#ifndef XMEDIA_MEDIA_TRANSCODE_TRANSCODE_JOB_H_
#define XMEDIA_MEDIA_TRANSCODE_TRANSCODE_JOB_H_

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include "base/memory/scoped_refptr.h"
#include "media/base/decoder_config.h"  // VideoCodec
#include "media/base/encoded_packet.h"
#include "media/base/media_error.h"
#include "media/filters/decoder_selector.h"  // HwCodecFlag, HwCodecMask
#include "media/media_export.h"
#include "media/transcode/video_encoder_factory.h"

namespace xmedia::media {

// Offline transcode job: the E3 slab. Mirrors ffmpeg.c's transcode() loop and
// transcode.cc's TranscodeTask — a synchronous, run-to-completion pipeline
// that does NOT pace against any clock. The input is demuxed, decoded (when
// re-encoding), encoded, and muxed into the output container in one pass.
// TranscodeJob (E3b, at the bottom) wraps that same loop in an owned worker
// thread with cancel + completion, so an async host needs no scheduler of its
// own.
//
// Trim: |start_time| and |duration| implement -ss/-t. When |start_time| > 0,
// the input is seeked before the loop starts (the demuxer's keyframe seek,
// not frame-accurate). |duration| caps the output; packets past start+dur
// are dropped. Either may be zero (no trim).
//
// Progress: |progress_cb| is called after each encoded packet with a 0..100
// ratio based on (processed_time / total_duration). May be null.
//
// Stream selection: SetAudioCodec/SetVideoCodec choose the output encoder.
// Leaving either unset drops that stream (ffmpeg.c's -an / -vn).
//
// Copy mode: SetAudioCodec("copy") / SetVideoCodec("copy") enables stream
// copy (RemuxContainer's path, inlined so trim still works). No decode or
// encode happens for copy streams — packets go straight to the muxer.
struct XMEDIA_MEDIA_EXPORT TranscodeParams {
  // Output path; the container follows the extension (mp4/mkv/adts...).
  // Network outputs (rtmp://...) carry no extension: set |output_format|
  // explicitly ("flv" for RTMP) or the muxer open fails.
  std::string output_path;
  std::string output_format;

  // Trim window. start_time = 0 means from the beginning. duration = 0
  // means to end of file.
  double start_time_seconds = 0.0;
  double duration_seconds = 0.0;
  // When true, a CANCEL still writes the container trailer before returning
  // kCancelled: the partial output stays a playable file. Recording wants
  // this (Stop must finalize); a user-interrupted batch job may not care.
  // False by default, which is ffmpeg.c's behavior — an interrupted write
  // leaves an unrecoverable file.
  bool finalize_on_cancel = false;

  // Container options passed to avformat_write_header (e.g. "movflags" →
  // "+faststart").
  std::vector<std::pair<std::string, std::string>> muxer_options;

  // Pace the job against the wall clock at the input's own timeline.
  // Off by default: the offline job's contract is "as fast as the disk
  // allows", and pacing it would turn a 1-second clip conversion into a
  // 1-second sleep. A live endpoint is the one target that needs the other
  // behaviour -- publishing 3 s of media in 40 ms makes the receiving side
  // drop everything it cannot buffer, so the frames arrive but the stream is
  // unusable. Ignored for live inputs (no timeline to pace against).
  bool realtime = false;

  // Output codec specs. An empty |audio_codec| or |video_codec| drops the
  // stream. "copy" means stream copy (no re-encode).
  struct AudioCodecSpec {
    std::string codec = "aac";  // "copy" or encoder name.
    int bit_rate = 128000;
    int sample_rate = 0;  // 0 = same as input.
    int channels = 0;     // 0 = same as input.
  };
  struct VideoCodecSpec {
    std::string codec = "libx264";  // "copy" or encoder name.
    int bit_rate = 0;               // 0 = CRF-driven when |crf| >= 0.
    int crf = -1;                   // -1 = unused.
    int gop = 0;                    // 0 = default.
    std::string preset;             // libx264 preset.
    // 0,0 = same as input.
    int width = 0;
    int height = 0;
    // 0,0 = same as input frame rate.
    int fps_num = 0;
    int fps_den = 0;

    // Private encoder options (AVDictionary entries handed to
    // avcodec_open2). Hardware encoders are usually unreachable without them:
    // h264_videotoolbox refuses to open at all unless allow_sw=1 on machines
    // with no VT session, and VAAPI needs a device. The same options are
    // offered to every candidate in turn; avcodec_open2 leaves entries it
    // does not recognise in the dictionary, so a VideoToolbox-only option is
    // simply ignored by the software fallback.
    std::vector<std::pair<std::string, std::string>> options;

    // --- E5 encoder selection -------------------------------------------
    // When true (the default), the concrete FFmpeg encoder name is resolved
    // through VideoEncoderFactory instead of handing |codec| to FFmpeg
    // verbatim. That is what gives the hardware factories a production
    // caller: before this existed, nothing outside the unit tests ever
    // touched SelectVideoEncoder(), so asking for hardware was silently a
    // no-op no matter how the flags were set.
    bool use_encoder_factory = true;
    // When true, hardware factories outrank the software one, subject to
    // |hw_mask|. Off by default: a machine without working hardware
    // encoding must behave exactly as before, not fail differently.
    bool prefer_hardware = false;
    HwCodecMask hw_mask = static_cast<HwCodecMask>(HwCodecFlag::kAll);
    // Test seam: replaces the platform's factory list. Empty means "query
    // the platform"; mirrors DefaultRendererFactory::Deps.
    std::vector<base::scoped_refptr<media::ffmpeg::VideoEncoderFactory>>
        factories;
  };
  AudioCodecSpec audio_codec;
  VideoCodecSpec video_codec;

  // --- filter_complex (cloud-vendor parity) ------------------------------
  // An FFmpeg filtergraph applied to the decoded video before encoding, e.g.
  // "scale=1280:720,fps=30" or "drawtext=...". When non-empty the job builds
  // a TranscodeFilterGraph; the encoder is then sized from the graph's OUTPUT
  // geometry (so a scale filter wins over |video_codec.width/height|).
  //
  // Multi-input graphs ("[0:v][1:v]overlay=...") are supported: |filter_inputs|
  // lists local image files (watermark logos) bound to inputs 1..N in order.
  // Empty means "no filtering" — the decode→encode path is unchanged.
  std::string filter_complex;
  std::vector<std::string> filter_inputs;

  // --- T9b verify-seek ---------------------------------------------------
  // When true, the job records input-frame luma signatures during the encode
  // and, after the muxer finalises, seeks the OUTPUT back to each sampled
  // timestamp, decodes one frame per sample, and compares grids. A mismatch
  // fails the job (kVerifyFailed) with the offending frame in the error, and
  // the decoded-back samples + verdict are written to
  // |output_path + ".verify.json"| in either outcome. Off by default: it
  // re-opens and decodes the output, which doubles the video cost on large
  // files.
  bool verify_output_frames = false;
  // Samples checked (evenly spread across the timeline); 0 = all captured
  // frames. Default keeps the readback cost bounded.
  int verify_sample_count = 32;
  // RMS tolerance over the 32x18 luma grid (see dedup::EncodeVerifyParams).
  double verify_tolerance_rms = 8.0;
};

// Progress callback: 0..100 integer. Runs on whichever thread drives the job
// (the caller's thread for Transcode(), the worker for TranscodeJob).
using TranscodeProgressCB = std::function<void(int)>;

// E3b: cooperative cancellation, extended with a cooperative pause (E3c).
// Cancel() is thread-safe and may be called while a job runs on another
// thread; a null token never cancels or pauses, which is what keeps
// Transcode()'s synchronous callers (and every existing test) unchanged.
//
// Pause is cooperative the same way: the worker parks BETWEEN packets, so a
// pause request never aborts in-flight I/O — a blocking network read finishes
// before the park lands (only Cancel() interrupts a blocked read, via the
// AVIO interrupt callback). Cancel() also wakes a parked worker immediately.
class XMEDIA_MEDIA_EXPORT TranscodeCancelToken {
 public:
  void Cancel() {
    cancelled_.store(true, std::memory_order_relaxed);
    // Notify under |mu_|: a waiter between its predicate check and cv_.wait()
    // would otherwise miss the wakeup (lost-wakeup race).
    std::lock_guard<std::mutex> lock(mu_);
    cv_.notify_all();
  }
  bool IsCancelled() const {
    return cancelled_.load(std::memory_order_relaxed);
  }

  // Park the next WaitWhilePaused() until Resume()/Cancel(). Idempotent;
  // safe from any thread (including a progress callback on the worker).
  void Pause() {
    std::lock_guard<std::mutex> lock(mu_);
    paused_ = true;
  }
  void Resume() {
    std::lock_guard<std::mutex> lock(mu_);
    paused_ = false;
    cv_.notify_all();
  }
  bool IsPaused() const {
    std::lock_guard<std::mutex> lock(mu_);
    return paused_;
  }

  // Worker-side gate, called at the packet boundary: blocks while paused and
  // returns as soon as Resume() fires or the token is cancelled. Never blocks
  // on a token nobody paused.
  void WaitWhilePaused() const {
    std::unique_lock<std::mutex> lock(mu_);
    cv_.wait(lock, [this] {
      return !paused_ || cancelled_.load(std::memory_order_relaxed);
    });
  }

  // Interruptible sleep for realtime pacing: returns early (true) if
  // Cancel() fires before |deadline|.
  bool WaitUntilOrCancelled(std::chrono::steady_clock::time_point deadline)
      const {
    std::unique_lock<std::mutex> lock(mu_);
    return cv_.wait_until(lock, deadline, [this] {
      return cancelled_.load(std::memory_order_relaxed);
    });
  }

 private:
  std::atomic<bool> cancelled_{false};
  // Guards |paused_| and the gate. mutable because the worker holds the token
  // as `const TranscodeCancelToken*` and parks through it.
  mutable std::mutex mu_;
  mutable std::condition_variable cv_;
  bool paused_ = false;
};

// Runs the transcode synchronously. Returns OkStatus on success and
// ErrorCode::kCancelled when |cancel| fires. The caller's thread blocks until
// the job completes, fails, or is cancelled.
XMEDIA_MEDIA_EXPORT Status
Transcode(const std::string& input_uri, const TranscodeParams& params,
          TranscodeProgressCB progress_cb = nullptr,
          const TranscodeCancelToken* cancel = nullptr);

// Final status of an async job: OkStatus, or the failure (kCancelled when the
// token fired).
using TranscodeDoneCB = std::function<void(Status)>;

// E3b: the asynchronous entry point. It owns the worker thread, so a host does
// not hand-roll std::thread plus a stop flag -- which is the entire reason it
// exists on top of the synchronous Transcode().
//
// Threading: |progress_cb| and |done_cb| run ON THE WORKER THREAD, in that
// order, and never after Wait() or ~TranscodeJob returns. One job at a time:
// Start() returns false while a previous job is still running.
//
// Cancellation: Cancel() is safe from any thread (including a callback) and
// returns immediately; the worker stops at the next packet boundary, or the
// next AVIO read, and reports ErrorCode::kCancelled. A partially written
// output is left in place -- deleting it is the host's call.
class XMEDIA_MEDIA_EXPORT TranscodeJob {
 public:
  TranscodeJob();
  TranscodeJob(const TranscodeJob&) = delete;
  TranscodeJob& operator=(const TranscodeJob&) = delete;
  ~TranscodeJob();  // Cancel() + Wait(): the worker never outlives the handle.

  // Starts |input_uri| -> |params|.output_path on a worker thread. Returns
  // false if a job is already running. |input_uri| and |params| are copied,
  // so the caller's copies may die as soon as this returns.
  bool Start(const std::string& input_uri, const TranscodeParams& params,
             TranscodeProgressCB progress_cb = nullptr,
             TranscodeDoneCB done_cb = nullptr);

  // Requests cancellation; returns immediately. Safe from any thread.
  void Cancel();

  // Cooperative pause/resume: the worker parks at the next packet boundary
  // (an in-flight blocking read still completes first). No-op before Start()
  // or after the run ended; safe from any thread.
  void Pause();
  void Resume();

  // True while the worker is parked, or a pause has been requested but the
  // worker has not reached its gate yet.
  bool IsPaused() const;

  // Blocks until the worker has exited. Do NOT call it (nor Start()) from
  // inside a callback: that is the very thread it would wait for. NOTE: Wait()
  // does NOT resume a paused job — a host must Resume() (or Cancel()) first or
  // park forever.
  void Wait();

  // True between Start() and the worker's last instruction.
  bool IsRunning() const;

 private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

}  // namespace xmedia::media

#endif  // XMEDIA_MEDIA_TRANSCODE_TRANSCODE_JOB_H_
