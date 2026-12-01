#!/usr/bin/env python3
"""Digital-human Provider → async API → spec → preview/export media seam."""

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, TOOLS)
os.environ.pop("LD_LIBRARY_PATH", None)

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNg"
    "YGBgAAAABQABh6FO1AAAAABJRU5ErkJggg==")


def request(base, path, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise AssertionError(exc.read().decode("utf-8")) from exc


def main():
    import hf_compose
    import hf_digital_human
    import hf_studio
    import hf_agent

    agent_plan = hf_agent.handle("生成数字人，台词：你好", {})
    assert agent_plan["action"] == "digital_human"
    assert agent_plan["args"]["options"]["provider"] == "sadtalker"
    assert agent_plan["args"]["options"]["model"] == "sadtalker-256"

    old_mock = os.environ.pop("XMEDIA_DIGITAL_HUMAN_ALLOW_MOCK", None)
    production_catalog = hf_digital_human.catalog("/tmp")
    assert production_catalog["allow_mock"] is False
    assert "mock" not in production_catalog["providers"]
    assert "livetalking" not in production_catalog["providers"]
    assert [a["id"] for a in production_catalog["avatars"]] == [
        "presenter-01", "presenter-02", "presenter-03"]
    for options in ({"provider": "mock", "script": "占位"},
                    {"script": "缺少 Provider"},
                    {"provider": "livetalking", "script": "已移除"}):
        try:
            hf_digital_human.normalize_options(options, "/tmp")
            raise AssertionError("production accepted mock or missing provider")
        except ValueError as exc:
            assert "Provider" in str(exc) or "Mock" in str(exc)

    with tempfile.TemporaryDirectory(prefix="hf_digital_human_") as tmp:
        portrait = os.path.join(tmp, "portrait.mp4")
        subprocess.run([
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
            "color=c=white:s=64x128:d=0.5:r=10", "-f", "lavfi", "-i",
            "sine=frequency=440:duration=0.5", "-c:v", "libx264",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", portrait,
        ], check=True, capture_output=True, timeout=30)
        hf_digital_human._fit_video_aspect(portrait, 160, 90,
                                          lambda _p, _s: None)
        fitted = json.loads(subprocess.run([
            "ffprobe", "-v", "error", "-show_streams", "-of", "json", portrait,
        ], check=True, capture_output=True, text=True, timeout=30).stdout)
        video_stream = next(s for s in fitted["streams"] if s["codec_type"] == "video")
        assert (video_stream["width"], video_stream["height"]) == (160, 90)
        assert any(s["codec_type"] == "audio" for s in fitted["streams"])

        spec_path = os.path.join(tmp, "spec.json")
        contract = os.path.join(tmp, "contract.html")
        spec = {"schema_version": "1.0",
                "composition": {"id": "human-smoke", "format": "9:16", "fps": 30},
                "scenes": [{"type": "title", "text": "数字人冒烟", "duration": 2}]}
        with open(spec_path, "w", encoding="utf-8") as fh:
            json.dump(spec, fh, ensure_ascii=False)
        with open(contract, "w", encoding="utf-8") as fh:
            fh.write(hf_compose.compose(spec))

        server = hf_studio.StudioServer(contract, spec_path, 0, True)
        httpd = hf_studio.ThreadingHTTPServer(
            ("127.0.0.1", 0), hf_studio.make_handler(server))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            os.environ["XMEDIA_DIGITAL_HUMAN_ALLOW_MOCK"] = "1"
            catalog = request(base, "/api/digital-human/catalog")
            os.environ["XMEDIA_SADTALKER_HOME"] = tmp
            os.environ["XMEDIA_SADTALKER_PYTHON"] = os.path.join(tmp, "缺失解释器")
            bare = request(base, "/api/digital-human/catalog")
            os.environ.pop("XMEDIA_SADTALKER_HOME", None)
            os.environ.pop("XMEDIA_SADTALKER_PYTHON", None)
            assert len(catalog["avatars"]) == 3 and catalog["voices"]
            assert catalog["providers"] == ["sadtalker", "mock"]
            assert bare["sadtalker_configured"] is False
            assert catalog["provider_voices"]["sadtalker"] == catalog["sadtalker_voices"]
            assert catalog["allow_mock"] is True
            assert catalog["shapes"] == ["16:9", "9:16", "1:1"]

            uploaded = request(base, "/api/digital-human/upload", {
                "name": "测试人物", "data": "data:image/png;base64," +
                base64.b64encode(PNG).decode("ascii")})
            assert uploaded["uploaded"]["name"] == "测试人物"
            avatar = next(a for a in uploaded["avatars"] if a["name"] == "测试人物")
            with urllib.request.urlopen(base + "/api/digital-human/avatar/" +
                                        avatar["id"], timeout=10) as response:
                assert response.read() == PNG

            created = request(base, "/api/digital-human/jobs", {
                "options": {"provider": "mock", "avatar_id": avatar["id"],
                            "script": "你好，欢迎了解我们的产品。",
                            "voice": "zh-CN-XiaoxiaoNeural", "shape": "9:16",
                            "model": "mock-v1"}, "auto_insert": True})
            job_id = created["id"]
            deadline = time.time() + 90
            while True:
                job = request(base, f"/api/digital-human/jobs/{job_id}")
                if not job["running"]:
                    break
                assert time.time() < deadline, job
                time.sleep(0.2)
            assert not job["error"], job
            assert job["inserted"] and job["scene_index"] == 1, job
            assert job["duration"] >= 2 and job["preview_url"], job
            assert os.path.isfile(os.path.join(tmp, job["output"]))

            with urllib.request.urlopen(base + job["preview_url"], timeout=20) as response:
                assert response.status == 200
                assert response.read(12)[4:8] == b"ftyp"
            current = request(base, "/api/state")
            human = current["spec"]["scenes"][1]["digital_human"]
            assert human["script"] == "你好，欢迎了解我们的产品。"
            assert human["avatar_id"] == avatar["id"]
            assert human["provider"] == "mock" and human["model"] == "mock-v1"
            assert current["spec"]["scenes"][1]["video"] == job["output"]
            assert current["errors"] == 0, current["findings"]
            assert abs(current["scenes"][1]["start"] - 2) < 0.01

            duplicate = request(base, "/api/digital-human/jobs/insert", {"id": job_id})
            assert duplicate["inserted"] is False and duplicate["scene_index"] == 1
            again = request(base, "/api/digital-human/jobs", {
                "options": job["options"], "auto_insert": False})
            deadline = time.time() + 30
            while True:
                cached = request(base, f"/api/digital-human/jobs/{again['id']}")
                if not cached["running"]:
                    break
                assert time.time() < deadline
                time.sleep(0.1)
            assert cached["cached"] and not cached["inserted"] and not cached["error"]

            try:
                request(base, "/api/digital-human/jobs", {
                    "options": {"provider": "mock", "script": ""}})
                raise AssertionError("empty script accepted")
            except AssertionError as exc:
                assert "请填写数字人台词" in str(exc)
            if old_mock is None:
                os.environ.pop("XMEDIA_DIGITAL_HUMAN_ALLOW_MOCK", None)
            else:
                os.environ["XMEDIA_DIGITAL_HUMAN_ALLOW_MOCK"] = old_mock
            print("digital human smoke ok: catalog/upload/job/cache/spec/preview")
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    main()
