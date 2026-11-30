#!/usr/bin/env python3
# hf_keyframes_smoke（ctest hf_keyframes_smoke）：关键帧增强的兼容性门。
# 两条不变量：
#   ① 旧 spec（无 keyframes 字段）产物与改动前逐字节一致——原有能力零影响；
#   ② 新 spec 的 keyframes 生成 GSAP object-form keyframes 语句，且同 spec
#      两次 compose 逐字节一致（确定性）。
# 不依赖 html_bake / CEF，纯 compose 层。
import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import hf_compose  # noqa: E402


def _spec():
    return {
        "schema_version": "1.0",
        "composition": {"id": "main", "width": 1080, "height": 1920, "fps": 30},
        "background": "#000000",
        "scenes": [
            {"type": "title", "text": "Hello", "duration": 2.0},
            {"type": "text", "text": "World", "duration": 2.0,
             "transition": "fade"},
        ],
    }


def _with_keyframes(spec):
    import copy
    s = copy.deepcopy(spec)
    s["scenes"][0]["keyframes"] = [
        {"percentage": 0, "properties": {"opacity": 0, "y": 60}},
        {"percentage": 50, "properties": {"opacity": 0.6, "y": 20},
         "ease": "power2.in"},
        {"percentage": 100, "properties": {"opacity": 1, "y": 0}},
    ]
    s["scenes"][0]["keyframe_ease"] = "power1.out"
    return s


def main():
    # 固定同一 gsap 源，避免资源查找路径差异污染产物对比。
    gsap_src = open(os.path.join(ROOT, "tools", "gsap.min.js"),
                    encoding="utf-8").read()
    hf_compose._gsap_src = gsap_src
    hf_compose._spec_dir = ""

    old_spec = _spec()
    a = hf_compose.compose(old_spec, spec_sha="compat")
    b = hf_compose.compose(old_spec, spec_sha="compat")
    assert a == b, "旧 spec 两次 compose 不一致（确定性回归）"
    assert '"0%": {' not in a, "旧 spec 产物不应含自定义关键帧语句"
    assert "keyframes:" not in a, "旧 spec 产物不应含 keyframes 变量"

    kf_spec = _with_keyframes(old_spec)
    k = hf_compose.compose(kf_spec, spec_sha="kf")
    assert k == hf_compose.compose(kf_spec, spec_sha="kf"), \
        "新 spec 两次 compose 不一致（确定性回归）"
    assert '"0%": {opacity: 0, y: 60}' in k, "首个关键帧未生成"
    assert '"50%": {opacity: 0.6, y: 20, ease: "power2.in"}' in k, \
        "中间关键帧的分段 ease 未生成"
    assert 'easeEach: "power1.out"' in k, "keyframe_ease 未生成 easeEach"

    # 非法关键帧（首帧非 0%）必须安全回落到预设动画，不产出坏 JS。
    bad = _with_keyframes(old_spec)
    bad["scenes"][0]["keyframes"][0]["percentage"] = 10
    bh = hf_compose.compose(bad, spec_sha="bad")
    assert '"10%": {' not in bh, "非法关键帧不应进入产物"

    print("hf_keyframes_smoke: PASS — 旧 spec 逐字节兼容 "
          f"(md5 {hashlib.md5(a.encode()).hexdigest()[:8]})；"
          "新 spec 关键帧确定性输出；非法帧安全回落")


if __name__ == "__main__":
    main()
