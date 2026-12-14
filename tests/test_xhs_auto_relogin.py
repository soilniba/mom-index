"""小红书登录态失效 → 自动短信重登 → 重采 的流程测试（不启动浏览器、不发短信）。"""
import asyncio
import os
import re
import sys
import types

import pytest

# sms_mail 导入时读取 POP3 地址；测试不连邮箱，给个占位即可
os.environ.setdefault("GET_SMS_POP_HOST", "pop.example.invalid")

import collectors.xhs_playwright as xp  # noqa: E402
from collectors.xhs_sms_login import XHS_CODE_PATTERN  # noqa: E402


# ---------- 验证码正则：只认小红书 ----------

def test_code_pattern_matches_xhs_formats():
    # 转发软件格式：正文「内容：」后先是提取出的验证码，再是短信原文
    bodies = [
        "内容：123456。【小红书】您的验证码是: 123456， 3分钟内有效。请勿向他人泄漏。",
        "内容：654321。【小红书】您的验证码是: 654321，用于手机号登录， 5分钟内有效。",
        "内容：111222。【小红书】您的验证码是：111222， 5分钟内有效。",
    ]
    for body in bodies:
        m = re.search(XHS_CODE_PATTERN, body)
        assert m, body
        assert m.group(1) == body[3:9]


def test_code_pattern_ignores_other_platforms():
    for body in [
        "内容：648871。【谷歌信息技术】G-648871 是您的 Google 验证码。",
        "内容：222333。[WeChat] Use the code (222333) to change your link",
        "内容：444555。【腾讯科技】微信小程序手机号验证码：444555，10分钟内有效。",
    ]:
        assert not re.search(XHS_CODE_PATTERN, body), body


# ---------- 搜索页「需要登录」立即抛 login_required ----------

class _FakePage:
    def __init__(self, html):
        self._html = html

    def on(self, *_):
        pass

    async def goto(self, *_, **__):
        return None

    async def content(self):
        return self._html


def test_search_keyword_raises_login_required(monkeypatch):
    async def _no_sleep(*_):
        return None
    monkeypatch.setattr(xp.asyncio, "sleep", _no_sleep)
    page = _FakePage("<div>手机号登录</div><div>登录后查看搜索结果</div>")
    with pytest.raises(xp.XhsBlocked) as ei:
        asyncio.run(xp.search_keyword(page, "黄金怎么买"))
    assert ei.value.kind == "login_required"


# ---------- _auto_relogin：冷却、禁用、子进程调用 ----------

@pytest.fixture
def stamp(tmp_path, monkeypatch):
    path = tmp_path / "stamp"
    monkeypatch.setattr(xp, "RELOGIN_STAMP", path)
    monkeypatch.delenv("MOM_INDEX_NO_XHS_RELOGIN", raising=False)
    return path


def _fake_run(calls, returncode, stderr=""):
    def run(cmd, **kw):
        calls.append(cmd)
        return types.SimpleNamespace(returncode=returncode, stderr=stderr)
    return run


def test_relogin_disabled(stamp, monkeypatch):
    monkeypatch.setenv("MOM_INDEX_NO_XHS_RELOGIN", "1")
    calls = []
    monkeypatch.setattr(xp.subprocess, "run", _fake_run(calls, 0))
    rc, _ = xp._auto_relogin()
    assert rc is None and calls == [] and not stamp.exists()


def test_relogin_cooldown_skips(stamp, monkeypatch):
    stamp.write_text(str(xp.time.time() - 3600))  # 1 小时前试过
    calls = []
    monkeypatch.setattr(xp.subprocess, "run", _fake_run(calls, 0))
    rc, note = xp._auto_relogin()
    assert rc is None and calls == []
    assert "不重复发码" in note


def test_relogin_runs_and_stamps_before_running(stamp, monkeypatch):
    stamp.write_text(str(xp.time.time() - 21 * 3600))  # 已过冷却
    monkeypatch.setenv("GET_SMS_PHONE", "18000000000")
    calls = []

    def run(cmd, **kw):
        # 冷却戳必须在跑登录之前落盘（崩溃/重启也不会反复发码）
        assert xp.time.time() - float(stamp.read_text()) < 5
        calls.append(cmd)
        return types.SimpleNamespace(returncode=0, stderr="")
    monkeypatch.setattr(xp.subprocess, "run", run)
    rc, note = xp._auto_relogin()
    assert rc == 0 and "成功" in note
    assert calls == [[sys.executable, str(xp.SMS_LOGIN_SCRIPT)]]


def test_relogin_sources_bashrc_without_sms_env(stamp, monkeypatch):
    monkeypatch.delenv("GET_SMS_PHONE", raising=False)
    calls = []
    monkeypatch.setattr(xp.subprocess, "run", _fake_run(calls, 1, "[xhs_sms_login] 超时\n"))
    rc, note = xp._auto_relogin()
    assert rc == 1 and "邮箱未收到验证码" in note
    cmd = calls[0]
    assert cmd[:2] == ["bash", "-c"] and "source ~/.bashrc" in cmd[2]
    assert cmd[-2:] == [sys.executable, str(xp.SMS_LOGIN_SCRIPT)]


# ---------- collect_all：失效 → 重登 → 重采 ----------

@pytest.fixture
def notices(monkeypatch):
    sent = []
    fake = types.ModuleType("notify_feishu")
    fake.send_notice = lambda md, summary="": sent.append(md) or True
    monkeypatch.setitem(sys.modules, "notify_feishu", fake)
    monkeypatch.delenv("MOM_INDEX_NO_XHS", raising=False)
    return sent


def test_collect_all_relogin_success_recollects(monkeypatch, notices):
    monkeypatch.setattr(xp, "get_cookie",
                        lambda from_file=False: "web_session=new" if from_file else "web_session=old")
    used = []

    def collect(cookie):
        used.append(cookie)
        if cookie == "web_session=old":
            return {}, "login_required"
        return {"nasdaq": [{"id": "n1"}]}, None
    monkeypatch.setattr(xp, "_collect", collect)
    monkeypatch.setattr(xp, "_auto_relogin", lambda: (0, "短信自动登录成功"))

    result = xp.collect_all()
    assert result == {"nasdaq": [{"id": "n1"}]}
    assert used == ["web_session=old", "web_session=new"]
    assert notices == []


def test_collect_all_relogin_failure_alerts_with_reason(monkeypatch, notices):
    monkeypatch.setattr(xp, "get_cookie", lambda from_file=False: "web_session=old")
    used = []
    monkeypatch.setattr(xp, "_collect", lambda c: used.append(c) or ({}, "login_required"))
    monkeypatch.setattr(xp, "_auto_relogin", lambda: (1, "已发码但邮箱未收到验证码"))

    assert xp.collect_all() == {}
    assert used == ["web_session=old"]  # 重登失败不重采
    assert len(notices) == 1
    assert "登录态失效" in notices[0] and "已发码但邮箱未收到验证码" in notices[0]


def test_collect_all_other_block_does_not_relogin(monkeypatch, notices):
    monkeypatch.setattr(xp, "get_cookie", lambda from_file=False: "web_session=old")
    monkeypatch.setattr(xp, "_collect", lambda c: ({}, "rate_limit"))

    def boom():
        raise AssertionError("限流不应触发重登")
    monkeypatch.setattr(xp, "_auto_relogin", boom)

    xp.collect_all()
    assert "限流" in notices[0] and "自动短信登录" not in notices[0]
