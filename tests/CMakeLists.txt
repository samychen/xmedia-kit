include(GoogleTest)

function(xmedia_add_unittest name)
  cmake_parse_arguments(PARSE_ARGV 1 T "" "" "SOURCES;DEPS")
  add_executable(${name} ${T_SOURCES})
  # gtest_main carries GTest::gtest in its INTERFACE, and base_test_support
  # carries xmedia::base: naming both sides again made ld report "ignoring
  # duplicate libraries" on every test link.
  target_link_libraries(${name} PRIVATE ${T_DEPS} GTest::gtest_main)
  target_include_directories(${name} PRIVATE ${CMAKE_SOURCE_DIR})
  xmedia_configure_target(${name})
  gtest_discover_tests(${name} PROPERTIES TIMEOUT 120)
endfunction()

# ---- shared fakes ----
# Test doubles used by more than one suite: a scripted demuxer stream and the
# resource that hands it out, scriptable decoder factories, the two sinks, and
# the renderer client. One directory, one target, so tests/support/ is globbed
# (docs/06 §7.6). This is its own target rather than part of xmedia_media so that
# no fake can ever reach a shipped binary -- the same reason base/ keeps
# xmedia_base_test_support separate.
file(GLOB XMEDIA_TEST_SUPPORT_SOURCES CONFIGURE_DEPENDS
    "${CMAKE_CURRENT_SOURCE_DIR}/support/*.cc")
add_library(xmedia_media_test_support ${XMEDIA_TEST_SUPPORT_SOURCES})
add_library(xmedia::media_test_support ALIAS xmedia_media_test_support)
target_include_directories(xmedia_media_test_support PUBLIC
    $<BUILD_INTERFACE:${CMAKE_SOURCE_DIR}>)
target_link_libraries(xmedia_media_test_support PUBLIC xmedia::media)
xmedia_configure_target(xmedia_media_test_support)

# Source listing (docs/06 §7.6): every directory under unit/ is globbed now.
# The rule is the one the library directories already follow -- all the .cc in
# a directory must belong to the same target -- so "one directory, one glob"
# holds and a new *_unittest.cc is picked up with no edit here.
#
# unit/media_filters/ used to be the exception, and it was the last explicit
# list in the tree. It held media_unittests' portable suites beside the
# FFmpeg-only ones that only media_ffmpeg_unittests may compile, so a glob
# there would have dragged those into the no-ffmpeg gate (G2) and the
# directory had to be written out file by file. The suites now sit where what
# they link does: the core media ones stay in unit/media_filters/ and land in
# xmedia_media, the FFmpeg ones moved to unit/media_ffmpeg/, and the offline
# transcode ones to unit/media_transcode/ beside the xmedia_transcode sources.
#
# Membership is by TARGET, not by subject. pipeline_throttle/track/text read
# real containers under tests/testdata/, so they need the FFmpeg target even
# though what they exercise is core media -- splitting by subject would have
# put them in the wrong binary.

include(${CMAKE_SOURCE_DIR}/cmake/XmediaCefApp.cmake)

if(XMEDIA_BUILD_TESTS)
# ---- base ----
file(GLOB XMEDIA_BASE_UNITTEST_SOURCES CONFIGURE_DEPENDS
    "${CMAKE_CURRENT_SOURCE_DIR}/unit/base/*.cc")
xmedia_add_unittest(base_unittests
    SOURCES ${XMEDIA_BASE_UNITTEST_SOURCES}
    DEPS xmedia::base_test_support)

# ---- media ----
file(GLOB XMEDIA_MEDIA_UNITTEST_SOURCES CONFIGURE_DEPENDS
    "${CMAKE_CURRENT_SOURCE_DIR}/unit/media_base/*.cc"
    "${CMAKE_CURRENT_SOURCE_DIR}/unit/media_filters/*.cc"
    # unit/media_gl/: what needs media/gl but NOT a GL context -- the sink's
    # routing, which is decided before any context exists. The suites that do
    # need pixels stay in unit/gl/ under the GLFW gate.
    "${CMAKE_CURRENT_SOURCE_DIR}/unit/media_gl/*.cc")
xmedia_add_unittest(media_unittests
    SOURCES ${XMEDIA_MEDIA_UNITTEST_SOURCES}
    DEPS xmedia::media_test_support xmedia::base_test_support)
# xmedia::media is not named here on purpose: media_test_support carries it in its
# INTERFACE, and naming both sides again makes ld report "ignoring duplicate
# libraries" on this link -- the same lesson the function comment above records
# for base_test_support.

# ---- player: the SDK facade. xmedia::player links xmedia::media PUBLIC, so the
# media types this suite needs come along without being listed twice.
file(GLOB XMEDIA_PLAYER_UNITTEST_SOURCES CONFIGURE_DEPENDS
    "${CMAKE_CURRENT_SOURCE_DIR}/unit/player/*.cc")
xmedia_add_unittest(player_unittests
    SOURCES ${XMEDIA_PLAYER_UNITTEST_SOURCES}
    DEPS xmedia::player xmedia::base_test_support)
# prepare_autostart_unittest.cc prepares a REAL container, so it needs the
# testdata directory resolved at compile time -- ctest runs from the build
# tree, where a relative "tests/testdata/..." does not exist. Same macro the
# media/ffmpeg suites use, and the same reason: the working directory of a
# test is not a thing a test may depend on.
target_compile_definitions(player_unittests PRIVATE
    XMEDIA_TESTDATA_DIR="${CMAKE_SOURCE_DIR}/tests/testdata")

# ---- platform/sdl2: CPU-side pieces of the SDL2 backend (the text
# rasterizer). Runs headless; the GL presentation itself has no window in CI.
if(XMEDIA_ENABLE_SDL2)
  file(GLOB XMEDIA_SDL2_UNITTEST_SOURCES CONFIGURE_DEPENDS
      "${CMAKE_CURRENT_SOURCE_DIR}/unit/sdl2/*.cc")
  xmedia_add_unittest(sdl2_unittests
      SOURCES ${XMEDIA_SDL2_UNITTEST_SOURCES}
      DEPS xmedia::platform_sdl2)
endif()

# ---- player/qt: the Qt facade. Qt Core only -- the model carries no widget,
# so this needs no screen and CI can run it.
#
# It links xmedia::qtfacade rather than compiling player/qt/timeline_model.cc
# directly: the test then exercises the same object the host links, and a
# header/source drift inside the library cannot hide behind a second copy.
#
# Deliberately NOT built through xmedia_add_unittest(): that helper ends in
# xmedia_configure_target(), which adds -fno-rtti, and moc's generated casts
# need RTTI -- the same reason the facade and the app skip it, see the header
# comment in player/qt/CMakeLists.txt. The ABI macros still have to match,
# so the one call that is safe is the one that only defines macros.
if(XMEDIA_BUILD_QT_FACADE)
  # Every Qt module the FACADE links, not the ones this test uses: linking
  # xmedia::qtfacade makes CMake evaluate its INTERFACE link libraries, and
  # Qt6::Quick's own interface mentions Qt6::QmlIntegration -- an imported
  # target that only exists if Quick was found. Finding Core alone fails at
  # GENERATE time with "Target Qt6::QmlIntegration not found", which is a
  # confusing error for a test that includes nothing but Core headers.
  # (The test still needs no screen: none of these are instantiated.)
  find_package(Qt6 6.4 REQUIRED COMPONENTS Core Gui Quick OpenGL)
  file(GLOB XMEDIA_QT_UNITTEST_SOURCES CONFIGURE_DEPENDS
      "${CMAKE_CURRENT_SOURCE_DIR}/unit/qt/*.cc")
  # The header is listed as a source on purpose: AUTOMOC finds the Q_OBJECT it
  # must run on by looking for a header beside each source file, and here the
  # header lives in player/qt/ while the test lives in unit/qt/. Naming
  # it explicitly is what makes the moc step happen at all -- without it the
  # link fails with "missing vtable for TimelineModel", which says nothing
  # about the real cause.
  add_executable(qt_unittests
      ${XMEDIA_QT_UNITTEST_SOURCES}
      "${CMAKE_SOURCE_DIR}/player/qt/timeline_model.h")
  target_link_libraries(qt_unittests PRIVATE
      Qt6::Core GTest::gtest_main xmedia::qtfacade)
  target_include_directories(qt_unittests PRIVATE ${CMAKE_SOURCE_DIR})
  xmedia_configure_abi_definitions(qt_unittests)
  # Target-scoped rather than directory-scoped: the other suites in this
  # directory have no Q_OBJECT and no Qt dependency, so AUTOMOC belongs to the
  # one target that needs it.
  set_target_properties(qt_unittests PROPERTIES AUTOMOC ON)
  gtest_discover_tests(qt_unittests PROPERTIES TIMEOUT 120)
endif()

# ---- render/gl: the one suite that looks at pixels. Gated on GLFW because a
# GL context has to come from somewhere, and GLFW is the only backend this tree
# can build against without a display server: the tests create a HIDDEN window,
# render into it, and read the back buffer back before any swap. That is the
# only way to catch an orientation error -- every call in a flip bug succeeds.
#
# Gated rather than always-on for the same reason the GLFW backend itself is:
# a host without glfw3 has no context to hand over, and a test that cannot run
# there would have to be skipped anyway. Where it does build, it runs
# unskipped.
if(XMEDIA_ENABLE_GLFW)
  file(GLOB XMEDIA_GL_UNITTEST_SOURCES CONFIGURE_DEPENDS
      "${CMAKE_CURRENT_SOURCE_DIR}/unit/gl/*.cc")
  xmedia_add_unittest(gl_unittests
      SOURCES ${XMEDIA_GL_UNITTEST_SOURCES}
      # platform_hwimport for gl_hw_import_unittest.cc, which builds a real
      # CVPixelBuffer to import from. A test that faked the buffer would prove
      # the plumbing and not the import, and the import is the part with an
      # orientation to get wrong.
      DEPS xmedia::platform_glfw xmedia::platform_hwimport)
  if(APPLE)
    # The test allocates the pixel buffer itself, so it needs the framework
    # rather than only the library that wraps it: hwimport links these
    # PRIVATE, which is right for the library and not enough for a caller that
    # calls CVPixelBufferCreate directly.
    target_link_libraries(gl_unittests PRIVATE
        "-framework CoreVideo" "-framework IOSurface" "-framework CoreFoundation")
  endif()
  if(UNIX AND NOT APPLE)
    # egl_dmabuf_import_unittest.cc drives the production EGL importer over an
    # EGL context of its own: it needs the EGL SDK headers and the EglGLContext
    # adapter from the EGL backend target, both gated like the importer itself.
    find_package(EGL QUIET)
    if(EGL_FOUND AND XMEDIA_ENABLE_EGL)
      target_link_libraries(gl_unittests PRIVATE EGL::EGL xmedia::platform_egl)
    endif()
  endif()
endif()

# ---- media + curl: the libcurl HTTP(S) data source, opt-in with the
# XMEDIA_ENABLE_CURL build. The suites drive a real loopback HTTP server
# (tests/support/local_http_server.h) so the Range/keep-alive/abort semantics
# are observed through actual sockets.
if(XMEDIA_ENABLE_CURL)
  file(GLOB XMEDIA_MEDIA_CURL_UNITTEST_SOURCES CONFIGURE_DEPENDS
      "${CMAKE_CURRENT_SOURCE_DIR}/unit/media_curl/*.cc")
  xmedia_add_unittest(media_curl_unittests
      SOURCES ${XMEDIA_MEDIA_CURL_UNITTEST_SOURCES}
      DEPS xmedia::curl xmedia::media_test_support
           xmedia::base_test_support)
endif()

# ---- NVIDIA NVDEC end-to-end: real decode, real interop, real bytes. Built
# only where all three SDKs exist (Linux + GLFW context + FFmpeg with NVDEC);
# the suites themselves skip when the host has no CUDA device, so a capable
# machine gets red-on-regression while CI without a GPU skips with reasons.
if(XMEDIA_ENABLE_FFMPEG AND XMEDIA_ENABLE_GLFW AND UNIX AND NOT APPLE)
  file(GLOB XMEDIA_GL_CUDA_UNITTEST_SOURCES CONFIGURE_DEPENDS
      "${CMAKE_CURRENT_SOURCE_DIR}/unit/gl_cuda/*.cc")
  xmedia_add_unittest(cuda_nvdec_unittests
      SOURCES ${XMEDIA_GL_CUDA_UNITTEST_SOURCES}
              # GlTestWindow lives in unit/gl/ (globbed into gl_unittests);
              # this suite needs the same helper, named explicitly here.
              "${CMAKE_CURRENT_SOURCE_DIR}/unit/gl/gl_test_context.cc"
      DEPS xmedia::ffmpeg xmedia::platform_glfw xmedia::platform_hwimport)
  target_compile_definitions(cuda_nvdec_unittests PRIVATE
      XMEDIA_TESTDATA_DIR="${CMAKE_SOURCE_DIR}/tests/testdata")
  target_include_directories(cuda_nvdec_unittests SYSTEM PRIVATE
      ${FFmpeg_INCLUDE_DIRS})
  if(XMEDIA_CUDA_INCLUDE_DIR)
    target_include_directories(cuda_nvdec_unittests PRIVATE
        "${XMEDIA_CUDA_INCLUDE_DIR}")
  endif()
endif()

# ---- media + FFmpeg: real containers, labelled needs-ffmpeg so the
# no-ffmpeg gate (design goal G2) skips them.
if(XMEDIA_ENABLE_FFMPEG)
  file(GLOB XMEDIA_MEDIA_FFMPEG_UNITTEST_SOURCES CONFIGURE_DEPENDS
      "${CMAKE_CURRENT_SOURCE_DIR}/unit/media_ffmpeg/*.cc")
  xmedia_add_unittest(media_ffmpeg_unittests
      SOURCES ${XMEDIA_MEDIA_FFMPEG_UNITTEST_SOURCES}
      # xmedia::ffmpeg is named here directly. It used to arrive through
      # xmedia::transcode, which this target no longer links now that the
      # transcode suites have the binary below to themselves.
      DEPS xmedia::ffmpeg xmedia::media_test_support
           xmedia::base_test_support)
  target_compile_definitions(media_ffmpeg_unittests PRIVATE
      XMEDIA_TESTDATA_DIR="${CMAKE_SOURCE_DIR}/tests/testdata")
  # The vendor headers are PRIVATE to xmedia_ffmpeg; tests that touch
  # AVFrame fields need them explicitly, and pinned-prefix headers beat
  # whatever /usr/local/include happens to hold.
  target_include_directories(media_ffmpeg_unittests SYSTEM PRIVATE
      ${FFmpeg_INCLUDE_DIRS})

  # ---- offline transcode: its own binary, mirroring xmedia_transcode being a
  # target of its own. These suites name media/transcode/ headers only and use
  # no tests/support fixtures, which is why media_test_support is not named --
  # and xmedia::ffmpeg is not named either, because xmedia::transcode carries
  # it PUBLIC; listing both sides is what makes ld report "ignoring duplicate
  # libraries" (see the helper's header).
  file(GLOB XMEDIA_MEDIA_TRANSCODE_UNITTEST_SOURCES CONFIGURE_DEPENDS
      "${CMAKE_CURRENT_SOURCE_DIR}/unit/media_transcode/*.cc")
  xmedia_add_unittest(media_transcode_unittests
      SOURCES ${XMEDIA_MEDIA_TRANSCODE_UNITTEST_SOURCES}
      DEPS xmedia::transcode xmedia::base_test_support)
  target_compile_definitions(media_transcode_unittests PRIVATE
      XMEDIA_TESTDATA_DIR="${CMAKE_SOURCE_DIR}/tests/testdata")
  target_include_directories(media_transcode_unittests SYSTEM PRIVATE
      ${FFmpeg_INCLUDE_DIRS})

  # ---- CEF OSR：HTML 组合层冒烟（gated：XMEDIA_HAS_CEF=0 时占位套件） ----
  if(XMEDIA_HAS_CEF)
    file(GLOB XMEDIA_CEF_UNITTEST_SOURCES CONFIGURE_DEPENDS
        "${CMAKE_CURRENT_SOURCE_DIR}/unit/media_cef/*.cc")
    add_executable(media_cef_smoke ${XMEDIA_CEF_UNITTEST_SOURCES})
    target_link_libraries(media_cef_smoke PRIVATE xmedia::cef
        GTest::gtest_main)
    target_include_directories(media_cef_smoke PRIVATE ${CMAKE_SOURCE_DIR})
    target_compile_definitions(media_cef_smoke PRIVATE
        XMEDIA_TESTDATA_DIR="${CMAKE_SOURCE_DIR}/tests/testdata")
    xmedia_configure_target(media_cef_smoke)
    add_dependencies(media_cef_smoke xmedia_cef_helper)

    # POST_BUILD：.app bundle 组装走共享函数（示例 html_bake 同款）。
    xmedia_assemble_cef_app(media_cef_smoke)
    set(_CEFSMOKE_BIN
        "$<TARGET_FILE_DIR:media_cef_smoke>/media_cef_smoke.app/Contents/MacOS/media_cef_smoke")

    # 测试从 .app 内运行（CEF macOS 子进程在 bundle 内解析路径）。
    # 不用 gtest_discover：延迟符号在 --gtest_list_tests 探针下崩。
    add_test(NAME cef_html_layer_smoke COMMAND "${_CEFSMOKE_BIN}")
    set_tests_properties(cef_html_layer_smoke PROPERTIES TIMEOUT 120
        ENVIRONMENT "XMEDIA_CEF_ROOT=${XMEDIA_CEF_ROOT}")

    # ---- html_bake：HTML → 视频离线烘焙端到端（VT bake 时钟 + 元素拆
    # 纹理合成 + 编码封装）。目标在 examples/ 定义（同 bundle 组装）；
    # 这里只登记测试。
    if(TARGET html_bake)
      add_test(NAME html_bake_smoke
          COMMAND ${XMEDIA_PYTHON3}
              "${CMAKE_SOURCE_DIR}/tests/unit/bake_retry.py"
              "${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/html_bake.app/Contents/MacOS/html_bake"
              --url "file://${CMAKE_SOURCE_DIR}/tests/testdata/smoke.html"
              --out "${CMAKE_BINARY_DIR}/html_bake_smoke_out.mkv"
              --seconds 0.5 --fps 10)
      set_tests_properties(html_bake_smoke PROPERTIES TIMEOUT 180 RUN_SERIAL true
          ENVIRONMENT "XMEDIA_CEF_ROOT=${XMEDIA_CEF_ROOT}")
    endif()
  endif()

  # ---- hf_tts/hf_compose 链路冒烟（纯 Python）：本地 HTTP mock 充当 TTS
  # 服务（固定 wav 字节），不依赖 say/网络——http provider、类型聚合
  # （stats 无 text 不漏旁白）、幂等复跑、compose 拟合与 <audio> 发射。
  find_program(XMEDIA_PYTHON3 python3)
  if(XMEDIA_ENABLE_FFMPEG AND XMEDIA_PYTHON3)
    add_test(NAME hf_tts_smoke
        COMMAND ${XMEDIA_PYTHON3}
            "${CMAKE_SOURCE_DIR}/tests/unit/hf_tts_smoke.py")
    set_tests_properties(hf_tts_smoke PROPERTIES TIMEOUT 120)

    # ---- hf_studio：契约页预览驱动注入冒烟（chrome/幂等/契约语义不变）。
    add_test(NAME hf_studio_smoke
        COMMAND ${XMEDIA_PYTHON3}
            "${CMAKE_SOURCE_DIR}/tests/unit/hf_studio_smoke.py")
    set_tests_properties(hf_studio_smoke PROPERTIES TIMEOUT 120)

    # ---- hf_keyframes：关键帧增强的兼容性门（旧 spec 逐字节不变）。
    add_test(NAME hf_keyframes_smoke
        COMMAND ${XMEDIA_PYTHON3}
            "${CMAKE_SOURCE_DIR}/tests/unit/hf_keyframes_smoke.py")
    set_tests_properties(hf_keyframes_smoke PROPERTIES TIMEOUT 30)

    add_test(NAME hf_studio_bake_fallback_smoke
        COMMAND ${XMEDIA_PYTHON3}
            "${CMAKE_SOURCE_DIR}/tests/unit/hf_studio_bake_fallback_smoke.py")
    set_tests_properties(hf_studio_bake_fallback_smoke PROPERTIES TIMEOUT 30)

    add_test(NAME hf_pw_bake_smoke
        COMMAND ${XMEDIA_PYTHON3}
            "${CMAKE_SOURCE_DIR}/tests/unit/hf_pw_bake_smoke.py")
    set_tests_properties(hf_pw_bake_smoke PROPERTIES TIMEOUT 180)

    add_test(NAME hf_digital_human_smoke
        COMMAND ${XMEDIA_PYTHON3}
            "${CMAKE_SOURCE_DIR}/tests/unit/hf_digital_human_smoke.py")
    set_tests_properties(hf_digital_human_smoke PROPERTIES TIMEOUT 120)

    add_test(NAME hf_lottie_scene_smoke
        COMMAND ${XMEDIA_PYTHON3}
            "${CMAKE_SOURCE_DIR}/tests/unit/hf_lottie_scene_smoke.py")
    set_tests_properties(hf_lottie_scene_smoke PROPERTIES TIMEOUT 120)

    # ---- gallery：示例库每个 spec 走 compose + validate。纯 Python，不需要
    # 烘焙二进制，所以和 hf_tts/hf_ai 同处（不随 html_bake 一起消失）——
    # 示例库烂掉 = 生态门面烂掉，这条该在最普通的构建里就守着。
    add_test(NAME gallery_smoke
        COMMAND ${XMEDIA_PYTHON3}
            "${CMAKE_SOURCE_DIR}/tests/unit/gallery_smoke.py")
    set_tests_properties(gallery_smoke PROPERTIES TIMEOUT 180 RUN_SERIAL true)

    # ---- hf_ai：ASR 分段字幕 / 素材导入 / Agent 规则 / MCP stdio /
    # Ask AI HTTP 闭环冒烟（临时端口自起自停，不依赖 8120 常驻服务）。
    add_test(NAME hf_ai_smoke
        COMMAND ${XMEDIA_PYTHON3}
            "${CMAKE_SOURCE_DIR}/tests/unit/hf_ai_smoke.py")
    set_tests_properties(hf_ai_smoke PROPERTIES TIMEOUT 240)


    # ---- 以下三条要真的烘焙，因此只在 html_bake 目标存在时注册。
    # 条件与上面的 html_bake_smoke 一致：CEF 关掉时 html_bake 不存在，
    # 注册了也只会红——而且是"找不到二进制"这种与被测代码无关的红。
    if(TARGET html_bake)
      # 视频素材元素全链（FFmpeg 原生解码合成 + 帧推进 + 帧精度，
      # RUN_SERIAL 串行——CEF 烘焙重负载）。
      add_test(NAME hf_video_scene_smoke
          COMMAND ${XMEDIA_PYTHON3}
              "${CMAKE_SOURCE_DIR}/tests/unit/hf_video_scene_smoke.py")
      set_tests_properties(hf_video_scene_smoke PROPERTIES TIMEOUT 300
          RUN_SERIAL true)

      # 时间轴片段切割的渲染侧闭环（video_from → data-media-start →
      # 烘焙帧对位；RUN_SERIAL 同 CEF 重负载）。
      add_test(NAME hf_split_scene_smoke
          COMMAND ${XMEDIA_PYTHON3}
              "${CMAKE_SOURCE_DIR}/tests/unit/hf_split_scene_smoke.py")
      set_tests_properties(hf_split_scene_smoke PROPERTIES TIMEOUT 300
          RUN_SERIAL true)

      # xmedia CLI：doctor + init + render 一条命令全链。
      add_test(NAME xmedia_cli_smoke
          COMMAND ${XMEDIA_PYTHON3}
              "${CMAKE_SOURCE_DIR}/tests/unit/xmedia_cli_smoke.py")
      set_tests_properties(xmedia_cli_smoke PROPERTIES TIMEOUT 300
          RUN_SERIAL true)
    endif()
  endif()

  # ---- lottie：时钟映射单测（渲染路径经 html_bake_smoke 覆盖）。
  if(XMEDIA_HAS_LOTTIE)
    file(GLOB XMEDIA_LOTTIE_UNITTEST_SOURCES CONFIGURE_DEPENDS
        "${CMAKE_CURRENT_SOURCE_DIR}/unit/media_lottie/*.cc")
    xmedia_add_unittest(lottie_unittests
        SOURCES ${XMEDIA_LOTTIE_UNITTEST_SOURCES}
        DEPS xmedia::lottie xmedia::base_test_support)
  endif()

  # ---- player + FFmpeg: the opt-in transcode entry on the Player API
  # surface (xmedia_player_transcode). Its own binary for the same reason as
  # media_transcode_unittests -- and because unit/player/ stays globbed into
  # player_unittests, which must keep linking without the transcode target.
  file(GLOB XMEDIA_PLAYER_FFMPEG_UNITTEST_SOURCES CONFIGURE_DEPENDS
      "${CMAKE_CURRENT_SOURCE_DIR}/unit/player_ffmpeg/*.cc")
  xmedia_add_unittest(player_ffmpeg_unittests
      SOURCES ${XMEDIA_PLAYER_FFMPEG_UNITTEST_SOURCES}
      DEPS xmedia::player_transcode xmedia::base_test_support)
  target_compile_definitions(player_ffmpeg_unittests PRIVATE
      XMEDIA_TESTDATA_DIR="${CMAKE_SOURCE_DIR}/tests/testdata")
  target_include_directories(player_ffmpeg_unittests SYSTEM PRIVATE
      ${FFmpeg_INCLUDE_DIRS})
endif()
endif()

# ---- fuzz targets (Phase 4.5 / G8) -----------------------------------------
# The harness (fuzz_demuxer.cc) is shared by two drivers: the libFuzzer binary
# (coverage-guided, for CI on Linux and long local runs -- needs a clang with
# the libFuzzer runtime, feature-tested below) and a standalone deterministic
# mutator driver (fixed-seed mutations over the seed corpus, no runtime
# dependency, runs under the asan/tsan presets like any test). Corpus seeds
# are real containers under fuzz/seeds/ and grow in-repo.
if(XMEDIA_BUILD_FUZZ AND XMEDIA_ENABLE_FFMPEG)
  include(CheckCXXSourceCompiles)
  set(CMAKE_REQUIRED_FLAGS "-fsanitize=fuzzer")
  check_cxx_source_compiles("int main(){return 0;}"
      XMEDIA_HAVE_LIBFUZZER_RUNTIME)
  unset(CMAKE_REQUIRED_FLAGS)

  add_executable(xmedia_fuzz_demuxer fuzz/fuzz_demuxer.cc)
  target_include_directories(xmedia_fuzz_demuxer PRIVATE
      $<BUILD_INTERFACE:${CMAKE_SOURCE_DIR}>)
  target_link_libraries(xmedia_fuzz_demuxer PRIVATE xmedia::ffmpeg)
  target_compile_definitions(xmedia_fuzz_demuxer PRIVATE
      XMEDIA_TESTDATA_DIR="${CMAKE_SOURCE_DIR}/tests/testdata")
  xmedia_configure_target(xmedia_fuzz_demuxer)

  # The harness has no main(); the two drivers link it separately. The
  # libFuzzer binary may be EXCLUDE_FROM_ALL (no runtime on this host), so the
  # standalone compiles the source itself rather than sharing an object.
  add_executable(xmedia_fuzz_demuxer_standalone
      fuzz/fuzz_standalone_main.cc fuzz/fuzz_demuxer.cc)
  target_include_directories(xmedia_fuzz_demuxer_standalone PRIVATE
      $<BUILD_INTERFACE:${CMAKE_SOURCE_DIR}>)
  target_link_libraries(xmedia_fuzz_demuxer_standalone PRIVATE
      xmedia::ffmpeg)
  target_compile_definitions(xmedia_fuzz_demuxer_standalone PRIVATE
      XMEDIA_TESTDATA_DIR="${CMAKE_SOURCE_DIR}/tests/testdata"
      XMEDIA_SEEDS_DIR="${CMAKE_CURRENT_SOURCE_DIR}/fuzz/seeds")
  xmedia_configure_target(xmedia_fuzz_demuxer_standalone)

  if(XMEDIA_HAVE_LIBFUZZER_RUNTIME)
    target_compile_options(xmedia_fuzz_demuxer PRIVATE -fsanitize=fuzzer)
    target_link_options(xmedia_fuzz_demuxer PRIVATE -fsanitize=fuzzer)
  else()
    message(STATUS "libFuzzer runtime unavailable; building the standalone "
                   "fuzz driver only (CI Linux has the runtime)")
    set_target_properties(xmedia_fuzz_demuxer PROPERTIES EXCLUDE_FROM_ALL ON)
  endif()
endif()
