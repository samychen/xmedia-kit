#!/usr/bin/env bash
# Copyright 2026 The xmedia-kit Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.
#
# Builds a pinned FFmpeg from source into a prefix, so that every developer and
# every CI job compiles against the SAME version. Distro packages drift
# (Debian 12 ships 5.1, Ubuntu 24.04 ships 6.1), and xmedia-kit's compat layer is
# only meaningful if the version under test is known.
#
# Usage:
#   tools/setup_ffmpeg.sh [version] [prefix] [jobs]
#   cmake --preset linux-ffmpeg711        # no env needed: FindFFmpeg picks up
#                                         # the repo-local tools/build prefix
#
# The default prefix is the repo-local tools/build (MediaComponent's
# convention): no sudo, per-checkout, and FindFFmpeg prefers it over system
# packages automatically. Pass an explicit prefix (e.g. /opt/ffmpeg-7.1.1)
# to install outside the checkout, then point XMEDIA_FFMPEG_ROOT at it.
#
# The default component list is deliberately minimal: it covers everything the
# demuxer/decoder tests need and keeps the build near 3 minutes on 2 cores.
# Add components here rather than passing --enable-everything, so build time
# stays bounded.
# 2026-11-04：+gif/mov 容器与编解码、prores_ks、
# pcm_s16le、aecho/equalizer/anlmdn/asetrate/aresample/atempo 滤镜——对应
# GIF/ProRes 输出与音频滤镜预设集（docs/cicada-port/PROGRESS.md 登记项）。
#
# Optional third-party dependencies (MediaComponent-style), default OFF so the
# default path stays fast. Everything selected is built from source into the
# SAME prefix as FFmpeg, and the matching FFmpeg configure flags are appended
# automatically:
#   XMEDIA_FFMPEG_DEPS="openssl x264 fdk-aac opus librtmp mbedtls srt"
#     openssl   TLS backend + https protocol (preferred over mbedtls)
#     mbedtls   alternative TLS backend; auto-selected for srt when openssl
#               is not in the list
#     x264      libx264 encoder (adds --enable-gpl + mp4/matroska/adts muxers)
#     fdk-aac   libfdk_aac encoder (adds --enable-nonfree + the muxers above)
#     opus      libopus encoder/decoder
#     librtmp   rtmp/rtmps/... protocols (auto-pulls openssl; replaces the
#               native rtmp client)
#     srt       SRT protocol (needs openssl or mbedtls; auto-adds mbedtls)
#     libyuv    SIMD pixel conversion fast paths (optional: without it
#               video_convert falls back to sws_scale)
#     libvpx    VP8/VP9 encoder+decoder (adds --enable-libvpx + webm muxer)
#
# Caching and link mode:
#   XMEDIA_FFMPEG_SRC_DIR  persistent scratch dir for the tarball + extracted
#                          source + per-mode build trees (default tools/deps).
#                          Second runs skip the download and rebuild incrementally.
#   XMEDIA_FFMPEG_LINK     shared (default) | static | both. "static" adds
#                          --enable-pic so the .a is safe to link into shared
#                          objects (xmedia-kit sets CMAKE_POSITION_INDEPENDENT_CODE).
#   XMEDIA_FFMPEG_SHA256   expected checksum, overriding the built-in pin.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
VERSION="${1:-7.1.1}"
PREFIX="${2:-${SCRIPT_DIR}/build}"
# A relative prefix has to be resolved HERE, against the repo root, rather than
# left for FFmpeg's configure -- which resolves it against the out-of-tree
# build directory. `tools/setup_ffmpeg.sh 7.1.1 tools/build` would otherwise
# install into tools/deps/ffmpeg-7.1.1-build-shared/tools/build.
#
# The failure is silent, which is what makes it worth this: install is the
# LAST step, so the run prints "Installed:" and exits 0, the prefix the caller
# meant is untouched, and the symptom appears later as "this FFmpeg build has
# no 'videotoolbox' hw device type" -- a message that blames the build for a
# path mistake.
case "${PREFIX}" in
  /*) ;;
  *) PREFIX="$(cd "${SCRIPT_DIR}/.." && pwd)/${PREFIX}" ;;
esac
LINK="${XMEDIA_FFMPEG_LINK:-shared}"
SRC_URL="https://ffmpeg.org/releases/ffmpeg-${VERSION}.tar.xz"
SRC_DIR="${XMEDIA_FFMPEG_SRC_DIR:-${SCRIPT_DIR}/deps}"
DOWNLOADS="${SRC_DIR}/downloads"
TARBALL="${DOWNLOADS}/ffmpeg-${VERSION}.tar.xz"

case "${LINK}" in
  shared|static|both) ;;
  *) echo "error: XMEDIA_FFMPEG_LINK must be shared, static or both (got '${LINK}')" >&2
     exit 1 ;;
esac

if command -v nproc >/dev/null 2>&1; then
  DEFAULT_JOBS="$(nproc)"
else
  DEFAULT_JOBS="$(getconf _NPROCESSORS_ONLN)"
fi
JOBS="${3:-${DEFAULT_JOBS}}"

# ---------------------------------------------------------------- checksums --
# Pinned checksums, so a truncated/corrupted/mirror-tampered tarball fails
# here instead of half an hour later in make. Extend per released version.
# Plain `case` rather than `declare -A`: macOS still ships bash 3.2, which
# has no associative arrays and evaluates the subscript arithmetically.
pinned_sha256() {
  case "$1" in
    7.1.1) echo "733984395e0dbbe5c046abda2dc49a5544e7e0e1e2366bba849222ae9e3a03b1" ;;
    *)     return 1 ;;
  esac
}
EXPECTED_SHA256="${XMEDIA_FFMPEG_SHA256:-}"
if [ -z "${EXPECTED_SHA256}" ]; then
  EXPECTED_SHA256="$(pinned_sha256 "${VERSION}" 2>/dev/null || true)"
fi

# ------------------------------------------------------------------ helpers --
fetch_and_extract() {  # <url> <tarball-name> <expected-sha> <dest-dir>
  local url="$1" name="$2" sha="$3" dest="$4"
  local tarball="${DOWNLOADS}/${name}"
  mkdir -p "${DOWNLOADS}"
  if [ -f "${tarball}" ]; then
    echo "    reusing cached ${tarball}"
  else
    if command -v curl >/dev/null 2>&1; then
      curl -fSL --retry 3 -o "${tarball}.part" "${url}"
    else
      python3 - "${url}" "${tarball}.part" <<'PY'
import sys, urllib.request
url, dst = sys.argv[1], sys.argv[2]
req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
with urllib.request.urlopen(req, timeout=300) as r, open(dst, "wb") as f:
    while chunk := r.read(1 << 20):
        f.write(chunk)
PY
    fi
    mv "${tarball}.part" "${tarball}"
  fi
  if [ -n "${sha}" ]; then
    echo "${sha}  ${tarball}" | shasum -a 256 -c - >/dev/null
    echo "    sha256 ok: ${name}"
  else
    echo "    WARNING: no pinned sha256 for ${name}; got $(shasum -a 256 "${tarball}" | awk '{print $1}')"
  fi
  rm -rf "${dest}"
  mkdir -p "${dest}"
  tar -xf "${tarball}" -C "${dest}" --strip-components=1
}

# ------------------------------------------------------- optional deps layer --
# Sources are pinned by GIT COMMIT (not tarball checksum): tag -> commit is
# verified after clone, which is a stronger integrity guarantee than a file
# hash and works even where GitHub's tarball endpoints are unreachable.
# x264 and librtmp have no release tags: x264 pins a `stable` branch snapshot
# (re-pin if the branch moves), librtmp pins the master HEAD at authoring time.
dep_git_url() {
  case "$1" in
    openssl)  echo "https://github.com/openssl/openssl.git" ;;
    x264)     echo "https://code.videolan.org/videolan/x264.git" ;;
    fdk-aac)  echo "https://github.com/mstorsjo/fdk-aac.git" ;;
    opus)     echo "https://github.com/xiph/opus.git" ;;
    librtmp)  echo "https://git.ffmpeg.org/rtmpdump.git" ;;
    mbedtls)  echo "https://github.com/Mbed-TLS/mbedtls.git" ;;
    libvpx)   echo "https://github.com/webmproject/libvpx.git" ;;
    srt)      echo "https://github.com/Haivision/srt.git" ;;
    libyuv)   echo "https://github.com/lemenkov/libyuv.git" ;;
    zimg)     echo "https://github.com/sekrit-twc/zimg.git" ;;
    ffnvcodec) echo "https://github.com/FFmpeg/nv-codec-headers.git" ;;
  esac
}
dep_tag() {
  case "$1" in
    openssl)  echo "openssl-3.0.15" ;;
    x264)     echo "stable" ;;
    fdk-aac)  echo "v2.0.2" ;;
    opus)     echo "v1.5.2" ;;
    librtmp)  echo "" ;;  # no tags; HEAD snapshot
    mbedtls)  echo "mbedtls-3.5.0" ;;
    libvpx)   echo "v1.15.0" ;;
    srt)      echo "v1.5.3" ;;
    libyuv)   echo "" ;;  # no release tags; HEAD snapshot
    zimg)     echo "release-3.0.5" ;;
    ffnvcodec) echo "n12.2.72.0" ;;
  esac
}
dep_commit() {
  case "$1" in
    openssl)  echo "c523121f902fde2929909dc7f76b13ceb4961efe" ;;
    x264)     echo "b35605ace3ddf7c1a5d67a2eb553f034aef41d55" ;;
    fdk-aac)  echo "801f67f671929311e0c9952c5f92d6e147c7b003" ;;
    opus)     echo "ddbe48383984d56acd9e1ab6a090c54ca6b735a6" ;;
    librtmp)  echo "138fdb258d9fc26f1843fd1b891180416c9dc575" ;;
    mbedtls)  echo "1ec69067fa1351427f904362c1221b31538c8b57" ;;
    libvpx)   echo "5a65405dde363f5c50b568cf85bd7d6d874ce145" ;;
    srt)      echo "09f35c0f1743e23f514cb41444504a7faeacf89e" ;;
    libyuv)   echo "3883727f99e069481e9324d22b2912ad0d25e619" ;;  # 2026-12-10: old pin no longer upstream (moving ref); current main HEAD
    zimg)     echo "e5b0de6bebbcbc66732ed5afaafef6b2c7dfef87" ;;
    ffnvcodec) echo "c69278340ab1d5559c7d7bf0edf615dc33ddbba7" ;;
  esac
}

# Normalize + validate XMEDIA_FFMPEG_DEPS into dependency-safe order, with the
# implicit requirements pulled in explicitly (a notice beats a mystery link
# error 20 minutes in).
SUPPORTED_DEPS=" openssl mbedtls x264 fdk-aac opus librtmp srt libyuv libvpx zimg ffnvcodec "
REQUESTED_DEPS="$(echo "${XMEDIA_FFMPEG_DEPS:-}" | tr ',+' '  ')"
# What the caller actually asked for, BEFORE the implicit requirements below
# add anything. The distinction matters for FFmpeg's own TLS backend: mbedtls
# auto-added for libsrt must NOT also become FFmpeg's --enable-mbedtls (that
# switch pulls --enable-version3 and a GPLv3 licensing change for a library
# FFmpeg does not even need in that configuration -- libsrt carries its own
# crypto). Only an EXPLICIT openssl/mbedtls request turns on FFmpeg's TLS.
EXPLICIT_DEPS="${REQUESTED_DEPS}"
DEPS=""
for dep in ${REQUESTED_DEPS}; do
  case "${SUPPORTED_DEPS}" in
    *" ${dep} "*) ;;
    *) echo "error: unsupported XMEDIA_FFMPEG_DEPS entry '${dep}' (supported: openssl mbedtls x264 fdk-aac opus librtmp srt libyuv zimg)" >&2
       exit 1 ;;
  esac
  case " ${DEPS} " in
    *" ${dep} "*) ;;
    *) DEPS="${DEPS} ${dep}" ;;
  esac
done
if [ -n "${DEPS}" ]; then
  case " ${DEPS} " in
    *" librtmp "*)
      case " ${DEPS} " in
        *" openssl "*) ;;
        *) DEPS=" openssl${DEPS}"; echo "==> note: librtmp needs OpenSSL; added automatically" ;;
      esac ;;
  esac
  case " ${DEPS} " in
    *" srt "*)
      case " ${DEPS} " in
        *" openssl "*" mbedtls "*) ;;
        *" openssl "*) ;;
        *" mbedtls "*) ;;
        *) DEPS=" mbedtls${DEPS}"; echo "==> note: srt needs a TLS library; added mbedtls automatically" ;;
      esac ;;
  esac
  # Canonical build order: TLS backends first (srt/librtmp compile against
  # them), then codecs, then the protocol stacks that consume them.
  ORDERED=""
  for dep in openssl mbedtls x264 fdk-aac opus librtmp srt libyuv zimg ffnvcodec; do
    case " ${DEPS} " in
      *" ${dep} "*) ORDERED="${ORDERED} ${dep}" ;;
    esac
  done
  DEPS="${ORDERED}"
  echo "==> Optional dependencies: ${DEPS}"
fi

FF_EXTRA_FLAGS=""
fetch_git_dep() {  # <name>
  local dep="$1" tag pin dest head attempt
  tag="$(dep_tag "${dep}")"
  pin="$(dep_commit "${dep}")"
  dest="${SRC_DIR}/deps/${dep}"
  if [ -d "${dest}/.git" ]; then
    head="$(git -C "${dest}" rev-parse HEAD 2>/dev/null || true)"
    if [ "${head}" = "${pin}" ]; then
      echo "==> ${dep}: source already pinned at ${head:0:12}"
      return
    fi
    echo "==> ${dep}: source at ${head:-<broken>} does not match pin ${pin:0:12}; re-cloning"
    rm -rf "${dest}"
  fi
  echo "==> Fetching ${dep} (${tag:-HEAD}) from $(dep_git_url "${dep}")"
  # Cloning is the step most exposed to flaky networks and it takes minutes
  # to reach, so retry with backoff instead of failing a 20-minute chain.
  for attempt in 1 2 3 4 5 6; do
    rm -rf "${dest}"
    if [ -n "${tag}" ]; then
      git -c http.version=HTTP/1.1 clone --depth 1 --single-branch --branch "${tag}" "$(dep_git_url "${dep}")" "${dest}" && break
    else
      git -c http.version=HTTP/1.1 clone --depth 1 --single-branch "$(dep_git_url "${dep}")" "${dest}" && break
    fi
    if [ "${attempt}" = 6 ]; then
      echo "error: git clone of ${dep} failed 6 times" >&2
      exit 1
    fi
    echo "    clone attempt ${attempt} failed; retrying in $((attempt * 20))s" >&2
    sleep $((attempt * 20))
  done
  head="$(git -C "${dest}" rev-parse HEAD)"
  if [ "${head}" != "${pin}" ]; then
    echo "error: ${dep} checked out at ${head} but the script pins ${pin}." >&2
    echo "       ${dep} is pinned to a moving ref (branch or HEAD snapshot); update" >&2
    echo "       dep_commit() to the new hash after inspecting what changed." >&2
    exit 1
  fi
}

build_dep() {  # <name>
  local dep="$1" dest stamp
  dest="${SRC_DIR}/deps/${dep}"
  stamp="${dest}/.xmedia-built"
  if [ -f "${stamp}" ] && [ "$(cat "${stamp}")" = "${PREFIX}|$(dep_commit "${dep}")" ]; then
    echo "==> ${dep}: up to date in ${PREFIX}"
    return
  fi
  echo "==> Building ${dep} ($(dep_tag "${dep}"))"
  fetch_git_dep "${dep}"
  # A git checkout ships no generated configure (release tarballs do). Run
  # autoreconf directly rather than the project's autogen.sh where one
  # exists: opus's autogen unconditionally downloads DNN model data
  # (~170 MB) that none of the features we enable use.
  if [ ! -f "${dest}/configure" ] && [ -f "${dest}/configure.ac" ]; then
    (cd "${dest}" && autoreconf -isf)
  elif [ ! -f "${dest}/configure" ] && [ -f "${dest}/autogen.sh" ]; then
    (cd "${dest}" && ./autogen.sh)
  fi
  case "${dep}" in
    openssl)
      (cd "${dest}" \
        && ./Configure --prefix="${PREFIX}" --openssldir="${PREFIX}/ssl" \
             shared no-tests \
        && make -j"${JOBS}" \
        && make install_sw install_ssldirs) ;;
    mbedtls)
      (cd "${dest}" && cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
           -DCMAKE_INSTALL_PREFIX="${PREFIX}" \
           -DENABLE_TESTING=OFF -DENABLE_PROGRAMS=OFF \
           -DMBEDTLS_FATAL_WARNINGS=OFF \
        && cmake --build build -j"${JOBS}" \
        && cmake --install build) ;;
    x264)
      (cd "${dest}" && ./configure --prefix="${PREFIX}" \
           --enable-static --enable-pic --disable-cli --disable-opencl \
        && make -j"${JOBS}" && make install) ;;
    fdk-aac)
      (cd "${dest}" && cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
           -DCMAKE_INSTALL_PREFIX="${PREFIX}" -DBUILD_SHARED_LIBS=OFF \
        && cmake --build build -j"${JOBS}" \
        && cmake --install build) ;;
    opus)
      (cd "${dest}" && ./configure --prefix="${PREFIX}" \
           --disable-shared --enable-static --disable-doc --disable-extra-programs \
           --disable-dred --disable-osce --disable-deep-plc \
        && make -j"${JOBS}" && make install) ;;
    libvpx)
      (cd "${dest}" && ./configure --prefix="${PREFIX}" \
           --disable-examples --disable-tools --disable-docs \
           --enable-vp9-encoder --enable-vp8-encoder \
        && make -j"${JOBS}" && make install) ;;
    zimg)
      # Static + PIC: FFmpeg's zscale/tonemap filters need zimg >= 2.7, and
      # the shared-FFmpeg build links it into a shared object.
      (cd "${dest}" && CXXFLAGS="-fPIC" ./configure --prefix="${PREFIX}" \
           --disable-shared --enable-static \
        && make -j"${JOBS}" && make install) ;;
    ffnvcodec)
      # Header-only: installs the NVDEC/NVENC entry-point headers plus the
      # ffnvcodec.pc FFmpeg's configure probes. No library, nothing to link.
      (cd "${dest}" && make PREFIX="${PREFIX}" install) ;;
    librtmp)
      # Only the static library is wanted: the default target also links the
      # rtmpdump CLI, which drags in more than FFmpeg needs.
      local rtmp_sys="posix"
      case "$(uname -s)" in Darwin) rtmp_sys="macos" ;; esac
      (cd "${dest}/librtmp" \
        && PKG_CONFIG_PATH="${PREFIX}/lib/pkgconfig${PKG_CONFIG_PATH:+:${PKG_CONFIG_PATH}}" \
           make -j"${JOBS}" SYS="${rtmp_sys}" CRYPTO=OPENSSL librtmp.a)
      install -d "${PREFIX}/lib" "${PREFIX}/include/librtmp" "${PREFIX}/lib/pkgconfig"
      install -m 644 "${dest}/librtmp/librtmp.a" "${PREFIX}/lib/"
      for h in rtmp.h log.h amf.h http.h; do
        install -m 644 "${dest}/librtmp/${h}" "${PREFIX}/include/librtmp/"
      done
      cat > "${PREFIX}/lib/pkgconfig/librtmp.pc" <<EOF
prefix=${PREFIX}
exec_prefix=\${prefix}
libdir=\${exec_prefix}/lib
includedir=\${prefix}/include/librtmp

Name: librtmp
Description: RTMP implementation
Version: 2.4
URL: https://rtmpdump.mplayerhq.hu/
Libs: -L\${libdir} -lrtmp -lssl -lcrypto -lz
Cflags: -I\${includedir}
EOF
      ;;
    srt)
      local enclib="mbedtls"
      case " ${DEPS} " in
        *" openssl "*) enclib="openssl" ;;
      esac
      # CMAKE_PREFIX_PATH is NOT optional: libsrt's find_package(MbedTLS) (and
      # its openssl search) look for the TLS backend that this script builds
      # into the SAME prefix, and without the path they find nothing -- the
      # failure arrives as "'mbedtls/ctr_drbg.h' file not found" twenty minutes
      # into the chain, with the include path as the visible symptom and the
      # missing -D as the cause.
      (cd "${dest}" && cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
           -DCMAKE_INSTALL_PREFIX="${PREFIX}" \
           -DCMAKE_PREFIX_PATH="${PREFIX}" \
           -DENABLE_APPS=OFF -DENABLE_TEST=OFF -DENABLE_TESTTOOLS=OFF \
           -DUSE_ENCLIB="${enclib}" \
        && cmake --build build -j"${JOBS}" \
        && cmake --install build) ;;
    libyuv)
      (cd "${dest}" && cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
           -DCMAKE_INSTALL_PREFIX="${PREFIX}" \
           -DCMAKE_POSITION_INDEPENDENT_CODE=ON \
        && cmake --build build -j"${JOBS}" \
        && cmake --install build) ;;
  esac
  echo "$(dep_commit "${dep}")|${PREFIX}" > "${stamp}"
}

# Encoder dependencies are only useful with a muxer to write through, so the
# moment one is selected the minimal encode-side muxer set comes along.
for dep in ${DEPS}; do
  build_dep "${dep}"
done

# FFmpeg flags contributed by the selected dependencies. TLS backend: at most
# one reaches FFmpeg (openssl wins), and ONLY when explicitly requested -- an
# mbedtls that was auto-added for libsrt stays libsrt's private crypto and
# never becomes FFmpeg's --enable-mbedtls (see EXPLICIT_DEPS above).
case " ${EXPLICIT_DEPS} " in
  *" openssl "*) FF_EXTRA_FLAGS="${FF_EXTRA_FLAGS} --enable-openssl --enable-protocol=tls,https" ;;
esac
case " ${EXPLICIT_DEPS} " in
  *" mbedtls "*) FF_EXTRA_FLAGS="${FF_EXTRA_FLAGS} --enable-version3 --enable-mbedtls --enable-protocol=tls,https" ;;
  *" libvpx "*)  FF_EXTRA_FLAGS="${FF_EXTRA_FLAGS} --enable-libvpx --enable-encoder=libvpx_vp9,libvpx_vp8 --enable-decoder=libvpx_vp9,libvpx_vp8" ;;
esac
case " ${DEPS} " in
  *" x264 "*|*" fdk-aac "*) FF_EXTRA_FLAGS="${FF_EXTRA_FLAGS} --enable-muxer=mp4,matroska,adts --enable-encoder=aac" ;;
esac
case " ${DEPS} " in
  *" x264 "*)    FF_EXTRA_FLAGS="${FF_EXTRA_FLAGS} --enable-gpl --enable-libx264 --enable-encoder=libx264" ;;
esac
case " ${DEPS} " in
  *" fdk-aac "*) FF_EXTRA_FLAGS="${FF_EXTRA_FLAGS} --enable-nonfree --enable-libfdk-aac --enable-encoder=libfdk_aac" ;;
esac
case " ${DEPS} " in
  *" opus "*)    FF_EXTRA_FLAGS="${FF_EXTRA_FLAGS} --enable-libopus --enable-encoder=libopus --enable-decoder=libopus" ;;
esac
case " ${DEPS} " in
  *" librtmp "*) FF_EXTRA_FLAGS="${FF_EXTRA_FLAGS} --enable-librtmp --enable-protocol=librtmp,librtmpe,librtmps,librtmpt,librtmpte,librtmpts" ;;
esac
case " ${DEPS} " in
  *" srt "*)     FF_EXTRA_FLAGS="${FF_EXTRA_FLAGS} --enable-libsrt --enable-protocol=libsrt" ;;
esac
case " ${DEPS} " in
  # zimg is a C++ library; FFmpeg's configure test links with the C compiler,
  # so a STATIC libzimg needs libstdc++ and libm named explicitly (FFmpeg's
  # add_extralibs accumulates across repeated --extra-libs). Harmless with a
  # shared system zimg, which carries its own DT_NEEDED entries.
  *" zimg "*)    FF_EXTRA_FLAGS="${FF_EXTRA_FLAGS} --extra-libs=-lstdc++ --extra-libs=-lm" ;;
esac

# ------------------------------------------------------------------- ffmpeg --
mkdir -p "${DOWNLOADS}"

echo "==> Fetching ${SRC_URL}"
if [ -f "${TARBALL}" ] && [ -n "${EXPECTED_SHA256}" ] \
   && echo "${EXPECTED_SHA256}  ${TARBALL}" | shasum -a 256 -c >/dev/null 2>&1; then
  echo "    reusing cached ${TARBALL} (sha256 ok)"
elif [ -f "${TARBALL}" ] && [ -z "${EXPECTED_SHA256}" ]; then
  echo "    reusing cached ${TARBALL} (no pin for ${VERSION}; set XMEDIA_FFMPEG_SHA256)"
else
  if command -v curl >/dev/null 2>&1; then
    curl -fSL --retry 3 -o "${TARBALL}.part" "${SRC_URL}"
  else
    python3 - "${SRC_URL}" "${TARBALL}.part" <<'PY'
import sys, urllib.request
url, dst = sys.argv[1], sys.argv[2]
req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
with urllib.request.urlopen(req, timeout=300) as r, open(dst, "wb") as f:
    while chunk := r.read(1 << 20):
        f.write(chunk)
PY
  fi
  mv "${TARBALL}.part" "${TARBALL}"
fi

if [ -n "${EXPECTED_SHA256}" ]; then
  echo "==> Verifying sha256"
  echo "${EXPECTED_SHA256}  ${TARBALL}" | shasum -a 256 -c -
else
  ACTUAL="$(shasum -a 256 "${TARBALL}" | awk '{print $1}')"
  echo "==> WARNING: no pinned sha256 for ${VERSION}; got ${ACTUAL}"
  echo "             pin it in pinned_sha256() or export XMEDIA_FFMPEG_SHA256=${ACTUAL}"
fi

SRC_TREE="${SRC_DIR}/ffmpeg-${VERSION}"
EXTRACT_STAMP="${SRC_TREE}/.xmedia-extracted"
if [ -f "${EXTRACT_STAMP}" ]; then
  echo "==> Reusing extracted source at ${SRC_TREE}"
else
  echo "==> Extracting into ${SRC_TREE}"
  rm -rf "${SRC_TREE}"
  mkdir -p "${SRC_TREE}"
  tar -xf "${TARBALL}" -C "${SRC_TREE}" --strip-components=1
  touch "${EXTRACT_STAMP}"
fi

# NOTE: without XMEDIA_FFMPEG_DEPS there is no TLS backend, so https/tls are
# unavailable (tests use file:// and http:// only). Add "openssl" (or
# "mbedtls") to XMEDIA_FFMPEG_DEPS to switch them on.
#
# The hardware-decode hwaccels are HOST flags rather than dependency flags:
# VideoToolbox needs no third-party source, only the Apple SDK already present
# on a Mac. They are what makes xmedia-kit's zero-copy path reachable at all --
# without them every frame this build decodes is a software frame, and
# UploadPath::kHwZeroCopy could never be exercised outside a unit test.
hwaccel_flags() {
  case "$(uname -s)" in
    Darwin)
      # --disable-everything turns the hwaccels off too, so naming them is not
      # redundant with --enable-videotoolbox: that switch enables the API,
      # these enable the three per-codec hooks that make a decoder use it.
      # The list matches the codecs VideotoolboxHwSpec() advertises
      # (platform/hwaccel/videotoolbox_hw_spec.h) -- a codec the spec names
      # but this build cannot decode is rejected at capability query time,
      # which is a confusing place to discover a configure flag.
      echo "--enable-videotoolbox --enable-hwaccel=h264_videotoolbox,hevc_videotoolbox,vp9_videotoolbox"
      ;;
    *)
      # Linux: NVDEC (the cuda hwaccel) only when the caller built the
      # ffnvcodec headers into this prefix; the decoded frames reach GL
      # through the CUDA-GL interop importer (platform/hwimport). VAAPI stays
      # off in this pinned build: the VA driver is a host-side fact and the
      # vaapi flags would silently decode nothing on machines without one.
      case " ${DEPS} " in
        *" ffnvcodec "*)
          echo "--enable-ffnvcodec --enable-cuda --enable-nvdec --enable-hwaccel=h264_nvdec,hevc_nvdec,vp9_nvdec" ;;
        *) echo "" ;;
      esac
      ;;
  esac
}

# The hardware ENCODERS are the same shape as the hwaccels: no third-party
# source, only the Apple SDK already on the Mac. They are what makes E5
# (hardware transcode) reachable on a developer machine at all -- without
# them `h264_videotoolbox` is not in this build, so the encoder factory
# picks VideoToolbox, FFmpeg answers "encoder not found", and the only
# honest thing a test can assert is the name of an encoder that does not
# exist. Kept in its own function rather than folded into hwaccel_flags()
# because the two answer different questions: one is "what can decode",
# the other "what can encode", and they are enabled by separate configure
# switches that fail differently (an unknown --enable-hwaccel name is a
# warning; an unknown --enable-encoder name is a hard configure error).
host_encoder_flags() {
  case "$(uname -s)" in
    Darwin)
      echo "--enable-encoder=h264_videotoolbox,hevc_videotoolbox"
      ;;
    *)
      # Linux/Windows: VAAPI and NVENC encoders need either a GPU and a
      # driver stack (VAAPI) or a proprietary SDK (NVENC), neither of which
      # CI has. Naming them here would make configure fail on those hosts,
      # and enabling them without the hardware would only produce frames
      # this build cannot mux back.
      echo ""
      ;;
  esac
}

# Live-streaming protocols (docs/12 2.4) are native and need no third-party
# library: rtmpproto.c and rtsp.c (+ rtpdec -> rtp/udp/srtp). Note rtmp
# conflicts with librtmp (rtmp_protocol_conflict in configure), so the librtmp
# dep below replaces these names with librtmp:// -- keeping the native ones
# here means rtmp:// works out of the box. SRT is the exception: libsrt is an
# external dependency, so it stays opt-in via XMEDIA_FFMPEG_DEPS="srt".
configure_flags() {
  # 2026-12-10：+png 解码器、pad/overlay 滤镜——直播预设的 letterbox pad、
  # 图片水印 overlay（text 水印在浏览器渲染成 PNG，经 filter_inputs 传入）在
  # 精简白名单下会以 filter_complex init failed 失败（实测 2026-12-10）。
  # 注意：下方 FLAGS heredoc 内不能写注释行，会被 configure 当作选项。
  cat <<FLAGS
--prefix="${PREFIX}"
--disable-programs
--disable-doc
--disable-debug
--disable-autodetect
--disable-x86asm
--disable-avdevice
--disable-postproc
--disable-everything
--enable-network
--extra-libs=-lstdc++
--extra-libs=-lm
--enable-protocol=file,http,https,tcp,httpproxy,crypto,rtmp,rtmps
--enable-protocol=rtmp,rtmps,rtmpt,rtmpts,udp,rtp
--enable-demuxer=mov,matroska,mpegts,flv,mp3,wav,ogg,aac,h264,hevc,avi,mpegps,hls,flv,rtsp,gif
--enable-parser=h264,hevc,aac,mp3,vp9,opus,mpeg4video
--enable-decoder=h264,hevc,aac,mp3,vp9,opus,mpeg4
--enable-decoder=srt,ass,webvtt,mov_text,subrip
--enable-decoder=mjpeg
--enable-decoder=gif,prores
--enable-decoder=png
--enable-encoder=mjpeg
--enable-encoder=aac
--enable-encoder=gif,prores_ks,pcm_s16le
--enable-decoder=pcm_s16le
--enable-decoder=png
--enable-bsf=h264_mp4toannexb,hevc_mp4toannexb,extract_extradata
--enable-muxer=null,mp4,matroska,adts,image2,flv
--enable-muxer=gif,mov,webm
--enable-filter=null,volume,aformat,anull,abuffer,abuffersink,buffer,buffersink,hflip,format
--enable-filter=zscale,tonemap,scale,settb,setpts,trim
--enable-filter=pad,overlay,fps,colorchannelmixer
--enable-filter=aecho,equalizer,anlmdn,asetrate,aresample,atempo
--enable-avfilter
--enable-libzimg
--enable-swresample
--enable-swscale
$(hwaccel_flags)
$(host_encoder_flags)
FLAGS
}

# FFmpeg cannot build static and shared in one configure pass, so "both" is
# two out-of-tree passes into the same prefix (.a and .dylib/.so coexist).
build_one() {
  local mode="$1"
  local extra_flags=()
  case "${mode}" in
    shared) extra_flags=(--enable-shared --disable-static) ;;
    static) extra_flags=(--enable-static --disable-shared --enable-pic) ;;
  esac

  local build_dir="${SRC_DIR}/ffmpeg-${VERSION}-build-${mode}"
  local stamp="${build_dir}/.xmedia-configured"

  echo "==> Configuring (${mode}) into ${build_dir}"
  local flags_fingerprint
  flags_fingerprint="$(configure_flags | shasum | cut -c1-12)"
  if [ -f "${stamp}" ] && [ "$(cat "${stamp}")" = "${PREFIX}|${VERSION}|${mode}|${DEPS}|${FF_EXTRA_FLAGS}|${flags_fingerprint}" ]; then
    echo "    configure stamp matches, skipping (delete ${build_dir} to force)"
  else
    rm -rf "${build_dir}"
    mkdir -p "${build_dir}"
    (cd "${build_dir}" && PKG_CONFIG_PATH="${PREFIX}/lib/pkgconfig${PKG_CONFIG_PATH:+:${PKG_CONFIG_PATH}}" \
        "${SRC_TREE}/configure" $(configure_flags) "${extra_flags[@]}" ${FF_EXTRA_FLAGS})
    echo "${PREFIX}|${VERSION}|${mode}|${DEPS}|${FF_EXTRA_FLAGS}|${flags_fingerprint}" > "${stamp}"
  fi

  echo "==> Building (${mode}) with -j${JOBS}"
  make -C "${build_dir}" -j"${JOBS}"
  make -C "${build_dir}" install
}

if [ "${LINK}" = "shared" ] || [ "${LINK}" = "both" ]; then
  build_one shared
fi
if [ "${LINK}" = "static" ] || [ "${LINK}" = "both" ]; then
  build_one static
fi

echo "==> Installed:"
ls "${PREFIX}/lib" | grep -E '\.(so\.[0-9]+|dylib|a)$' | head -40 || true
grep -m1 LIBAVCODEC_VERSION_MAJOR "${PREFIX}/include/libavcodec/version_major.h"
echo
echo "Now run:  cmake --preset linux-ffmpeg711   (auto-detected; or -DXMEDIA_FFMPEG_ROOT=${PREFIX})"
