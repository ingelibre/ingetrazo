# SPDX-License-Identifier: GPL-3.0-or-later
"""#1871: a chat turn waits as long as the user says — INGETRAZO_AI_TIMEOUT,
then the ia/timeout setting, then 180 s."""
from core import ai


def test_env_then_setting_then_default(monkeypatch, tmp_path):
    from PySide6.QtCore import QSettings
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path))
    QSettings.setDefaultFormat(QSettings.IniFormat)
    monkeypatch.delenv("INGETRAZO_AI_TIMEOUT", raising=False)
    QSettings().remove("ia/timeout")
    assert ai.answer_timeout() == ai.DEFAULT_TIMEOUT == 180.0
    QSettings().setValue("ia/timeout", 900)
    assert ai.answer_timeout() == 900.0
    monkeypatch.setenv("INGETRAZO_AI_TIMEOUT", "1800")
    assert ai.answer_timeout() == 1800.0
    for bad in ("abc", "2", "nan", ""):
        monkeypatch.setenv("INGETRAZO_AI_TIMEOUT", bad)
        assert ai.answer_timeout() == 180.0
    QSettings().remove("ia/timeout")


def test_chat_uses_it_unless_given(monkeypatch):
    seen = []
    monkeypatch.setattr(ai, "build_request", lambda *a: ("u", {}, b"{}"))
    monkeypatch.setattr(ai, "parse_reply", lambda *a, **k: "ok")
    monkeypatch.setattr(ai, "wire_style", lambda *a: None)
    monkeypatch.setattr(ai, "_urlopen",
                        lambda url, h, p, timeout, **k: seen.append(timeout))
    monkeypatch.setenv("INGETRAZO_AI_TIMEOUT", "1800")
    ai.chat("ollama", "m", "", "sys", [])
    ai.chat("ollama", "m", "", "sys", [], timeout=30.0)
    assert seen == [1800.0, 30.0]

