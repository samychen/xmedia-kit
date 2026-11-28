include(${CMAKE_SOURCE_DIR}/cmake/XmediaCefApp.cmake)

# examples/ — the SDK usability bar (docs/10 §6): main.cc 行数是 API 易用性
# 度量。headless 只需要 FFmpeg；play_sdl2 还需要 SDL2 后端。
#
# 源文件保持逐个列出（docs/06 §7.6）：两个可执行文件同在一个目录、却在两个
# 不同的开关下，目录成员 ≠ 目标成员，glob 表达不了。

if(XMEDIA_ENABLE_FFMPEG)
  add_executable(headless headless.cc)
  target_link_libraries(headless PRIVATE xmedia::xmedia-kit)
  xmedia_configure_target(headless)

  # docs/10 §12 V2/V8: every code block in README.md and docs/COOKBOOK.md is
  # compiled. The snippets live here rather than only in the markdown so the
  # documentation cannot drift from the frozen surface: a renamed signature
  # turns this target red instead of a user's build. cookbook_smoke.cc carries
  # the entries the other examples do not already exercise; play_sdl2 /
  # pull_frames / headless cover window, event loop and custom sink.
  add_executable(doc_snippets
      doc_snippets/cookbook_smoke.cc)
  target_link_libraries(doc_snippets PRIVATE xmedia::xmedia-kit)
  xmedia_configure_target(doc_snippets)

  # Phase 3: the zero-copy frame-acquisition example. Needs the FFmpeg layer
  # for decode, and shows NativeHandle frames when a hardware factory is
  # enabled, but builds (and prints storage=cpu) without any of them.
  add_executable(pull_frames pull_frames.cc)
  target_link_libraries(pull_frames PRIVATE xmedia::xmedia-kit)
  xmedia_configure_target(pull_frames)
endif()

if(XMEDIA_ENABLE_FFMPEG AND XMEDIA_ENABLE_SDL2)
  add_executable(play_sdl2 play_sdl2.cc)
  target_link_libraries(play_sdl2 PRIVATE xmedia::xmedia-kit xmedia::platform_sdl2)
  xmedia_configure_target(play_sdl2)
endif()

# GLFW backend example. Gated the same way as the backend: built only when
# -DXMEDIA_ENABLE_GLFW=ON AND glfw3 was found (the TARGET guard avoids a hard
# configure error when the option is on but the library is missing -- the
# backend's WARNING already explained that). xmedia::platform_glfw propagates
# the glfw3 include path and library.
if(XMEDIA_ENABLE_GLFW AND TARGET xmedia::platform_glfw)
  add_executable(play_glfw play_glfw.cc)
  target_link_libraries(play_glfw PRIVATE xmedia::xmedia-kit xmedia::platform_glfw)
  xmedia_configure_target(play_glfw)
endif()

# EGL backend example. Same gating shape as GLFW. Not buildable on macOS (no
# EGL dev libraries); see play_egl.cc's header for the Linux-only caveats.
if(XMEDIA_ENABLE_EGL AND TARGET xmedia::platform_egl)
  add_executable(play_egl play_egl.cc)
  target_link_libraries(play_egl PRIVATE xmedia::xmedia-kit xmedia::platform_egl)
  xmedia_configure_target(play_egl)
endif()

# base/* 子系统的教学/对照 demo 统一收在 examples/base/ 下，目录结构与源码树
# base/ 对齐（examples/base/memory 对应 base/memory，依此类推）。纯 base 的 demo
# 在此处用 add_subdirectory(base) 引入，具体目标登记在 examples/base/CMakeLists.txt。
# 新增纯 base 的 demo 时，先建 examples/base/<subsystem>/ 子目录、把
# <subsystem>_demo.cc 放进去，再到 examples/base/CMakeLists.txt 按既有形式登记一个
# add_executable。需要 FFmpeg/SDL/GL 等宿主能力的 demo 仍保留在 examples/ 顶层
# （见上方 headless / play_* 等）。
add_subdirectory(base)

# HTML → 视频离线烘焙（对齐 heygen-com/hyperframes 同名工具）：CEF OSR VT
# bake 时钟 → GlElementComposer 元素拆纹理 → GlScene 合成 → 读回 → 编码封装。
# CEF 子进程契约：macOS 上 POST_BUILD 组装 .app bundle（共享函数），ctest 从
# bundle 内启动。
if(XMEDIA_ENABLE_FFMPEG AND XMEDIA_HAS_CEF AND TARGET xmedia::platform_glfw)
  # html_bake_video_layer.cc 是 <video> 原生层的实现（建层 / 逐帧喂帧），
  # 从 html_bake.cc 拆出——那部分与 CEF 生命周期、VT 时钟、元素拆纹理、
  # 编码封装不共享状态，拆开让主文件回到可控长度。
  add_executable(html_bake
      html_bake.cc
      html_bake_args.cc
      html_bake_video_layer.cc
      html_bake_lottie_layer.cc
      ${CMAKE_SOURCE_DIR}/media/transcode/video_element_source.cc)
  target_link_libraries(html_bake PRIVATE xmedia::xmedia-kit
      xmedia::platform_glfw xmedia::cef xmedia::transcode
      $<$<BOOL:${XMEDIA_HAS_LOTTIE}>:xmedia::lottie>)
  target_include_directories(html_bake SYSTEM PRIVATE ${FFmpeg_INCLUDE_DIRS})
  if(APPLE)
    # __RESTRICT 段：dyld 对 restricted 进程忽略 DYLD_* 环境变量。本机其他
    # 项目（同名 libavformat.61.dylib 的旧构建）的全局 DYLD_LIBRARY_PATH
    # 会按叶子文件名遮蔽自建 FFmpeg（符号缺失直接 abort）——本二进制以
    # 绝对安装名链接 tools/build/lib，靠 __RESTRICT 免疫外部 DYLD 设置。
    target_link_options(html_bake PRIVATE
        "-Wl,-sectcreate,__RESTRICT,__restrict,/dev/null")
  endif()
  xmedia_configure_target(html_bake)
  xmedia_assemble_cef_app(html_bake)
endif()
