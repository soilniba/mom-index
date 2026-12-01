"""xhs_sms_login 发码判定：倒计时文案识别 + 滑块检测（异步 locator 必须 await）。"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "collectors"))

import xhs_sms_login as m  # noqa: E402


def test_countdown_variants():
    for txt in ["重新发送（175s）", "重新发送(60s)", "重新获取", "59s", "59 秒", "（12s）"]:
        assert m._is_countdown(txt), txt
    for txt in ["", "获取验证码", "发送验证码"]:
        assert not m._is_countdown(txt), txt


class _FakeLoc:
    def __init__(self, n, visible=True):
        self._n, self._visible = n, visible

    async def count(self):
        return self._n

    @property
    def first(self):
        return self

    async def is_visible(self):
        return self._visible


class _FakePage:
    def __init__(self, hits):
        self._hits = hits  # 文本 → (count, visible)

    def get_by_text(self, hint, exact=False):
        return _FakeLoc(*self._hits.get(hint, (0, False)))


def test_slider_locator_none_without_popup():
    # 旧实现未 await，协程对象恒为真 → 无弹窗也误判为滑块
    assert asyncio.run(m._slider_locator(_FakePage({}))) is None


def test_slider_locator_hidden_popup_ignored():
    assert asyncio.run(m._slider_locator(_FakePage({"向右滑动": (1, False)}))) is None


def test_slider_locator_detects_visible_popup():
    assert asyncio.run(m._slider_locator(_FakePage({"拖动滑块": (1, True)}))) is not None
