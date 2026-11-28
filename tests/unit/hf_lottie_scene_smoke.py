#!/usr/bin/env python3
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, TOOLS)
import hf_agent  # noqa: E402
import hf_compose  # noqa: E402
import hf_studio  # noqa: E402
import hf_validate  # noqa: E402
import studio_contract  # noqa: E402


def compose(scene, directory, name="spec.json"):
    spec = {
        "schema_version": "1.0",
        "composition": {"format": "16:9", "fps": 30},
        "transitions": {"type": "none", "duration": 0},
        "sfx": {"enabled": False},
        "scenes": [scene],
    }
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(spec, f, ensure_ascii=False)
    hf_compose._spec_dir = directory
    return hf_compose.compose(spec, spec_name=name)


def main():
    source = os.path.join(ROOT, "assets", "lottie", "pulse.json")
    with open(source, encoding="utf-8") as f:
        animation = json.load(f)
    with tempfile.TemporaryDirectory(prefix="hf_lottie_smoke_") as tmp:
        with open(os.path.join(tmp, "pulse.json"), "w", encoding="utf-8") as f:
            json.dump(animation, f)
        media = hf_studio.StudioServer._scan_media_files(None, tmp)
        assert "pulse.json" in media, media
        assert "spec.json" not in media, media
        html = compose({"type": "lottie", "src": "pulse.json", "speed": 1.5,
                        "loop": False, "x": 0.25, "y": 0.6, "duration": 2}, tmp)
        assert 'data-lottie-src="pulse.json"' in html
        assert 'data-playback-rate="1.5"' in html
        assert 'data-lottie-loop="false"' in html
        assert 'data-lottie-x="0.25"' in html
        assert 'data-lottie-y="0.6"' in html
        assert '--lottie-x:25%;--lottie-y:60%' in html
        assert 'left: var(--lottie-x, 50%)' in html
        assert 'transform: translate(-50%, -50%)' in html
        assert 'position: absolute; inset: 0; isolation: isolate;' in html
        centered = compose({"type": "lottie", "src": "pulse.json",
                            "duration": 2}, tmp)
        assert 'data-lottie-x="0.5"' in centered
        assert 'data-lottie-y="0.5"' in centered
        assert 'id="lottie-data-0"' in html
        assert "window.__mcLottieSeek" in html
        assert "lottie.loadAnimation" in html
        assert "tl.to({}, {duration: 2.0}, 0)" in html
        parsed_scenes = studio_contract.parse_scenes(html)
        assert len(parsed_scenes) == 1, parsed_scenes
        assert parsed_scenes[0]["id"] == "scene-0", parsed_scenes
        assert not re.search(r'<script[^>]+src=', html)
        findings, errors, warnings, _ = hf_validate.validate(html)
        assert not errors, errors
        assert not any("src=" in str(item) for level, item in findings
                       if level == "warning"), findings
        contract = os.path.join(tmp, "contract.html")
        with open(contract, "w", encoding="utf-8") as f:
            f.write(html)
        proc = subprocess.run([sys.executable, os.path.join(TOOLS, "hf_validate.py"),
                               contract], capture_output=True, text=True, timeout=30)
        assert proc.returncode == 0, proc.stderr

        hf_agent.validate_spec({"scenes": [{"type": "lottie", "src": "pulse.json",
                                             "speed": 2, "loop": True,
                                             "x": 0.25, "y": 0.6}]}, tmp)
        for patch in ({"src": "https://example.test/a.json"},
                      {"src": "pulse.json", "speed": 0},
                      {"src": "pulse.json", "loop": "true"},
                      {"src": "pulse.json", "x": -0.1},
                      {"src": "pulse.json", "y": 1.1},
                      {"src": "pulse.json", "x": "0.5"}):
            scene = {"type": "lottie", "src": "pulse.json"}
            scene.update(patch)
            try:
                hf_agent.validate_spec({"scenes": [scene]}, tmp)
            except hf_agent.AgentRejected:
                pass
            else:
                raise AssertionError(f"Agent 应拒绝非法 Lottie 场景：{patch}")
        for scene in ({"type": "lottie", "src": "missing.json"},
                      {"type": "lottie", "src": "pulse.json", "speed": 5},
                      {"type": "lottie", "src": "pulse.json", "x": -0.1},
                      {"type": "lottie", "src": "pulse.json", "y": 1.1},
                      {"type": "lottie", "src": "pulse.json", "x": "0.5"},
                      {"type": "lottie", "src": "https://example.test/a.json"}):
            try:
                compose(scene, tmp)
            except ValueError:
                pass
            else:
                raise AssertionError(f"compose 应拒绝非法 Lottie 场景：{scene}")

        studio_spec = os.path.join(tmp, "studio.json")
        with open(studio_spec, "w", encoding="utf-8") as f:
            json.dump({"scenes": [{"type": "title", "text": "Studio",
                                   "duration": 1}]}, f)
        server = hf_studio.StudioServer(contract, studio_spec, 0)
        builtin_spec = {
            "schema_version": "1.0",
            "composition": {"format": "16:9", "fps": 30},
            "scenes": [{"type": "lottie", "src": "assets/lottie/pulse.json",
                        "speed": 1, "loop": True, "duration": 2}],
        }
        result = server._apply_spec(builtin_spec)
        copied = os.path.join(tmp, "assets", "lottie", "pulse.json")
        assert os.path.isfile(copied), "内置 Lottie 素材未复制到项目"
        assert result["ok"] and result["errors"] == 0, result

        html_html = compose({
            "type": "html", "duration": 2, "offset_x": 12, "offset_y": -7,
            "element_offsets": {"html-0-2": {"x": 40, "y": 25}},
            "html": ('<div class="wrap anim" id="html-bg">'
                     '<div class="glow anim"></div><div class="content">'
                     '<div id="html-first" class="anim" '
                     'style="translate: none; rotate: none; scale: none; '
                     'opacity: 1; transform: translate(0px, 0px)">A</div>'
                     '<div id="html-second" class="anim">B</div>'
                     '</div></div>'),
        }, tmp)
        drag_tags = re.findall(r'<[^>]+data-mc-drag-root="true"', html_html)
        assert len(drag_tags) == 2, drag_tags
        assert not re.search(r'<div class="scene-html-root"[^>]*data-mc-drag-root',
                             html_html)
        assert not re.search(r'<div class="wrap anim"[^>]*data-mc-drag-root',
                             html_html)
        assert not re.search(r'<div class="glow anim"[^>]*data-mc-drag-root',
                             html_html)
        assert 'data-mc-drag-id="html-0-1"' in html_html
        assert 'data-mc-drag-id="html-0-2"' in html_html
        assert 'data-mc-offset-x="12"' in html_html
        assert 'data-mc-offset-y="-7"' in html_html
        assert 'data-mc-offset-x="40"' in html_html
        assert 'data-mc-offset-y="25"' in html_html
        assert 'translate: var(--mc-drag-x, 0px) var(--mc-drag-y, 0px) !important;' in html_html
        assert len(studio_contract.parse_scenes(html_html)) == 1

        title_html = compose({"type": "title", "text": "可拖拽标题",
                              "offset_x": 120.5, "offset_y": -40,
                              "duration": 2}, tmp)
        assert '<div class="scene-stack" data-mc-drag-root="true"' in title_html
        assert 'data-mc-draggable="true"' in title_html
        assert 'data-mc-offset-x="120.5"' in title_html
        assert 'data-mc-offset-y="-40"' in title_html
        assert '--mc-drag-x:120.5px;--mc-drag-y:-40px' in title_html
        assert 'translate: var(--mc-drag-x, 0px) var(--mc-drag-y, 0px) !important;' in title_html
        assert len(studio_contract.parse_scenes(title_html)) == 1
        outro_html = compose({"type": "outro", "text": "结束", "duration": 2}, tmp)
        assert '<h1 class="scene-title scene-inv" data-mc-drag-root="true"' in outro_html
        assert '<i class="invert-block">' in outro_html

        registry = hf_compose.load_custom_templates(ROOT)
        for name in ("hf-brand-assemble", "hf-typewriter-phrase", "hf-logo-chain",
                     "hf-carousel-spotlight", "hf-split-cards",
                     "hf-workflow-approve", "hf-counter-burst", "outro-brand"):
            rendered, _ = hf_compose.render_custom_template(registry[name], {}, 0)
            assert 'data-mc-drag-root="true"' not in rendered, name
            assert rendered.count('<div id="tpl-') == 1, name
        custom_html = compose({"type": "hf-brand-assemble", "text": "测试",
                               "offset_x": 32, "offset_y": 48, "duration": 2}, tmp)
        assert len(re.findall(r'<[^>]+data-mc-drag-root="true"', custom_html)) == 1
        assert 'data-mc-offset-x="32"' in custom_html
        assert len(studio_contract.parse_scenes(custom_html)) == 1

        for patch in ({"offset_x": "12"}, {"offset_y": True},
                      {"offset_x": float("nan")}, {"offset_y": float("inf")}):
            scene = {"type": "title", "text": "测试"}
            scene.update(patch)
            try:
                hf_agent.validate_spec({"scenes": [scene]}, tmp)
            except hf_agent.AgentRejected:
                pass
            else:
                raise AssertionError(f"Agent 应拒绝非法偏移：{patch}")
            try:
                compose(scene, tmp)
            except ValueError:
                pass
            else:
                raise AssertionError(f"compose 应拒绝非法偏移：{patch}")

        for patch in ({"element_offsets": []},
                      {"element_offsets": {"html-0-1": 4}},
                      {"element_offsets": {"": {"x": 1}}},
                      {"element_offsets": {"html-0-1": {"x": "4"}}},
                      {"element_offsets": {"html-0-1": {"y": True}}},
                      {"element_offsets": {"html-0-1": {"x": float("nan")}}}):
            scene = {"type": "html", "html": '<div class="anim">A</div>'}
            scene.update(patch)
            try:
                hf_agent.validate_spec({"scenes": [scene]}, tmp)
            except hf_agent.AgentRejected:
                pass
            else:
                raise AssertionError(f"Agent 应拒绝非法元素偏移：{patch}")
            try:
                compose(scene, tmp)
            except ValueError:
                pass
            else:
                raise AssertionError(f"compose 应拒绝非法元素偏移：{patch}")
    print("hf_lottie_scene_smoke: PASS")


if __name__ == "__main__":
    main()
