"""The one redactor: what may be stored or shown of a message (ADR-0021).

Everything that keeps or displays a payload goes through here: the proxy
capture buffer, the Playground history, the Network Trace records and the
"recent requests" list of a simulator. One module, one list of fields, one
test file (``worker/tests/test_redact.py``).

Rules:

* **Card number.** Masked to the first 6 and last 4 digits
  (:func:`mask_pan`). Found by field (ISO 8583 DE 2, known JSON keys) and by
  value (a run of 12 to 19 digits that passes the Luhn check) in any free
  text or number.
* **Expiry, track data, PIN, PIN block, CVV.** Masked whole. Track 1 and
  track 2 are also found in free text (``PAN=expiry...``, ``PAN^name^...``):
  the card number keeps its first 6 and last 4, the rest is masked.
* **Secret-named keys and credential headers.** Masked whole.
* **ISO 8583 field maps are redacted by field number only.** A retrieval
  reference number or a timestamp can pass the Luhn check by chance; inside a
  DE map the field number already says what a value is. Only entries keyed by
  a field number (1 to 128) get this rule: ``fields`` is an ordinary word in a
  JSON body too, and any other entry is redacted like the rest of the payload.
* **Host-command frames** (payShield and other ``header_echo`` links) keep
  their header, command and codes. ``data`` and ``raw`` are masked whole: they
  carry PIN blocks and keys as free text that no rule can recognise.
* **Form-encoded text** (``card[cvc]=123&amount=10``) is redacted pair by
  pair, by the last name in the key and by value, and stays form-encoded.
* **Reference numbers and times** are not card numbers: a 12-digit value
  under ``rrn`` and a number under a time-named key (``ts``, ``created_at``)
  skip the by-value rule. Nothing else does.
* **Bytes** are replaced by their length. They cannot be inspected safely.

Limits:

* A card number inside a longer run of digits is not found by value. A hex
  dump kept as text is the usual case: the length byte before the number
  makes one longer run. Such data is masked by field, or not kept at all.
* A PIN block, a key or a CVV in free text has no shape to recognise. They
  are masked by the name of their field, and whole in a host-command frame.
* A field named ``key`` is masked only in what an HSM was sent or returned
  (:func:`redact_hsm_payload`). Elsewhere it is a message key.

Every function returns a copy. The input is never changed: a trace record
shares its request with the code that is still answering it.

The mask keeps the format the capture buffer has always used (``*``), which
ADR-0018 relies on to recognise a masked value.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote, unquote_plus

from .crypto import is_secret_key
from .iso8583.tlv import build_tlv, parse_tlv

#: ISO 8583 DEs masked entirely: expiry (14), extended PAN (34), tracks
#: (35, 36, 45), PIN block (52), security control (53). ADR-0018 added 34, 36.
_FULL_MASK_DE = {"14", "34", "35", "36", "45", "52", "53"}
#: DE2 (PAN) gets BIN+last4 masking rather than a full wipe.
_PAN_DE = "2"
#: DE 55 (EMV ICC data) keeps its terminal/cryptogram tags but loses the
#: cardholder tags (ADR-0018): PAN, track 1/2 equivalents, expiry, name.
_EMV_DE = "55"
_EMV_CARD_TAGS = frozenset({"5A", "56", "57", "5F20", "5F24", "9F1F", "9F20", "9F6B"})

#: dict keys that hold an ISO 8583 DE map (redacted by field number).
_DE_MAP_KEYS = {"values", "fields", "de"}
#: dict key that holds the ``{tag: hex}`` view of DE 55.
_EMV_MAP_KEY = "emv"

# Key names below are compared after lower-casing and dropping everything that
# is not a letter or a digit, so ``card_number``, ``cardNumber`` and
# ``Card-Number`` are one name.

#: keys that hold a card number (first 6 and last 4 kept).
_PAN_KEYS = {
    "pan",
    "cardnumber",
    "cardno",
    "ccnumber",
    "accountnumber",
    "primaryaccountnumber",
}
#: keys masked whole: the JSON equivalents of the fully-masked DEs.
_FULL_MASK_KEYS = {
    "track1",
    "track2",
    "track1data",
    "track2data",
    "trackdata",
    "pin",
    "pinblock",
    "cvv",
    "cvv2",
    "cvc",
    "cvc2",
    "securitycode",
    "cardsecuritycode",
    "expiry",
    "expirydate",
    "expirationdate",
    "expmonth",
    "expyear",
    "expirymonth",
    "expiryyear",
    "expirationmonth",
    "expirationyear",
}
#: headers that carry a credential.
_CREDENTIAL_KEYS = {"authorization", "proxyauthorization", "cookie", "setcookie", "xapikey"}
#: names of payment keys (zone, terminal, base derivation, verification and
#: EMV master keys), alone or with a direction in front (``src_zpk``), and the
#: other names an HSM command gives a key or a PIN verification value.
_PAYMENT_KEY_NAME = re.compile(
    r"(?:src|dst|source|dest|destination|old|new|in|out)?"
    r"(?:zmk|zpk|zak|tmk|tpk|tak|lmk|kek|bdk|cvk|pvk|ipek|mdk|imk|mak)"
)
_PAYMENT_KEY_NAMES = {
    "srckey", "dstkey", "sourcekey", "destkey", "destinationkey", "workingkey",
    "sessionkey", "mackey", "pinkey", "keyblock", "pvv",
}  # fmt: skip

#: keys whose 12-digit value is a retrieval reference number, not a card.
_REFERENCE_KEYS = {"rrn", "retrievalreferencenumber", "retrievalrefnumber"}
#: keys that name a point in time (``ts``, ``created_at``, ``startTime``).
_TIME_KEY_SNAKE = re.compile(r"(?:^|[_\-.])(?:at|ts|time|timestamp|millis|ms)$")
_TIME_KEY_CAMEL = re.compile(r"[a-z0-9](?:At|Ts|Time|Timestamp|Millis|Ms)$")
#: form-encoded text: ``name=value`` pairs joined by ``&``, no white space,
#: every name starting with a letter (the first may be a URL or a path with
#: its query). Track 2 (``PAN=expiry...``) is not one.
_FORM_TEXT = re.compile(r"[A-Za-z_/][^=&\s]*=[^&\s]*(?:&[A-Za-z_][^=&\s]*=[^&\s]*)*")
_FORM_KEY_PART = re.compile(r"[^\[\]]+")

#: the free text of a host-command frame, and the key a key command returned.
_HOST_COMMAND_FREE_TEXT = ("data", "raw", "key")

#: a run of 12 to 19 digits that is not part of a longer run.
_PAN_RUN = re.compile(r"(?<![0-9])[0-9]{12,19}(?![0-9])")
#: track 2 in text: card number, ``=`` (or ``D`` in a hex rendering), then
#: expiry, service code and discretionary data.
_TRACK2 = re.compile(
    r"(?<![0-9A-Fa-f])([0-9]{12,19})(=[0-9]{4,}|D[0-9]{4,}F?)(?![0-9A-Fa-f])"
    r"|(?<![0-9])([0-9]{12,19})(=[0-9]{4,})"
)
#: track 1 in text: card number, ``^name^``, then expiry and the rest.
_TRACK1 = re.compile(r"(?<![0-9])([0-9]{12,19})\^([^^\n]{2,26})\^([0-9]{4,}[^?\s]*)")
#: JSON text larger than this is scanned as plain text, not parsed.
_MAX_JSON_TEXT = 262144
#: nesting deeper than this is dropped, never passed through.
_MAX_DEPTH = 24
_TOO_DEEP = "[redacted: nested too deep]"


def mask_pan(pan: str) -> str:
    """Mask a PAN to ``BIN(6) + middle '*' + last4``. Short values are fully
    masked (nothing safe to reveal). Idempotent: a masked PAN stays as it is."""
    s = str(pan or "")
    if len(s) <= 10:
        return "*" * len(s)
    return s[:6] + ("*" * (len(s) - 10)) + s[-4:]


def luhn_ok(digits: str) -> bool:
    """True when a string of digits passes the Luhn check."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = ord(ch) - 48
        if i % 2:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _mask_whole(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (dict, list, tuple, bytes, bytearray)):
        return "********"
    return "*" * len(str(value))


def redact_text(text: str) -> str:
    """Free text with every card number masked. A card number is a run of 12
    to 19 digits that passes the Luhn check."""
    if len(text) < 12:
        return text

    def track2(m: re.Match) -> str:
        pan, tail = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        if not luhn_ok(pan):
            return m.group()
        return mask_pan(pan) + tail[0] + "*" * (len(tail) - 1)

    def track1(m: re.Match) -> str:
        if not luhn_ok(m.group(1)):
            return m.group()
        name, tail = "*" * len(m.group(2)), "*" * len(m.group(3))
        return f"{mask_pan(m.group(1))}^{name}^{tail}"

    if "^" in text:
        text = _TRACK1.sub(track1, text)
    if "=" in text or "D" in text:
        text = _TRACK2.sub(track2, text)
    return _PAN_RUN.sub(lambda m: mask_pan(m.group()) if luhn_ok(m.group()) else m.group(), text)


def redact_emv(value: Any) -> Any:
    """DE 55 without the cardholder tags (``_EMV_CARD_TAGS``), still a valid
    BER-TLV hex string. A value that is not hex, or that does not parse back to
    exactly the bytes it came from, is masked whole: a partial parse must never
    let card data through. Idempotent."""
    text = "".join(str(value or "").split()).upper()
    if not text:
        return value
    try:
        nodes = parse_tlv(text)
        if build_tlv(nodes) != text:
            return "*" * len(str(value))
    except (ValueError, IndexError, KeyError):
        return "*" * len(str(value))

    def keep(items: list[dict]) -> list[dict]:
        out = []
        for node in items:
            if node["tag"] in _EMV_CARD_TAGS:
                continue
            if "children" in node:
                node = {**node, "children": keep(node["children"])}
            out.append(node)
        return out

    return build_tlv(keep(nodes))


def _redact_de(key: str, val: Any) -> Any:
    if key == _PAN_DE:
        return mask_pan(str(val))
    if key in _FULL_MASK_DE:
        return "*" * len(str(val))
    if key == _EMV_DE:
        return redact_emv(val)
    return val


def redact_values(values: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of an ISO 8583 DE map with sensitive elements masked.
    Idempotent, so a builder may apply it again to rows already redacted.

    Handles both shapes a DE map takes: ``{de: value}`` and the raw decode
    ``{de: {"value": value, ...}}``."""
    out: dict[str, Any] = {}
    for de, val in (values or {}).items():
        key = str(de)
        if isinstance(val, dict):
            if key == _PAN_DE or key in _FULL_MASK_DE or key == _EMV_DE:
                # only ``value`` is kept readable; any other rendering of the
                # same field (raw, hex) would repeat the clear data
                out[key] = {
                    k: (_redact_de(key, v) if k == "value" else _mask_whole(v))
                    for k, v in val.items()
                }
            else:
                out[key] = dict(val)
        else:
            out[key] = _redact_de(key, val)
    return out


def _redact_emv_map(tags: dict[str, Any]) -> dict[str, Any]:
    """The ``{tag: hex}`` view of DE 55 with the cardholder tags masked."""
    return {
        k: (_mask_whole(v) if str(k).upper() in _EMV_CARD_TAGS else v) for k, v in tags.items()
    }


def _norm(key: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def _redact_str(text: str, depth: int) -> str:
    # a JSON document carried as text (an HTTP body kept raw): redact it by key
    # as well as by value, and hand it back as text
    if len(text) <= _MAX_JSON_TEXT:
        head = text.lstrip()[:1]
        if head in ("{", "["):
            try:
                doc = json.loads(text)
            except ValueError:
                doc = None
            if isinstance(doc, (dict, list)):
                return json.dumps(_redact(doc, depth + 1, None), ensure_ascii=False)
        if "=" in text and depth <= _MAX_DEPTH and _FORM_TEXT.fullmatch(text):
            return _redact_form(text, depth)
    return redact_text(text)


def _redact_form(text: str, depth: int) -> str:
    """Form-encoded text, redacted pair by pair. The name of a pair is the
    last non-numeric part of its key (``card[cvc]`` is ``cvc`` under ``card``,
    ``items[0]`` is ``items``). A pair that needs no change is kept exactly as
    it was written."""
    out = []
    for pair in text.split("&"):
        raw_key, _, raw_val = pair.partition("=")
        # a URL kept as text: the first name follows the "?"
        parts = _FORM_KEY_PART.findall(unquote_plus(raw_key).rpartition("?")[2])
        names = [p for p in parts if not p.isdigit()] or parts
        name = names[-1] if names else ""
        parent = names[-2] if len(names) > 1 else None
        value = unquote_plus(raw_val)
        redacted = _redact_item(name, value, depth + 1, parent)
        # a card number can sit in the key too: ``seen[4111...]=1``
        key = unquote_plus(raw_key)
        safe_key = redact_text(key)
        if redacted == value and safe_key == key:
            out.append(pair)
            continue
        key_text = raw_key if safe_key == key else quote(safe_key, safe="[]*")
        val_text = raw_val if redacted == value else quote(str(redacted), safe="*")
        out.append(f"{key_text}={val_text}")
    return "&".join(out)


def _is_de_entry(key: Any, val: Any) -> bool:
    """True for one entry of an ISO 8583 DE map: a field number with a scalar
    value or with the raw decode ``{"value": ...}``."""
    text = str(key)
    if not (text.isdigit() and 1 <= int(text) <= 128):
        return False
    if isinstance(val, dict):
        return "value" in val
    return not isinstance(val, (list, tuple))


def _is_host_command(doc: dict) -> bool:
    """True for a host-command frame as the ``header_echo`` codecs and the HSM
    adapters build it: a command (or a response code) with free-text ``data``."""
    if not isinstance(doc.get("data"), str):
        return False
    if not (isinstance(doc.get("command"), str) or isinstance(doc.get("response_code"), str)):
        return False
    return any(k in doc for k in ("header", "raw", "action", "error_code"))


def _not_a_card(key: Any, nk: str, val: Any) -> bool:
    """True when the key says the number is a reference or a time."""
    if isinstance(val, bool) or not isinstance(val, (str, int)):
        return False
    text = str(val)
    if not text.isdigit():
        return False
    if nk in _REFERENCE_KEYS:
        return len(text) == 12
    k = str(key)
    if _TIME_KEY_SNAKE.search(k.lower()) or _TIME_KEY_CAMEL.search(k):
        return isinstance(val, int) or len(text) == 13
    return False


def _redact_item(k: Any, v: Any, depth: int, parent: str | None) -> Any:
    """One ``key: value`` of a mapping, by key first and by value after."""
    lk = str(k).lower()
    nk = _norm(k)
    if lk in _DE_MAP_KEYS and isinstance(v, dict):
        if depth > _MAX_DEPTH:
            return _TOO_DEEP
        out: dict[Any, Any] = {}
        for de, val in v.items():
            if _is_de_entry(de, val):
                out[de] = redact_values({de: val})[str(de)]
            else:
                out[de] = _redact_item(de, val, depth + 1, str(k))
        return out
    if lk == _EMV_MAP_KEY and isinstance(v, dict):
        return _redact_emv_map(v)
    is_scalar = isinstance(v, (str, int)) and not isinstance(v, bool)
    if is_scalar and (nk in _PAN_KEYS or (nk == "number" and "card" in _norm(parent or ""))):
        return mask_pan(str(v))
    if (
        nk in _FULL_MASK_KEYS
        or nk in _CREDENTIAL_KEYS
        or nk in _PAYMENT_KEY_NAMES
        or _PAYMENT_KEY_NAME.fullmatch(nk)
        or is_secret_key(str(k), parent)
    ):
        return _mask_whole(v)
    if _not_a_card(k, nk, v):
        return v
    return _redact(v, depth + 1, str(k))


def _redact(payload: Any, depth: int, parent: str | None) -> Any:
    if isinstance(payload, str):
        return _redact_str(payload, depth)
    if isinstance(payload, bool) or payload is None:
        return payload
    if isinstance(payload, int):
        text = str(payload)
        if 12 <= len(text) <= 19 and luhn_ok(text):
            return mask_pan(text)
        return payload
    if isinstance(payload, (bytes, bytearray, memoryview)):
        return f"[bytes:{len(payload)}]"
    if isinstance(payload, (list, tuple)):
        if depth > _MAX_DEPTH:
            return _TOO_DEEP
        return [_redact(v, depth + 1, parent) for v in payload]
    if not isinstance(payload, dict):
        return payload
    if depth > _MAX_DEPTH:
        return _TOO_DEEP
    host_command = _is_host_command(payload)
    out: dict[Any, Any] = {}
    for k, v in payload.items():
        if host_command and k in _HOST_COMMAND_FREE_TEXT and isinstance(v, str):
            out[k] = _mask_whole(v)
        else:
            out[k] = _redact_item(k, v, depth, parent)
    return out


def redact_payload(payload: Any) -> Any:
    """A deep copy of ``payload`` that is safe to store or show.

    Never raises and never changes its input. See the module text for the
    rules."""
    return _redact(payload, 0, None)


def _mask_bare_keys(doc: Any, depth: int = 0) -> Any:
    """A copy of ``doc`` with every value under a key named ``key`` masked."""
    if depth > _MAX_DEPTH:
        return _TOO_DEEP
    if isinstance(doc, dict):
        return {
            k: (_mask_whole(v) if _norm(k) == "key" else _mask_bare_keys(v, depth + 1))
            for k, v in doc.items()
        }
    if isinstance(doc, (list, tuple)):
        return [_mask_bare_keys(v, depth + 1) for v in doc]
    return doc


def redact_hsm_payload(payload: Any) -> Any:
    """:func:`redact_payload` for what was sent to or came from an HSM. There
    a field named ``key`` is key material. Elsewhere it is a message key (a
    Kafka record, a NATS header) and stays readable."""
    return redact_payload(_mask_bare_keys(payload))


def redact_trace(rec: dict) -> dict:
    """A copy of one Network Trace record with its payloads redacted: the
    inbound ``request`` and each downstream call's ``request`` and
    ``response``. Ids, timings and statuses are kept as they are. An error
    text is scanned for card numbers, since an exception may quote a
    payload."""
    out = dict(rec)
    if "request" in out:
        out["request"] = redact_payload(out["request"])
    if isinstance(out.get("error"), str):
        out["error"] = redact_text(out["error"])
    calls = out.get("calls")
    if isinstance(calls, list):
        redacted = []
        for call in calls:
            if isinstance(call, dict):
                call = dict(call)
                redact = redact_hsm_payload if call.get("kind") == "hsm" else redact_payload
                for side in ("request", "response"):
                    if side in call:
                        call[side] = redact(call[side])
                if isinstance(call.get("error"), str):
                    call["error"] = redact_text(call["error"])
            redacted.append(call)
        out["calls"] = redacted
    return out
