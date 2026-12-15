"""A scorer reply that isn't valid JSON gets one retry (3 Nov 2026)."""

from __future__ import annotations

from types import SimpleNamespace

import advertised_evaluator as ae
import pytest

GOOD = '{"match_score": 4, "match_rationale": "Skills mismatch.", "facets": {}, "red_flags": []}'
BAD = '{"match_score": 4, "match_rationale": "The charity says "fundraising" is key."}'


class _FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.prompts.append(kw["messages"][0]["content"])
        usage = SimpleNamespace(input_tokens=10, output_tokens=10,
                                cache_creation_input_tokens=0, cache_read_input_tokens=0)
        return SimpleNamespace(content=[SimpleNamespace(text=self.replies.pop(0))], usage=usage)


def _run(monkeypatch, replies):
    fake = _FakeClient(replies)
    monkeypatch.setattr(ae, "Anthropic", lambda api_key: fake)
    monkeypatch.setattr(ae, "_get_api_key", lambda: "test")
    monkeypatch.setattr(ae, "_log_api_call", lambda **kw: None)
    brief = {"id": "t", "name": "T", "facts": []}
    role = {"role_title": "Trustee", "charity_name": "X", "description": "d"}
    return ae._live_evaluate(brief, role), fake


def test_retries_once_after_bad_json(monkeypatch):
    res, fake = _run(monkeypatch, [BAD, GOOD])
    assert res.match_score == 4
    assert len(fake.prompts) == 2
    assert ae.JSON_RETRY_NOTE in fake.prompts[1] and ae.JSON_RETRY_NOTE not in fake.prompts[0]


def test_gives_up_after_second_bad_reply(monkeypatch):
    with pytest.raises(RuntimeError):
        _run(monkeypatch, [BAD, BAD])
