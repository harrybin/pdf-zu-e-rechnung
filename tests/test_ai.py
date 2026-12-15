"""AI calls are rule-only, opt-in and strictly validated without live credentials."""

import json
from pathlib import Path

import pytest

import e_rechnung.ai as ai
from e_rechnung.invoice import InvoiceError
from e_rechnung.mappings import mapping_bytes, parse_mapping


@pytest.fixture
def mapping():
    return parse_mapping(Path("examples/synthetic.mapping.json").read_bytes())


def test_rule_context_contains_only_rule_spec_and_matching_mappings(mapping):
    context = ai.rule_context(mapping, [mapping, mapping])
    encoded = json.dumps(context, ensure_ascii=False)
    assert context["current_mapping"] == mapping
    assert context["relevant_existing_mappings"] == []
    assert context["exact_duplicates_in_local_store"] == 2
    assert "mapping_schema" in context and "field_rules" in context
    assert "SYN-001" not in encoded
    assert "142.80" not in encoded


def test_model_list_filters_non_text_models(monkeypatch):
    def fake_request(provider, api_key, path, body=None):
        assert provider == "openai" and api_key == "sk-test"
        assert path == "/models" and body is None
        return {"data": [
            {"id": "gpt-4.1-mini"},
            {"id": "text-embedding-3-small"},
            {"id": "whisper-1"},
            {"id": "gpt-4.1"},
        ]}

    monkeypatch.setattr(ai, "_request_json", fake_request)
    assert ai.list_models("openai", "sk-test") == ["gpt-4.1", "gpt-4.1-mini"]


def test_suggestion_uses_only_previewed_context_and_validates_mapping(monkeypatch, mapping):
    context = ai.rule_context(mapping, [])
    captured = {}

    def fake_request(provider, api_key, path, body=None):
        captured.update(provider=provider, api_key=api_key, path=path, body=body)
        return {"choices": [{"message": {
            "content": json.dumps({"mapping": mapping, "notes": ["Keine sichere Änderung."]})
        }}]}

    monkeypatch.setattr(ai, "_request_json", fake_request)
    result = ai.suggest_mapping("openai", "sk-test", "gpt-4.1", context)
    assert result.mapping == mapping
    assert result.notes == ("Keine sichere Änderung.",)
    assert captured["path"] == "/chat/completions"
    assert captured["body"]["messages"][1]["content"] == json.dumps(
        context, ensure_ascii=False, separators=(",", ":")
    )
    assert "SYN-001" not in captured["body"]["messages"][1]["content"]
    assert mapping_bytes(result.mapping) == mapping_bytes(mapping)


def test_anthropic_suggestion_uses_messages_api(monkeypatch, mapping):
    context = ai.rule_context(mapping, [])
    captured = {}

    def fake_request(provider, api_key, path, body=None):
        captured.update(provider=provider, api_key=api_key, path=path, body=body)
        answer = json.dumps({"mapping": mapping, "notes": []})
        return {"content": [{"type": "text", "text": answer}]}

    monkeypatch.setattr(ai, "_request_json", fake_request)
    result = ai.suggest_mapping("anthropic", "sk-ant-test", "claude-model", context)
    assert result.mapping == mapping
    assert captured["provider"] == "anthropic"
    assert captured["path"] == "/messages"
    assert captured["body"]["system"] == ai.SYSTEM_PROMPT
    assert captured["body"]["messages"][0]["content"] == json.dumps(
        context, ensure_ascii=False, separators=(",", ":")
    )


def test_suggestion_rejects_duplicate_keys_and_invalid_mapping():
    with pytest.raises(InvoiceError, match="eindeutiges JSON"):
        ai._answer('{"mapping":{},"mapping":{},"notes":[]}')
    with pytest.raises(InvoiceError, match="Mapping v1"):
        ai._answer('{"mapping":{"version":1},"notes":[]}')


def test_suggestion_notes_are_sanitized_before_display(mapping):
    result = ai._answer(json.dumps({"mapping": mapping, "notes": ["Hinweis\ud800"]}))
    assert result.notes == ("Hinweis",)
