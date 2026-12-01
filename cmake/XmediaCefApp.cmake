# XmediaCefApp.cmake — CEF macOS .app bundle 组装（CEF 子进程契约）。
#
# macOS 的 CEF 子进程（renderer/GPU/network）要求宿主是 .app bundle：
# 框架加载、Helper 解析、Resources 定位都在 bundle 内完成（dyld 两级
# 命名空间不做 dynamic_lookup）。所有要在 macOS 上跑 CEF 的目标——
# 测试二进制、示例——都经这个函数组装：
#
#   <target>.app/
#     Contents/Info.plist + Contents/MacOS/<target>            ← 主 bundle
#     Contents/Frameworks/Chromium Embedded Framework.framework
#     Contents/Frameworks/<target> Helper[ (GPU/Renderer/...)].app
#
# 单二进制子进程模型：main() 拦截 --type= 并委托 CefExecuteProcess，
# 每个 Helper 二进制都是主二进制的拷贝。CEF 150 的 macOS distro 按
# CEF_HELPER_APP_SUFFIXES 解析 Renderer/GPU 等专属 Helper；只放一个
# 通用 Helper 会让 renderer 起不来（OnLoadError ERR_ABORTED、无首帧）。
# 资源不单独拷：icudtl.dat/*.pak 在 framework 的 Resources/ 里（随
# framework 目录整棵拷贝），运行时 resources_dir_path 指向该目录。
#
# 不用 MACOSX_BUNDLE 属性：CMAKE_RUNTIME_OUTPUT_DIRECTORY 与 bundle 路径
# 冲突，MacOS 目录会空（实测）。add_test 指向 bundle 内的二进制。
#
# 调用前提：XMEDIA_CEF_ROOT 已由 media/CMakeLists.txt 解析且
# XMEDIA_HAS_CEF=1。

function(xmedia_assemble_cef_app target)
  if(NOT APPLE)
    return()
  endif()
  if(NOT XMEDIA_HAS_CEF)
    message(FATAL_ERROR "xmedia_assemble_cef_app(${target}) without XMEDIA_HAS_CEF")
  endif()
  set(_app "$<TARGET_FILE_DIR:${target}>/${target}.app")
  set(_bin "${_app}/Contents/MacOS/${target}")
  set(_fw "${_app}/Contents/Frameworks")

  # CEF 150 follows the standard macOS multi-helper layout. The browser
  # process resolves the base Helper via browser_subprocess_path, then asks
  # Chromium for suffixed helpers (Renderer/GPU/...). Missing bundles/plists
  # make those subprocesses fail to launch; the visible symptom is
  # OnLoadError(ERR_ABORTED) with no OSR first frame.
  set(_plist_dir "${CMAKE_CURRENT_BINARY_DIR}/cef_bundle/${target}")
  file(MAKE_DIRECTORY "${_plist_dir}")
  file(WRITE "${_plist_dir}/Info.plist"
"<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n\
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n\
<plist version=\"1.0\"><dict>\n\
<key>CFBundleDevelopmentRegion</key><string>en</string>\n\
<key>CFBundleExecutable</key><string>${target}</string>\n\
<key>CFBundleIdentifier</key><string>com.xmedia.${target}</string>\n\
<key>CFBundleInfoDictionaryVersion</key><string>6.0</string>\n\
<key>CFBundleName</key><string>${target}</string>\n\
<key>CFBundlePackageType</key><string>APPL</string>\n\
<key>CFBundleVersion</key><string>1.0</string>\n\
<key>LSMinimumSystemVersion</key><string>12.0</string>\n\
<key>NSPrincipalClass</key><string>NSApplication</string>\n\
<key>NSSupportsAutomaticGraphicsSwitching</key><true/>\n\
</dict></plist>\n")

  # Format matches CEF_HELPER_APP_SUFFIXES: name suffix + bundle-id suffix.
  set(_helper_suffixes
      "::"
      " (Alerts):.alerts"
      " (GPU):.gpu"
      " (Plugin):.plugin"
      " (Renderer):.renderer")
  foreach(_helper IN LISTS _helper_suffixes)
    string(REPLACE ":" ";" _helper_parts "${_helper}")
    list(GET _helper_parts 0 _name_suffix)
    list(GET _helper_parts 1 _id_suffix)
    set(_helper_name "${target} Helper${_name_suffix}")
    set(_helper_plist "${_plist_dir}/Helper${_id_suffix}-Info.plist")
    file(WRITE "${_helper_plist}"
"<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n\
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n\
<plist version=\"1.0\"><dict>\n\
<key>CFBundleDevelopmentRegion</key><string>en</string>\n\
<key>CFBundleExecutable</key><string>${_helper_name}</string>\n\
<key>CFBundleIdentifier</key><string>com.xmedia.${target}.helper${_id_suffix}</string>\n\
<key>CFBundleInfoDictionaryVersion</key><string>6.0</string>\n\
<key>CFBundleName</key><string>${_helper_name}</string>\n\
<key>CFBundlePackageType</key><string>APPL</string>\n\
<key>CFBundleVersion</key><string>1.0</string>\n\
<key>LSMinimumSystemVersion</key><string>12.0</string>\n\
<key>LSUIElement</key><string>1</string>\n\
<key>NSSupportsAutomaticGraphicsSwitching</key><true/>\n\
</dict></plist>\n")
    add_custom_command(TARGET ${target} POST_BUILD
        COMMAND ${CMAKE_COMMAND} -E make_directory
            "${_fw}/${_helper_name}.app/Contents/MacOS"
        COMMAND ${CMAKE_COMMAND} -E copy
            "$<TARGET_FILE:${target}>"
            "${_fw}/${_helper_name}.app/Contents/MacOS/${_helper_name}"
        COMMAND ${CMAKE_COMMAND} -E copy
            "${_helper_plist}"
            "${_fw}/${_helper_name}.app/Contents/Info.plist"
        VERBATIM)
  endforeach()

  add_custom_command(TARGET ${target} POST_BUILD
      COMMAND ${CMAKE_COMMAND} -E make_directory
          "${_app}/Contents/MacOS"
      COMMAND ${CMAKE_COMMAND} -E copy
          "$<TARGET_FILE:${target}>" "${_bin}"
      COMMAND ${CMAKE_COMMAND} -E copy
          "${_plist_dir}/Info.plist" "${_app}/Contents/Info.plist"
      COMMAND ${CMAKE_COMMAND} -E copy_directory
          "${XMEDIA_CEF_ROOT}/Release/Chromium Embedded Framework.framework"
          "${_fw}/Chromium Embedded Framework.framework"
      COMMENT "Assembling ${target}.app with CEF framework"
      VERBATIM)
endfunction()
