"""Explicit, rule-only suggestions from fixed OpenAI and Anthropic API endpoints."""

import json
import re
from dataclasses import dataclass
from difflib import unified_diff
from importlib.resources import files
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .invoice import HEADER, LINE, InvoiceError
from .mappings import Mapping, mapping_bytes, parse_mapping

MAX_API_RESPONSE = 2 * 1024 * 1024
MAX_CONTEXT_BYTES = 192 * 1024
MAX_MODEL_COUNT = 1000
API_URLS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
}
SYSTEM_PROMPT = (
    "Du prüfst ausschließlich deklarative PDF-Layoutregeln, keine Rechnungen. "
    "Die Eingabe enthält kein PDF, keinen extrahierten PDF-Text und keine Rechnungsentwürfe. "
    "Finde exakte oder wahrscheinliche Duplikate und nenne nur Verbesserungen, die durch "
    "die mitgesendete Regelspezifikation und Regeln direkt begründet sind. Erfinde keine "
    "Anker, Texte, Feldwerte oder Koordinaten. Wenn keine sichere Änderung begründet ist, "
    "gib die aktuelle Regel unverändert zurück. Antworte ausschließlich als JSON-Objekt "
    "mit genau den Schlüsseln mapping (vollständiges Mapping v1) und notes "
    "(Array mit höchstens 8 kurzen deutschen Hinweisen)."
)


@dataclass(frozen=True)
class AISuggestion:
    """A validated rule proposal and bounded explanatory notes."""

    mapping: Mapping
    notes: tuple[str, ...]


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _provider(provider: str) -> str:
    if provider not in API_URLS:
        raise InvoiceError("Unbekannter KI-Anbieter.")
    return provider


def _credentials(api_key: str) -> str:
    key = api_key.strip()
    if not key or len(key) > 4096 or any(char.isspace() or ord(char) < 32 for char in key):
        raise InvoiceError("API-Key fehlt oder hat ein ungültiges Format.")
    return key


def _headers(provider: str, api_key: str) -> dict[str, str]:
    result = {"Accept": "application/json"}
    if provider == "openai":
        result["Authorization"] = f"Bearer {api_key}"
    else:
        result["x-api-key"] = api_key
        result["anthropic-version"] = "2023-06-01"
    return result


def _request_json(
    provider: str, api_key: str, path: str, body: dict | None = None,
) -> dict:
    provider = _provider(provider)
    if not path.startswith("/") or "://" in path or "\r" in path or "\n" in path:
        raise InvoiceError("Ungültiger KI-Endpunkt.")
    url = API_URLS[provider] + path
    headers = _headers(provider, api_key)
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=headers)
    try:
        with build_opener(_NoRedirect()).open(request, timeout=45) as response:
            if response.status != 200:
                raise InvoiceError(f"KI-Anbieter antwortete mit HTTP {response.status}.")
            raw = response.read(MAX_API_RESPONSE + 1)
    except HTTPError as exc:
        if exc.code in {401, 403}:
            raise InvoiceError("KI-Anmeldung abgelehnt; API-Key und Kontozugriff prüfen.") from exc
        if exc.code == 429:
            raise InvoiceError("KI-Anbieter begrenzt Anfragen; später erneut versuchen.") from exc
        raise InvoiceError(f"KI-Anbieter antwortete mit HTTP {exc.code}.") from exc
    except (TimeoutError, URLError, OSError) as exc:
        raise InvoiceError("KI-Anbieter nicht erreichbar; Verbindung und Internetzugriff prüfen.") from exc
    if len(raw) > MAX_API_RESPONSE:
        raise InvoiceError("Antwort des KI-Anbieters überschreitet 2 MiB.")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise InvoiceError("KI-Anbieter lieferte ungültiges JSON.") from exc
    if not isinstance(parsed, dict):
        raise InvoiceError("KI-Anbieter lieferte eine ungültige Antwort.")
    return parsed


def list_models(provider: str, api_key: str) -> list[str]:
    """Fetch a provider's available model identifiers only after the user requests it."""
    provider = _provider(provider)
    key = _credentials(api_key)
    path = "/models"
    if provider == "anthropic":
        path += "?" + urlencode({"limit": 100})
    result = _request_json(provider, key, path)
    data = result.get("data")
    if not isinstance(data, list) or len(data) > MAX_MODEL_COUNT:
        raise InvoiceError("KI-Anbieter lieferte keine gültige Modellliste.")
    excluded = ("embedding", "whisper", "dall-e", "moderation", "transcription", "realtime", "tts")
    models = sorted({
        item["id"] for item in data
        if isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", item["id"])
        and not any(term in item["id"].casefold() for term in excluded)
    })
    if not models:
        raise InvoiceError("Keine auswählbaren Textmodelle gefunden.")
    return models


def rule_context(mapping: Mapping, existing: list[Mapping]) -> dict:
    """Build the only rule-related context that may leave the local application."""
    current = parse_mapping(mapping_bytes(mapping))
    issuer = current["selector"]["issuer"]["text"].casefold()
    relevant: dict[bytes, Mapping] = {}
    exact_duplicates = 0
    for candidate in existing:
        validated = parse_mapping(mapping_bytes(candidate))
        if validated["selector"]["issuer"]["text"].casefold() != issuer:
            continue
        body = mapping_bytes(validated)
        if body == mapping_bytes(current):
            exact_duplicates += 1
        else:
            relevant[body] = validated
    schema = json.loads(
        files("e_rechnung").joinpath("mapping-v1.schema.json").read_text(encoding="utf-8")
    )
    fields = {
        "header": {
            key: {"label": field.label, "parser": field.parser,
                  "required": field.required, "rule": field.rule}
            for key, field in HEADER.items()
        },
        "lines": {
            key: {"label": field.label, "parser": field.parser,
                  "required": field.required, "rule": field.rule}
            for key, field in LINE.items()
        },
    }
    context = {
        "mapping_schema": schema,
        "field_rules": fields,
        "current_mapping": current,
        "relevant_existing_mappings": list(relevant.values()),
        "exact_duplicates_in_local_store": exact_duplicates,
    }
    if len(json.dumps(context, ensure_ascii=False).encode("utf-8")) > MAX_CONTEXT_BYTES:
        raise InvoiceError("Regelvorschau überschreitet 192 KiB; Bestandsregeln reduzieren.")
    return context


def mapping_diff(before: Mapping, after: Mapping) -> str:
    """Render a stable, line-oriented diff between validated mapping revisions."""
    old = json.dumps(before, ensure_ascii=False, indent=2, sort_keys=True).splitlines()
    new = json.dumps(after, ensure_ascii=False, indent=2, sort_keys=True).splitlines()
    return "\n".join(unified_diff(old, new, fromfile="bisherige Regel", tofile="KI-Vorschlag"))


def _strict_object(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _answer(text: str) -> AISuggestion:
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise InvoiceError("KI-Regelvorschlag enthält ungültiges Unicode.") from exc
    if size > MAX_API_RESPONSE:
        raise InvoiceError("KI-Regelvorschlag überschreitet 2 MiB.")
    try:
        result = json.loads(text, object_pairs_hook=_strict_object)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise InvoiceError("KI-Antwort ist kein eindeutiges JSON-Regelobjekt.") from exc
    if not isinstance(result, dict) or set(result) != {"mapping", "notes"}:
        raise InvoiceError("KI-Antwort hat nicht das erwartete Format.")
    try:
        mapping = parse_mapping(
            json.dumps(result["mapping"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )
    except (TypeError, ValueError) as exc:
        raise InvoiceError("KI-Regelvorschlag entspricht nicht Mapping v1.") from exc
    notes = result["notes"]
    if (not isinstance(notes, list) or len(notes) > 8
            or any(not isinstance(note, str) or len(note) > 500 for note in notes)):
        raise InvoiceError("KI-Hinweise haben ein ungültiges Format.")
    safe_notes = tuple(
        "".join(
            char for char in note
            if char in "\t\n" or ord(char) >= 32 and not 0xD800 <= ord(char) <= 0xDFFF
        )
        for note in notes
    )
    return AISuggestion(mapping, safe_notes)


def suggest_mapping(
    provider: str, api_key: str, model: str, context: dict,
) -> AISuggestion:
    """Send only the user-previewed mapping context and validate the model response."""
    provider = _provider(provider)
    key = _credentials(api_key)
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", model):
        raise InvoiceError("Ungültige Modellkennung.")
    content = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    if len(content.encode("utf-8")) > MAX_CONTEXT_BYTES:
        raise InvoiceError("Regelvorschau überschreitet 192 KiB.")
    if provider == "openai":
        response = _request_json(provider, key, "/chat/completions", {
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": content},
            ],
            "response_format": {"type": "json_object"},
            "max_completion_tokens": 4096,
        })
        try:
            text = response["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise InvoiceError("OpenAI-Antwort enthält keinen Regelvorschlag.") from exc
    else:
        response = _request_json(provider, key, "/messages", {
            "model": model,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": content}],
            "max_tokens": 4096,
        })
        try:
            text = "".join(
                block["text"] for block in response["content"]
                if isinstance(block, dict) and block.get("type") == "text"
            )
        except (KeyError, TypeError) as exc:
            raise InvoiceError("Anthropic-Antwort enthält keinen Regelvorschlag.") from exc
    if not isinstance(text, str):
        raise InvoiceError("KI-Antwort enthält keinen Text-Regelvorschlag.")
    return _answer(text)
