"""Provider plumbing: env-based resolution and the Anthropic cache split.

Network paths are exercised in the consuming repos' integration suites;
here we pin the pure logic every consumer relies on.
"""

from __future__ import annotations

import pytest

from arango_query_core.nl import (
    AnthropicProvider,
    OpenAIProvider,
    OpenRouterProvider,
    get_llm_provider,
    split_system_for_anthropic_cache,
)

_ENV_KEYS = (
    "LLM_PROVIDER",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
    "ANTHROPIC_API_KEY",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_no_keys_resolves_to_none() -> None:
    assert get_llm_provider() is None


def test_autodetect_priority_openai_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "k1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k2")
    assert isinstance(get_llm_provider(), OpenAIProvider)


def test_explicit_provider_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "k1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k2")
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    assert isinstance(get_llm_provider(), AnthropicProvider)


def test_explicit_provider_without_key_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    assert get_llm_provider() is None


def test_openrouter_autodetect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    assert isinstance(get_llm_provider(), OpenRouterProvider)


@pytest.mark.parametrize(
    ("name", "env_key", "expected"),
    [
        ("openai", "OPENAI_API_KEY", OpenAIProvider),
        ("openrouter", "OPENROUTER_API_KEY", OpenRouterProvider),
        ("anthropic", "ANTHROPIC_API_KEY", AnthropicProvider),
    ],
)
def test_explicit_provider_accepted_values(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    env_key: str,
    expected: type,
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", name)
    monkeypatch.setenv(env_key, "k")
    assert isinstance(get_llm_provider(), expected)


@pytest.mark.parametrize("bad", ["antropic", "azure", "gemini"])
def test_unknown_llm_provider_raises_value_error(
    monkeypatch: pytest.MonkeyPatch,
    bad: str,
) -> None:
    """#26 C-5: unrecognized LLM_PROVIDER raises ValueError instead of falling through."""
    monkeypatch.setenv("OPENAI_API_KEY", "k1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k2")
    monkeypatch.setenv("LLM_PROVIDER", bad)
    with pytest.raises(ValueError, match="openai.*openrouter.*anthropic"):
        get_llm_provider()


def test_cache_split_at_examples_boundary() -> None:
    system = "PRELUDE\nSCHEMA\n## Examples\nQ: hi\n```\nSELECT 1\n```"
    blocks = split_system_for_anthropic_cache(system)
    assert len(blocks) == 2
    assert blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert blocks[0]["text"].endswith("SCHEMA")
    assert blocks[1]["text"].startswith("## Examples")
    assert "cache_control" not in blocks[1]


def test_cache_split_without_boundary_caches_everything() -> None:
    blocks = split_system_for_anthropic_cache("PRELUDE ONLY")
    assert len(blocks) == 1
    assert blocks[0]["cache_control"] == {"type": "ephemeral"}


def test_cache_split_empty_system() -> None:
    blocks = split_system_for_anthropic_cache("")
    assert blocks == [{"type": "text", "text": "", "cache_control": {"type": "ephemeral"}}]


# ── what AnthropicProvider sends ───────────────────────────────────────────


class _FakeResponse:
    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return {
            "content": [
                {"type": "thinking", "thinking": ""},
                {"type": "text", "text": "SELECT 1"},
            ],
            "usage": {"input_tokens": 10, "output_tokens": 3},
        }


def _sent_body(monkeypatch: pytest.MonkeyPatch, provider: AnthropicProvider) -> dict:
    import requests

    sent: dict = {}

    def fake_post(url: str, *, headers: dict, json: dict, timeout: int) -> _FakeResponse:
        sent.update(json)
        return _FakeResponse()

    monkeypatch.setattr(requests, "post", fake_post)
    text, _usage = provider.generate("system", "question")
    assert text == "SELECT 1", "only text blocks are read, never thinking blocks"
    return sent


def test_anthropic_defaults_send_the_same_request_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = _sent_body(monkeypatch, AnthropicProvider(api_key="k", model="m"))
    assert body["temperature"] == 0.0
    assert "thinking" not in body
    assert "output_config" not in body


def test_anthropic_temperature_none_sends_no_temperature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = _sent_body(monkeypatch, AnthropicProvider(api_key="k", model="m", temperature=None))
    assert "temperature" not in body


def test_anthropic_thinking_and_effort_are_sent_as_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = AnthropicProvider(
        api_key="k",
        model="claude-sonnet-5-5",
        temperature=None,
        thinking={"type": "between_tools"},
        effort="high",
    )
    body = _sent_body(monkeypatch, provider)
    assert body["thinking"] == {"type": "between_tools"}
    assert body["output_config"] == {"effort": "high"}
    assert "temperature" not in body


def test_openai_base_url_strips_trailing_slash(monkeypatch: pytest.MonkeyPatch) -> None:
    """#26 C-12: trailing slash on OPENAI_BASE_URL does not produce double slashes."""
    import requests

    seen_url: list[str] = []

    class _Resp:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {"choices": [{"message": {"content": "SELECT 1"}}], "usage": {}}

    def fake_post(url: str, *, headers: dict, json: dict, timeout: int) -> _Resp:
        seen_url.append(url)
        return _Resp()

    monkeypatch.setattr(requests, "post", fake_post)
    provider = OpenAIProvider(api_key="k", base_url="https://example.invalid/v1/")
    text, _ = provider.generate("sys", "usr")
    assert text == "SELECT 1"
    assert seen_url == ["https://example.invalid/v1/chat/completions"]


def test_openai_null_content_raises_value_error_with_refusal_or_finish_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#26 C-3: content: null raises ValueError naming refusal or finish_reason."""
    import requests

    payloads = [
        {"choices": [{"message": {"content": None, "refusal": "policy"}, "finish_reason": "stop"}]},
        {"choices": [{"message": {"content": None}, "finish_reason": "content_filter"}]},
    ]

    class _Resp:
        def __init__(self, data: dict) -> None:
            self._data = data

        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return self._data

    provider = OpenAIProvider(api_key="k")
    monkeypatch.setattr(requests, "post", lambda *a, **kw: _Resp(payloads[0]))
    with pytest.raises(ValueError, match="refusal='policy'"):
        provider.generate("sys", "usr")

    monkeypatch.setattr(requests, "post", lambda *a, **kw: _Resp(payloads[1]))
    with pytest.raises(ValueError, match="finish_reason='content_filter'"):
        provider.generate("sys", "usr")
