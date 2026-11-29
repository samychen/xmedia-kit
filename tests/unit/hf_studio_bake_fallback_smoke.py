#!/usr/bin/env python3
import io
import os
import sys
import tempfile
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, TOOLS)

import hf_studio
import xmedia


class FakeProc:
    def __init__(self, rc, output):
        self.returncode = rc
        self.stdout = io.StringIO(output)

    def poll(self):
        return self.returncode


def make_server(tmp):
    contract = os.path.join(tmp, "contract.html")
    spec = os.path.join(tmp, "spec.json")
    with open(contract, "w", encoding="utf-8") as f:
        f.write('<div id="root" data-composition-id="fallback" '
                'data-duration="1"></div>')
    with open(spec, "w", encoding="utf-8") as f:
        f.write('{"composition":{"fps":30},"scenes":[]}')
    return hf_studio.StudioServer(contract, spec, 0, no_sfx=True)


def run_case(native_rc, fallback_rc=None, cancelled=False, node_available=True):
    with tempfile.TemporaryDirectory(prefix="hf_bake_fallback_") as tmp:
        server = make_server(tmp)
        native = FakeProc(native_rc, "CEF OnLoadError ERR_ABORTED\n")
        procs = [native]
        if fallback_rc is not None:
            procs.append(FakeProc(fallback_rc, "playwright bake failed\n"))
        with patch.object(xmedia, "bake_bin", return_value="/fake/html_bake"), \
                patch.object(hf_studio.shutil, "which",
                             return_value="/fake/node" if node_available else None), \
                patch.object(hf_studio.subprocess, "Popen", side_effect=procs) as popen:
            job_id = server._start_bake()
            if cancelled:
                server.job["cancelled"] = True
            for _ in range(4):
                status = server._job_status(job_id)
                if not status["running"]:
                    break
            status = server._job_status(job_id)
        return status, popen.call_count, popen.call_args_list


def main():
    status, calls, argv = run_case(1, fallback_rc=0)
    assert calls == 2, f"原生失败未回退：Popen 调用 {calls} 次"
    assert "hf_pw_bake.mjs" in argv[1].args[0][1], argv[1]
    assert status["rc"] == 0 and status["fallback"], status
    assert "ERR_ABORTED" in status["tail"], status

    status, calls, _ = run_case(0)
    assert calls == 1 and status["rc"] == 0 and not status["fallback"], status

    status, calls, _ = run_case(-15, cancelled=True)
    assert calls == 1 and status["rc"] == -15 and not status["fallback"], status

    status, calls, _ = run_case(1, fallback_rc=2)
    assert calls == 2 and status["rc"] == 2 and status["fallback"], status
    assert "ERR_ABORTED" in status["tail"] and "playwright bake failed" in status["tail"]

    status, calls, _ = run_case(1, node_available=False)
    assert calls == 1 and status["rc"] == 1 and not status["fallback"], status
    assert "ERR_ABORTED" in status["tail"] and "Playwright 回退失败" in status["tail"]
    print("hf_studio_bake_fallback_smoke: ALL PASS")


if __name__ == "__main__":
    main()
