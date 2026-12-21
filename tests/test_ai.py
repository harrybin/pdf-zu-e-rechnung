"""AI calls are rule-only, opt-in and strictly validated without live credentials."""

import json
import base64
import asyncio
import os
import sys
import types
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

import e_rechnung.ai as ai
from e_rechnung.extract import Candidate, FieldReview, Review, merge_ai_suggestions
from e_rechnung.invoice import Draft, InvoiceError, Origin, Status
from e_rechnung.mappings import mapping_bytes, parse_mapping
from e_rechnung.pdf import PdfSource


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


def test_copilot_authentication_status_comes_from_sdk(monkeypatch):
    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get_auth_status(self):
            return SimpleNamespace(is_authenticated=True)

    monkeypatch.setattr(ai, "_copilot_client", FakeClient)
    assert ai.copilot_is_authenticated() is True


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


def test_visual_batch_cancellation_aborts_copilot_request():
    cancel = Event()
    aborted = []

    class FakeSession:
        async def send_and_wait(self, *_args, **_kwargs):
            await asyncio.Event().wait()

        async def abort(self):
            aborted.append(True)

    async def run():
        request = asyncio.create_task(
            ai._send_and_wait_cancellable(FakeSession(), "prompt", cancel, timeout=120)
        )
        await asyncio.sleep(0)
        cancel.set()
        with pytest.raises(InvoiceError, match="KI-Mapping abgebrochen"):
            await request

    asyncio.run(run())
    assert aborted == [True]


def test_visual_batch_cancellation_reports_abort_failure():
    cancel = Event()
    cancel.set()

    class FakeSession:
        async def send_and_wait(self, *_args, **_kwargs):
            await asyncio.Event().wait()

        async def abort(self):
            raise RuntimeError("abort failed")

    async def run():
        with pytest.raises(ai.CopilotAbortError, match="nicht abgebrochen werden"):
            await ai._send_and_wait_cancellable(FakeSession(), "prompt", cancel, timeout=120)

    asyncio.run(run())


@pytest.mark.parametrize("image_limit", [1, 2])
def test_visual_batch_keeps_every_document_and_uses_text_when_images_do_not_fit(
    monkeypatch, sample, mapping, image_limit,
):
    from e_rechnung.extract import geometry

    source, raw = PdfSource.open(sample)
    calls = []

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def send_and_wait(self, prompt, *, attachments, timeout):
            calls.append((json.loads(prompt), attachments))
            return SimpleNamespace(data=SimpleNamespace(content=json.dumps({
                "rules": {"R1": mapping},
                "documents": {"2": {"mapping": "R1", "notes": [],
                                    "values": {"header": {"BT-1": "SYN-002"}, "lines": []}}},
            }), tool_requests=None))

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def list_models(self):
            vision = SimpleNamespace(
                supported_media_types=["image/png"], max_prompt_images=image_limit,
                max_prompt_image_size=20_000_000,
            )
            return [SimpleNamespace(id="vision-model", capabilities=SimpleNamespace(
                supports=SimpleNamespace(vision=True),
                limits=SimpleNamespace(vision=vision, max_prompt_tokens=100_000,
                                       max_context_window_tokens=120_000, max_output_tokens=16_000),
            ))]

        async def create_session(self, **kwargs):
            assert kwargs["tools"] == {"available_tools": []}
            return FakeSession()

    monkeypatch.setattr(ai, "_copilot_client", FakeClient)
    first = ai.VisualInput(source, geometry(raw), (mapping,))
    second_path = sample.with_name("second.pdf")
    second_path.write_bytes(raw)
    second_source, second_raw = PdfSource.open(second_path)
    second = ai.VisualInput(second_source, geometry(second_raw), (mapping,))
    missing, found = ai.suggest_visual_batch((first, second), Event(), lambda _: None)
    assert isinstance(missing, InvoiceError)
    assert isinstance(found, ai.VisualSuggestion)
    assert found.mapping == mapping and found.header == {"BT-1": "SYN-002"}
    [(context, attachments)] = calls
    assert set(context["documents"]) == {"1", "2"}
    assert all("SYN-001" in str(doc["pages"]["1"]) and doc["layout_hints"] == [1]
               for doc in context["documents"].values())
    assert context["rules_by_id"] == {"1": mapping}
    assert "BT-1" in context["field_rules"]["header"]
    assert [attachment["displayName"] for attachment in attachments] == (
        ["Dokument 1 - Seite 1.png", "Dokument 2 - Seite 1.png"] if image_limit == 2 else []
    )
    assert all(attachment["mimeType"] == "image/png" and
               base64.b64decode(attachment["data"]).startswith(b"\x89PNG\r\n\x1a\n")
               for attachment in attachments)


def test_visual_batch_sends_at_most_five_documents_per_request(sample, monkeypatch):
    from e_rechnung.extract import geometry

    source, raw = PdfSource.open(sample)
    document = ai.VisualInput(source, geometry(raw), ())
    calls = []
    progress = []

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def send_and_wait(self, prompt, *, attachments, timeout):
            documents = json.loads(prompt)["documents"]
            calls.append((len(documents), timeout))
            answer = {"documents": {
                key: {"mapping": None, "notes": [],
                      "values": {"header": {"BT-1": f"SYN-{len(calls)}-{key}"}, "lines": []}}
                for key in documents
            }}
            return SimpleNamespace(data=SimpleNamespace(content=json.dumps(answer), tool_requests=None))

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def list_models(self):
            return [SimpleNamespace(id="text-model", capabilities=SimpleNamespace(
                supports=SimpleNamespace(vision=False),
                limits=SimpleNamespace(vision=None, max_prompt_tokens=100_000,
                                       max_context_window_tokens=120_000, max_output_tokens=16_000),
            ))]

        async def create_session(self, **_kwargs):
            return FakeSession()

    monkeypatch.setattr(ai, "_copilot_client", FakeClient)
    results = ai.suggest_visual_batch((document,) * 10, Event(), progress.append)
    assert calls == [(5, 600), (5, 600)]
    assert [result.header["BT-1"] for result in results] == [
        f"SYN-{chunk}-{index}" for chunk in (1, 2) for index in range(1, 6)
    ]
    assert any("Teilstapel 1/2" in message for message in progress)
    assert any("Teilstapel 2/2" in message for message in progress)


def test_visual_batch_failure_does_not_return_partial_results(monkeypatch):
    calls = []

    def chunk(documents, cancel, progress):
        calls.append(len(documents))
        if len(calls) == 2:
            raise ai.CopilotTimeout("synthetic")
        return (ai.VisualSuggestion(None, (), {}, ()),) * len(documents)

    monkeypatch.setattr(ai, "_suggest_visual_chunk", chunk)
    with pytest.raises(ai.CopilotTimeout):
        ai.suggest_visual_batch(tuple(range(10)), Event(), lambda _: None)
    assert calls == [5, 5]


def test_visual_batch_cancellation_stops_before_next_chunk(monkeypatch):
    cancel = Event()
    calls = []

    def chunk(documents, _cancel, _progress):
        calls.append(len(documents))
        cancel.set()
        return (ai.VisualSuggestion(None, (), {}, ()),) * len(documents)

    monkeypatch.setattr(ai, "_suggest_visual_chunk", chunk)
    with pytest.raises(InvoiceError, match="abgebrochen"):
        ai.suggest_visual_batch(tuple(range(10)), cancel, lambda _: None)
    assert calls == [5]


def test_copilot_timeout_is_distinguished_without_exposing_provider_details():
    class FakeSession:
        async def send_and_wait(self, *_args, **_kwargs):
            raise TimeoutError("PRIVATE-INVOICE-TOKEN")

    with pytest.raises(ai.CopilotTimeout, match="Zeitlimit") as error:
        asyncio.run(ai._send_and_wait_cancellable(FakeSession(), "synthetic", Event(), timeout=1))
    assert "PRIVATE-INVOICE-TOKEN" not in str(error.value)


def test_visual_batch_reports_context_limit_before_contacting_provider(sample, monkeypatch):
    from e_rechnung.extract import geometry

    source, raw = PdfSource.open(sample)
    document = ai.VisualInput(source, geometry(raw), ())
    monkeypatch.setattr(ai, "MAX_CONTEXT_BYTES", 1)
    monkeypatch.setattr(ai, "_copilot_client", lambda: pytest.fail("unexpected provider request"))
    phases = []
    with pytest.raises(ai.CopilotContextLimit):
        ai.suggest_visual_batch((document,), Event(), phases.append)
    assert phases == ["PDF-Text und Layoutregeln werden vorbereitet: 1/1…"]


@pytest.mark.parametrize("opening", ["```json", "```JSON", "```"])
def test_visual_response_accepts_single_json_code_fence(opening):
    text = json.dumps({
        "mapping": None, "notes": [], "values": {
            "header": {"BT-1": "SYN-001"}, "lines": [],
        },
    })
    result = ai._visual_answer(f" \n{opening}\r\n{text}\r\n```\n ")
    assert result.header == {"BT-1": "SYN-001"}


@pytest.mark.parametrize("text", [
    '```json\n{"mapping": null, "mapping": null, "notes": [], "values": {}}\n```',
    'Explanation\n```json\n{"mapping": null}\n```',
    '```json\n{"mapping": null}\n```\nExtra',
    '```python\n{"mapping": null}\n```',
    '```json\n{"mapping": null}\n```json\n{"mapping": null}\n```',
])
def test_visual_response_rejects_ambiguous_or_invalid_fenced_json(text):
    with pytest.raises(InvoiceError, match="eindeutiges JSON"):
        ai._visual_answer(text)


def test_visual_response_accepts_partial_values_and_rejects_bad_fields():
    response = {
        "mapping": None, "notes": [], "values": {
            "header": {"BT-109": "120.50"},
            "lines": [{"BT-126": "1", "BT-129": "2.00"}],
        },
    }
    result = ai._visual_answer(json.dumps(response))
    assert result.header == {"BT-109": "120.5"}
    assert result.lines == ({"BT-126": "1", "BT-129": "2"},)
    response["values"]["header"]["BT-109"] = "not-a-number"
    with pytest.raises(InvoiceError, match="BT-109"):
        ai._visual_answer(json.dumps(response))


def test_visual_response_validates_shared_position_values():
    response = {
        "mapping": None, "notes": [], "values": {
            "header": {"BT-5": "eur"}, "lines": [],
            "common_line": {"BT-130": "HUR", "BT-151": "S", "BT-152": "19.00"},
        },
    }
    parsed = ai._visual_answer(json.dumps(response))
    assert parsed.header == {"BT-5": "EUR"}
    assert parsed.common_line == {"BT-130": "HUR", "BT-151": "S", "BT-152": "19"}
    response["values"]["common_line"]["BT-152"] = "0"
    with pytest.raises(InvoiceError, match="widersprechen"):
        ai._visual_answer(json.dumps(response))
    response["values"]["common_line"] = {"BT-129": "2"}
    with pytest.raises(InvoiceError, match="ungültiges Format"):
        ai._visual_answer(json.dumps(response))


def test_shared_ai_position_values_do_not_need_row_ids_but_respect_conflicts():
    review = Review({}, ({}, {}), ())
    draft = Draft({}, ({}, {}))
    merged = merge_ai_suggestions(
        review, draft, {"BT-5": "EUR"}, (),
        {"BT-130": "HUR", "BT-151": "S", "BT-152": "19"},
    )
    assert all(row["BT-152"].state == Status.SUGGESTED for row in merged.lines)
    assert all(row["BT-130"].candidates[0].source.kind == "ai" for row in merged.lines)
    assert merged.header["BT-5"].state == Status.SUGGESTED

    conflict = Candidate("7", Origin("label", 1, (0.1, 0.1, 0.2, 0.2)), 2, "label")
    review = Review({}, ({"BT-152": FieldReview(Status.SUGGESTED, (conflict,))}, {}), ())
    merged = merge_ai_suggestions(review, draft, {}, (), {"BT-151": "S", "BT-152": "19"})
    assert merged.lines[0]["BT-152"].candidates[0].text == "7"
    assert "BT-152" not in merged.lines[1] and "BT-151" not in merged.lines[1]
    assert any("nicht übernommen" in note for note in merged.notes)

    zero_category = Candidate("Z", Origin("label", 1, (0.1, 0.1, 0.2, 0.2)), 2, "label")
    review = Review({}, ({"BT-151": FieldReview(Status.SUGGESTED, (zero_category,))}, {}), ())
    merged = merge_ai_suggestions(review, draft, {}, (), {"BT-152": "19"})
    assert "BT-152" not in merged.lines[1]
    assert any("nicht übernommen" in note for note in merged.notes)


def test_ai_values_remain_unconfirmed_and_conflicting_rows_are_not_misattributed():
    local = Candidate("2", Origin("label", 1, (0.1, 0.1, 0.2, 0.2)), 2, "label")
    review = Review(
        {"BT-1": FieldReview(Status.SUGGESTED, (local,))},
        ({"BT-126": FieldReview(Status.SUGGESTED, (local,))},),
        (),
    )
    merged = merge_ai_suggestions(
        review, Draft({}, ({},)), {"BT-1": "3", "BT-44": "Synthetic buyer"},
        ({"BT-126": "1", "BT-153": "Synthetic item"},),
    )
    assert merged.header["BT-1"].state == Status.AMBIGUOUS
    assert merged.header["BT-44"].state == Status.SUGGESTED
    assert merged.header["BT-44"].candidates[0].source.kind == "ai"
    assert "BT-153" not in merged.lines[0]
    assert any("nicht eindeutig zuordenbar" in note for note in merged.notes)

    merged = merge_ai_suggestions(
        review, Draft({}, ({},)), {}, ({"BT-126": "2", "BT-153": "Synthetic item"},),
    )
    assert merged.lines[0]["BT-153"].candidates[0].source.kind == "ai"
    assert merged.lines[0]["BT-153"].state == Status.SUGGESTED


def test_visual_mapping_rejects_changed_original_and_cancellation(sample):
    source, original = PdfSource.open(sample)
    canceled = Event()
    canceled.set()
    with pytest.raises(InvoiceError, match="abgebrochen"):
        ai._render_invoice(source, canceled)
    sample.write_bytes(original + b"\n% changed")
    with pytest.raises(InvoiceError, match="seit der Prüfung geändert"):
        ai._render_invoice(source, Event())


def test_visual_mapping_renders_all_pages(tmp_path):
    from reportlab.pdfgen import canvas

    path = tmp_path / "synthetic-multipage.pdf"
    pdf = canvas.Canvas(str(path))
    for _ in range(2):
        pdf.drawString(40, 700, "Synthetic invoice")
        pdf.showPage()
    pdf.save()
    source, _ = PdfSource.open(path)
    assert len(ai._render_invoice(source, Event())) == 2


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
