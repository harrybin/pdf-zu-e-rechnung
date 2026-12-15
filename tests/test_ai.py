"""AI calls are rule-only, opt-in and strictly validated without live credentials."""

import json
import os
import sys
import types
from pathlib import Path
from threading import Event
from types import SimpleNamespace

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


def test_copilot_client_uses_app_managed_runtime_storage(monkeypatch, tmp_path):
    captured = {}

    class FakeRuntimeConnection:
        @staticmethod
        def for_default(**kwargs):
            captured["runtime_options"] = kwargs
            return "runtime"

    class FakeClient:
        def __init__(self, **kwargs):
            captured["client_options"] = kwargs

    copilot_module = types.ModuleType("copilot")
    copilot_module.CopilotClient = FakeClient
    copilot_module.RuntimeConnection = FakeRuntimeConnection
    monkeypatch.setitem(sys.modules, "copilot", copilot_module)
    monkeypatch.setattr("e_rechnung.pdf.app_directory", lambda: tmp_path)
    monkeypatch.setenv("COPILOT_SKIP_CLI_DOWNLOAD", "1")

    ai._copilot_client()

    assert captured["runtime_options"] == {
        "base_directory": str(tmp_path / "copilot"),
    }
    assert captured["client_options"] == {"mode": "empty", "runtime": "runtime"}
    assert (tmp_path / "copilot").is_dir()
    assert os.environ["COPILOT_SKIP_CLI_DOWNLOAD"] == "0"


def test_copilot_uses_toolless_sdk_and_validates_response(monkeypatch, mapping):
    captured = {}
    answer = json.dumps({"mapping": mapping, "notes": ["Sicherer Hinweis."]})
    tool_requests = []

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def send_and_wait(self, prompt, **kwargs):
            captured.update(prompt=prompt, timeout=kwargs["timeout"])
            return SimpleNamespace(
                data=SimpleNamespace(content=answer, tool_requests=tool_requests)
            )

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def list_models(self):
            return [SimpleNamespace(id="gpt-5.2"), SimpleNamespace(id="claude-sonnet-4.5")]

        async def create_session(self, **kwargs):
            captured["session"] = kwargs
            return FakeSession()

    monkeypatch.setattr(ai, "_copilot_client", FakeClient)
    assert ai.list_models(ai.COPILOT_PROVIDER, "") == [
        "claude-sonnet-4.5", "gpt-5.2",
    ]

    context = ai.rule_context(mapping, [])
    result = ai.suggest_mapping(ai.COPILOT_PROVIDER, "", "gpt-5.2", context)
    assert result.mapping == mapping
    assert result.notes == ("Sicherer Hinweis.",)
    assert captured["session"]["system_message"] == {
        "mode": "replace", "content": ai.SYSTEM_PROMPT,
    }
    assert captured["session"]["tools"] == {"available_tools": []}
    assert "SYN-001" not in captured["prompt"]

    tool_requests.append({"name": "unexpected"})
    with pytest.raises(InvoiceError, match="reinen Text-Regelvorschlag"):
        ai.suggest_mapping(ai.COPILOT_PROVIDER, "", "gpt-5.2", context)


def test_copilot_device_login_uses_sdk_flow_and_cancels_invalid_device_code(monkeypatch):
    from copilot._generated.rpc import (
        AccountAuthenticateBeginRequestKind,
        AccountAuthenticateStepKind,
        AuthenticateMethod,
        LoginProviderKind,
    )

    class FakeAuthenticate:
        def __init__(self, steps):
            self.steps = iter(steps)
            self.cancelled = []

        async def begin(self, request):
            assert request.kind == AccountAuthenticateBeginRequestKind.GIT_HUB
            assert request.method == AuthenticateMethod.DEVICE_CODE
            return SimpleNamespace(flow_id="test-flow")

        async def advance(self, request):
            assert request.flow_id == "test-flow"
            return next(self.steps)

        async def cancel(self, request):
            self.cancelled.append(request.flow_id)

    class FakeClient:
        def __init__(self, auth):
            self.rpc = SimpleNamespace(
                account=SimpleNamespace(
                    auth_provider=SimpleNamespace(list=self.list_providers),
                    authenticate=auth,
                )
            )

        async def list_providers(self):
            return [SimpleNamespace(available=True, kind=LoginProviderKind.GIT_HUB)]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

    valid_step = SimpleNamespace(
        kind=AccountAuthenticateStepKind.DEVICE_CODE,
        verification_uri="https://github.com/login/device",
        user_code="ABCD-EFGH",
        expires_in=900,
    )
    complete_step = SimpleNamespace(kind=AccountAuthenticateStepKind.COMPLETED)
    valid_auth = FakeAuthenticate([valid_step, complete_step])

    monkeypatch.setattr(ai, "_copilot_client", lambda: FakeClient(valid_auth))
    codes = []
    ai.copilot_device_login(Event(), codes.append)
    assert [(item.user_code, item.verification_uri) for item in codes] == [
        ("ABCD-EFGH", "https://github.com/login/device"),
    ]
    assert valid_auth.cancelled == []

    invalid_step = SimpleNamespace(
        kind=AccountAuthenticateStepKind.DEVICE_CODE,
        verification_uri="https://example.com/login/device",
        user_code="ABCD-EFGH",
        expires_in=900,
    )
    invalid_auth = FakeAuthenticate([invalid_step])
    monkeypatch.setattr(ai, "_copilot_client", lambda: FakeClient(invalid_auth))
    with pytest.raises(InvoiceError, match="Geräteanmeldedaten"):
        ai.copilot_device_login(Event(), lambda _: None)
    assert invalid_auth.cancelled == ["test-flow"]


def test_suggestion_rejects_duplicate_keys_and_invalid_mapping():
    with pytest.raises(InvoiceError, match="eindeutiges JSON"):
        ai._answer('{"mapping":{},"mapping":{},"notes":[]}')
    with pytest.raises(InvoiceError, match="Mapping v1"):
        ai._answer('{"mapping":{"version":1},"notes":[]}')


def test_suggestion_notes_are_sanitized_before_display(mapping):
    result = ai._answer(json.dumps({"mapping": mapping, "notes": ["Hinweis\ud800"]}))
    assert result.notes == ("Hinweis",)
