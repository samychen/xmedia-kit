#!/usr/bin/env python3
"""hf_agent LLM 路径增强 smoke：原生多轮 / 自修复重试 / multistep 风格延续 /
SSE 流式（delta 回调 + 回退兼容）。全程 mock，无网络。

运行: python3 tests/unit/hf_agent_llm_smoke.py
"""
import json
import os
import sys


def main():
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))), "tools"))
    import hf_agent

    real_llm = hf_agent._call_llm_json   # 保存真实现供流式单测使用
    calls = []

    def fake_llm(messages, llm_config=None, **kw):
        calls.append(messages)
        return fake_llm.responses.pop(0)

    fake_llm.responses = []
    hf_agent._call_llm_json = fake_llm
    llm_cfg = {"endpoint": "http://mock", "model": "mock"}

    base_spec = {"schema_version": "1.0",
                 "composition": {"id": "main", "format": "16:9", "fps": 30},
                 "scenes": [{"type": "title", "kicker": "K", "text": "T",
                             "duration": 3, "bg": "#101418",
                             "animation": "fade_in", "transition": "fade"},
                            {"type": "list", "kicker": "L", "text": "要点",
                             "items": ["a", "b"], "duration": 3,
                             "bg": "#101418", "animation": "fade_in",
                             "transition": "fade"}]}

    # ---------- 1. 原生多轮: 历史以 user/assistant 消息对注入 ----------
    history = [{"user": "把背景改成深蓝", "assistant": "已把背景改为深蓝。"},
               {"user": "再加一个数据卡", "assistant": "已加数据卡。"}]
    fake_llm.responses = [{"reply": "好", "spec": base_spec}]
    out = hf_agent.handle("让这支视频更有电影质感", base_spec,
                          llm_config=llm_cfg, history=history)
    assert out["mode"] == "llm", out.get("mode")
    msgs = calls[-1]
    assert msgs[0]["role"] == "system", "system 提示词应在首位"
    pairs = [(m["role"], m["content"]) for m in msgs]
    assert ("user", "把背景改成深蓝") in pairs, "历史 user 消息应原生注入"
    assert ("assistant", "已把背景改为深蓝。") in pairs, "历史 assistant 消息应原生注入"
    assert msgs[-1]["role"] == "user" and "更有电影质感" in msgs[-1]["content"], \
        "当前指令应为最后一条 user 消息"
    print("  ok[1] 原生多轮消息注入")

    # ---------- 2. 自修复重试: 首轮坏 spec → 带错误反馈重试 → 通过 ----------
    bad_spec = {"schema_version": "1.0",
                "composition": {"id": "main", "format": "16:9", "fps": 30},
                "scenes": []}   # 空场景 → 校验失败
    fake_llm.responses = [
        {"reply": "改好了", "spec": bad_spec},                 # 首轮: 坏
        {"reply": "已修正", "spec": base_spec},                # 重试: 好
    ]
    calls.clear()
    out = hf_agent.handle("让这支视频更有电影质感", base_spec,
                          llm_config=llm_cfg)
    assert out["mode"] == "llm" and out.get("spec"), out.get("mode")
    assert len(calls) == 2, f"应恰好重试一次，实际 {len(calls)} 次"
    retry_payload = calls[1][-1]["content"]
    assert "未通过校验" in retry_payload, "重试载荷应包含校验错误反馈"
    print("  ok[2] 校验失败自修复重试（含错误反馈）")

    # ---------- 3. 重试仍失败 → 退回帮助文案（不炸） ----------
    fake_llm.responses = [
        {"reply": "改好了", "spec": bad_spec},
        {"reply": "又改", "spec": bad_spec},
        {"reply": "还改", "spec": bad_spec},
        {"reply": "再改", "spec": bad_spec},
    ]
    out = hf_agent.handle("让这支视频更有电影质感", base_spec,
                          llm_config=llm_cfg)
    assert out["mode"] == "help" and "未能应用" in out["reply"], out
    print("  ok[3] 重试耗尽退回帮助文案")

    # ---------- 4. multistep 风格延续: 计划载荷带历史方向与设计特征 ----------
    fake_llm.responses = [
        {"reply": "方案", "scenes": [{"title": "开场", "duration": 3}]},   # plan
        {"html": "<div class='wrap'>hi</div>",
         "css": ".wrap{color:#fff}"},                                      # scene
    ]
    calls.clear()
    out = hf_agent.handle("照这个感觉重做一条品牌介绍", base_spec,
                          llm_config=llm_cfg, history=history)
    assert out["mode"] == "llm-multistep", out.get("mode")
    plan_msgs = calls[0]
    plan_payload = plan_msgs[-1]["content"]
    assert "照这个感觉重做一条品牌介绍" in plan_payload \
        and "recent_directions" in plan_payload, "计划载荷应包含近期方向"
    assert "把背景改成深蓝" in plan_payload, "近期指令应进入风格延续上下文"
    print("  ok[4] multistep 计划载荷带风格延续上下文")

    # ---------- 5. SSE 流式: delta 实时回调 + 完整 JSON 解析 ----------
    def _sse(piece):
        return ("data: " + json.dumps(
            {"choices": [{"delta": {"content": piece}}]}) + "\n\n").encode()

    class _FakeStream:
        def __init__(self, lines):
            self._lines = lines

        def __iter__(self):
            return iter(self._lines)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _FakeResp:
        def __init__(self, body):
            self._b = body

        def read(self):
            return self._b

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    sse_lines = [_sse('{"reply": "hi"'), _sse(', "spec": null}'),
                 b"data: [DONE]\n\n"]
    real_urlopen = hf_agent.urllib.request.urlopen
    seen_payloads = []
    try:
        hf_agent.urllib.request.urlopen = \
            lambda req, timeout=None: seen_payloads.append(req) \
            or _FakeStream(sse_lines)
        deltas = []
        out = real_llm([{"role": "user", "content": "x"}],
                       llm_config=llm_cfg, on_delta=deltas.append)
        assert out == {"reply": "hi", "spec": None}, out
        assert len(deltas) == 2, f"应有 2 次 delta 回调，实际 {len(deltas)}"
        assert any(b'"stream": true' in r.data for r in seen_payloads), \
            "流式请求应带 stream:true"
        print("  ok[5] SSE 流式: delta 回调 + JSON 拼接解析")
    finally:
        hf_agent.urllib.request.urlopen = real_urlopen

    # ---------- 6. 无 on_delta → 保持非流式请求 ----------
    nonstream_body = json.dumps(
        {"choices": [{"message": {"content": '{"reply": "x"}'}}]}).encode()
    try:
        hf_agent.urllib.request.urlopen = \
            lambda req, timeout=None: seen_payloads.append(req) \
            or _FakeResp(nonstream_body)
        out = real_llm([{"role": "user", "content": "x"}], llm_config=llm_cfg)
        assert out == {"reply": "x"}, out
        assert b'"stream"' not in seen_payloads[-1].data, \
            "无 on_delta 时不应带 stream:true"
        print("  ok[6] 无 on_delta 保持非流式兼容")
    finally:
        hf_agent.urllib.request.urlopen = real_urlopen

    # ---------- 7. 点停止立即中止（should_cancel 贯穿流式/多步） ----------
    try:
        called = []
        hf_agent.urllib.request.urlopen = \
            lambda req, timeout=None: called.append(req) or _FakeStream(sse_lines)
        try:
            real_llm([{"role": "user", "content": "x"}], llm_config=llm_cfg,
                     on_delta=lambda p: None,
                     should_cancel=lambda: True)
            raise AssertionError("取消后仍发起了请求")
        except hf_agent.AgentCancelled:
            pass
        assert not called, "should_cancel=True 时不应发起网络请求"
        # 流式进行中取消：收到第一条 delta 后立刻中止
        state = {"n": 0}
        deltas2 = []

        def _cancel_after_first(piece):
            state["n"] += 1
            deltas2.append(piece)

        try:
            real_llm([{"role": "user", "content": "x"}], llm_config=llm_cfg,
                     on_delta=_cancel_after_first,
                     should_cancel=lambda: state["n"] >= 1)
            raise AssertionError("流式中止未生效")
        except hf_agent.AgentCancelled:
            pass
        assert len(deltas2) == 1, f"应只收到 1 条增量，实际 {len(deltas2)}"
        print("  ok[7] 点停止：请求前/流式增量中均立即中止")
    finally:
        hf_agent.urllib.request.urlopen = real_urlopen

    # ---------- 8. 取消穿透 multistep / handle，不会被兜底吞掉 ----------
    calls.clear()
    try:
        hf_agent.handle("照这个感觉重做一条品牌介绍", base_spec,
                        llm_config=llm_cfg, should_cancel=lambda: True)
        raise AssertionError("multistep 取消未生效")
    except hf_agent.AgentCancelled:
        pass
    assert not calls, "取消后不应继续调用 LLM"
    print("  ok[8] 取消穿透 multistep / handle")

    print("hf_agent llm smoke: ALL PASS")


if __name__ == "__main__":
    main()
