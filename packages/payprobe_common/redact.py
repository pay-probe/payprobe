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
* **PIN, PIN block, CVV, track data and keys.** Removed, not masked: the
  value becomes the marker ``[removed:<kind>]`` (``pin``, ``pin_block``,
  ``cvv``, ``track``, ``key``, ``hsm_data``), which says what was there and
  not how long it was. Track 1 and track 2 are also found in free text
  (``PAN=expiry...``, ``PAN^name^...``): the card number keeps its first 6
  and last 4, the rest becomes the marker. An empty value stays empty.
* **Expiry, extended PAN, security control data.** Masked whole (``*``).
* **Secret-named keys and credential headers.** Masked whole (``*``).
* **ISO 8583 field maps are redacted by field number only.** A retrieval
  reference number or a timestamp can pass the Luhn check by chance; inside a
  DE map the field number already says what a value is. Only entries keyed by
  a field number (1 to 128) get this rule: ``fields`` is an ordinary word in a
  JSON body too, and any other entry is redacted like the rest of the payload.
* **Host-command frames** (payShield and other ``header_echo`` links) keep
  their header, command and codes. ``data`` and ``raw`` are removed
  (``[removed:hsm_data]``): they carry PIN blocks and keys as free text that
  no rule can recognise.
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

A masked value holds a ``*`` and a removed one is the marker.
:func:`is_masked` recognises both; ADR-0018 uses it so a field that was not
kept never becomes an assertion of a baseline. Redacting twice changes
nothing.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import quote, unquote_plus

from .crypto import is_secret_key
from .iso8583.tlv import build_tlv, parse_tlv

#: ISO 8583 DEs masked entirely: expiry (14), extended PAN (34), security
#: control (53). ADR-0018 added 34.
_FULL_MASK_DE = {"14", "34", "53"}
#: ISO 8583 DEs that are never stored, with the kind the marker names: the
#: tracks (35, 36, 45) and the PIN block (52).
_REMOVED_DE = {"35": "track", "36": "track", "45": "track", "52": "pin_block"}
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
#: keys whose value is never stored, with the kind the marker names.
_REMOVED_KEYS = {
    "track1": "track",
    "track2": "track",
    "track1data": "track",
    "track2data": "track",
    "trackdata": "track",
    "pin": "pin",
    "pinblock": "pin_block",
    "pvv": "pin",
    "cvv": "cvv",
    "cvv2": "cvv",
    "cvc": "cvv",
    "cvc2": "cvv",
    "securitycode": "cvv",
    "cardsecuritycode": "cvv",
}
#: EMV tags that hold track data (track 1, track 2 equivalent, track 2 data).
_EMV_TRACK_TAGS = frozenset({"56", "57", "9F6B"})
#: keys masked whole: the JSON equivalents of the fully-masked DEs.
_FULL_MASK_KEYS = {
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
    "sessionkey", "mackey", "pinkey", "keyblock",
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


_REMOVED_MARK = re.compile(r"\[removed:[a-z_]+\]")


def removed(kind: str) -> str:
    """The marker that stands for data that is never stored."""
    return f"[removed:{kind}]"


def _remove(value: Any, kind: str) -> Any:
    """``value`` replaced by the marker. Nothing stays nothing: an absent or
    empty field held no data, and saying so reveals none."""
    if value is None or (isinstance(value, str) and not value):
        return value
    return removed(kind)


def is_removed(value: Any) -> bool:
    """True for a value that is exactly a ``[removed:<kind>]`` marker."""
    return isinstance(value, str) and _REMOVED_MARK.fullmatch(value) is not None


def is_masked(value: Any) -> bool:
    """True for a string the redactor masked (it holds a ``*``) or removed
    (it holds a marker), in whole or in part."""
    return isinstance(value, str) and ("*" in value or _REMOVED_MARK.search(value) is not None)


def redact_text(text: str) -> str:
    """Free text with every card number masked. A card number is a run of 12
    to 19 digits that passes the Luhn check."""
    if len(text) < 12:
        return text

    def track2(m: re.Match) -> str:
        pan, tail = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        if not luhn_ok(pan):
            return m.group()
        return mask_pan(pan) + tail[0] + removed("track")

    def track1(m: re.Match) -> str:
        if not luhn_ok(m.group(1)):
            return m.group()
        return f"{mask_pan(m.group(1))}^{removed('track')}"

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
    if key in _REMOVED_DE:
        return _remove(val, _REMOVED_DE[key])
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
            if key in _REMOVED_DE:
                out[key] = {k: _remove(v, _REMOVED_DE[key]) for k, v in val.items()}
            elif key == _PAN_DE or key in _FULL_MASK_DE or key == _EMV_DE:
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
    """The ``{tag: hex}`` view of DE 55 with the cardholder tags masked, and
    the tags that hold track data removed."""
    out: dict[str, Any] = {}
    for k, v in tags.items():
        tag = str(k).upper()
        if tag in _EMV_TRACK_TAGS:
            out[k] = _remove(v, "track")
        elif tag in _EMV_CARD_TAGS:
            out[k] = _mask_whole(v)
        else:
            out[k] = v
    return out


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
        val_text = raw_val if redacted == value else quote(str(redacted), safe="*[]:")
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
    if nk in _REMOVED_KEYS:
        return _remove(v, _REMOVED_KEYS[nk])
    if nk in _PAYMENT_KEY_NAMES or _PAYMENT_KEY_NAME.fullmatch(nk):
        return _remove(v, "key")
    if nk in _FULL_MASK_KEYS or nk in _CREDENTIAL_KEYS or is_secret_key(str(k), parent):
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
            out[k] = _remove(v, "key" if k == "key" else "hsm_data")
        else:
            out[k] = _redact_item(k, v, depth, parent)
    return out


def redact_payload(payload: Any) -> Any:
    """A deep copy of ``payload`` that is safe to store or show.

    Never raises and never changes its input. See the module text for the
    rules."""
    return _redact(payload, 0, None)


def sensitive_paths(payload: Any) -> list[str]:
    """Field paths in ``payload`` that hold a value the redactor would mask or
    remove — a full PAN, PIN, PIN block, CVV, track data, an HSM command or a
    key in the clear. The data-leak check of a security run (ADR-0021) uses this
    to say *where* a response leaked, never the value. Computed by comparing the
    payload with its redacted copy: a path differs exactly where something
    sensitive was present. Never raises."""
    out: list[str] = []
    try:
        _diff_paths(payload, redact_payload(payload), "", out)
    except Exception:  # noqa: BLE001 - a scan must never raise into a run
        return out
    return sorted(set(out))


def _diff_paths(orig: Any, red: Any, path: str, out: list[str]) -> None:
    if isinstance(orig, dict) and isinstance(red, dict):
        for k in orig:
            child = f"{path}.{k}" if path else str(k)
            _diff_paths(orig.get(k), red.get(k), child, out)
    elif isinstance(orig, list) and isinstance(red, list) and len(orig) == len(red):
        for i, (a, b) in enumerate(zip(orig, red)):
            _diff_paths(a, b, f"{path}[{i}]", out)
    elif orig != red:
        out.append(path or "(root)")


# -- finding card numbers (the outbound check of a security run) --------------

#: DEs that carry a card number: the PAN, the extended PAN and the two tracks.
_CARD_DE = ("2", "34", "35", "45")
#: EMV tags that carry one: the PAN (5A) and the track 2 equivalent (57).
_CARD_TAGS = ("5A", "57")
_DIGIT_RUN = re.compile(r"[0-9]{8,19}")


def _emv_cards(value: Any, where: str, found: list[tuple[str, str]]) -> None:
    """Card numbers in a DE 55 hex string. A value that does not parse is
    reported with no digits: it cannot be shown to hold no card."""
    text = "".join(str(value or "").split()).upper()
    if not text:
        return
    try:
        nodes = parse_tlv(text)
    except (ValueError, IndexError, KeyError):
        found.append((f"{where} (not readable)", ""))
        return

    def walk(items: list[dict]) -> None:
        for node in items:
            if "children" in node:
                walk(node["children"])
            elif node["tag"] in _CARD_TAGS:
                _emv_tag_card(node["tag"], node.get("value"), where, found)

    walk(nodes)


def _emv_tag_card(tag: str, value: Any, where: str, found: list[tuple[str, str]]) -> None:
    m = _DIGIT_RUN.match(str(value or "").upper())
    found.append((f"{where} tag {tag}".strip(), m.group() if m else ""))


def _find_cards(payload: Any, where: str, parent: str | None, depth: int, found: list) -> None:
    if depth > _MAX_DEPTH:
        found.append((f"{where} (nested too deep)", ""))
        return
    if isinstance(payload, bool) or payload is None:
        return
    if isinstance(payload, int):
        text = str(payload)
        if 12 <= len(text) <= 19 and luhn_ok(text):
            found.append((where, text))
        return
    if isinstance(payload, str):
        _find_cards_in_text(payload, where, depth, found)
        return
    if isinstance(payload, (list, tuple)):
        for i, v in enumerate(payload):
            _find_cards(v, f"{where}[{i}]", parent, depth + 1, found)
        return
    if not isinstance(payload, dict):
        return
    for k, v in payload.items():
        _find_cards_item(k, v, f"{where}.{k}" if where else str(k), parent, depth, found)


def _find_cards_item(k: Any, v: Any, where: str, parent: str | None, depth: int, found: list):
    lk = str(k).lower()
    nk = _norm(k)
    if lk in _DE_MAP_KEYS and isinstance(v, dict):
        prefix = where.rpartition(".")[0]
        for de, val in v.items():
            if not _is_de_entry(de, val):
                _find_cards_item(de, val, f"{where}.{de}", str(k), depth + 1, found)
                continue
            key = str(de)
            value = val.get("value") if isinstance(val, dict) else val
            spot = f"{prefix} DE {key}".strip()
            if key in _CARD_DE:
                m = _DIGIT_RUN.search(str(value or ""))
                if m:
                    found.append((spot, m.group()))
            elif key == _EMV_DE:
                _emv_cards(value, spot, found)
        return
    if lk == _EMV_MAP_KEY and isinstance(v, dict):
        prefix = where.rpartition(".")[0]
        for tag, val in v.items():
            if str(tag).upper() in _CARD_TAGS:
                _emv_tag_card(str(tag).upper(), val, prefix, found)
        return
    is_scalar = isinstance(v, (str, int)) and not isinstance(v, bool)
    if is_scalar and (nk in _PAN_KEYS or (nk == "number" and "card" in _norm(parent or ""))):
        digits = re.sub(r"[ -]", "", str(v))
        if digits.isdigit() and len(digits) >= 8:
            found.append((where, digits))
            return
    if _not_a_card(k, nk, v):
        return
    _find_cards(v, where, str(k), depth + 1, found)


def _find_cards_in_text(text: str, where: str, depth: int, found: list) -> None:
    if len(text) < 12:
        return
    if len(text) <= _MAX_JSON_TEXT:
        if text.lstrip()[:1] in ("{", "["):
            try:
                doc = json.loads(text)
            except ValueError:
                doc = None
            if isinstance(doc, (dict, list)):
                _find_cards(doc, where, None, depth + 1, found)
                return
        if "=" in text and _FORM_TEXT.fullmatch(text):
            for pair in text.split("&"):
                raw_key, _, raw_val = pair.partition("=")
                key = unquote_plus(raw_key)
                parts = _FORM_KEY_PART.findall(key.rpartition("?")[2])
                names = [p for p in parts if not p.isdigit()] or parts
                name = names[-1] if names else ""
                parent = names[-2] if len(names) > 1 else None
                spot = f"{where}.{name}" if where else name
                _find_cards_item(name, unquote_plus(raw_val), spot, parent, depth + 1, found)
                for m in _PAN_RUN.finditer(key):
                    if luhn_ok(m.group()):
                        found.append((spot, m.group()))
            return
    for m in _PAN_RUN.finditer(text):
        if luhn_ok(m.group()):
            found.append((where, m.group()))


def find_card_numbers(payload: Any) -> list[tuple[str, str]]:
    """Every card number in a payload about to be sent, as ``(where, digits)``.

    The same fields and the same by-value rule as the redactor: DE 2, 34, 35
    and 45, EMV tags 5A and 57, card-number keys, and any run of 12 to 19
    digits that passes the Luhn check in a text or a number. A card field is
    reported whatever its check digit says. ``where`` is a path or a field
    number. The digits are for a range check by the caller and must not be
    stored, logged or put in an error."""
    found: list[tuple[str, str]] = []
    _find_cards(payload, "", None, 0, found)
    return found


def _mask_bare_keys(doc: Any, depth: int = 0) -> Any:
    """A copy of ``doc`` with every value under a key named ``key`` removed."""
    if depth > _MAX_DEPTH:
        return _TOO_DEEP
    if isinstance(doc, dict):
        return {
            k: (_remove(v, "key") if _norm(k) == "key" else _mask_bare_keys(v, depth + 1))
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


def redact_at(path: Any, value: Any) -> Any:
    """Redact one value by the name of the field it was read from, given as
    a dotted path (``fields.52``, ``response.card.cvv``). An assertion keeps
    its expected and actual value next to the path, not under the key, so
    the redactor would not know what it is looking at."""
    parts = [p for p in re.split(r"[.\[\]]+", str(path or "")) if p]
    if not parts:
        return redact_payload(value)
    doc: Any = value
    for part in reversed(parts):
        doc = {part: doc}
    out = redact_payload(doc)
    for part in parts:
        if not isinstance(out, dict) or part not in out:
            return redact_payload(value)
        out = out[part]
    return out


#: a URL (or a path) with a query string inside a line of text.
_URL_WITH_QUERY = re.compile(r"""[^\s"'<>]+\?[^\s"'<>]*=[^\s"'<>]*""")


def redact_log_text(text: str) -> str:
    """A log line: the query string of every URL in it is redacted pair by
    pair, by the name of each parameter, the way a stored payload is
    (``cvv=`` is removed, ``api_key=`` is starred, ``pan=`` keeps first 6 and
    last 4). Then every card number left anywhere in the line is masked."""
    if "?" in text and "=" in text:

        def url(m: re.Match) -> str:
            head, _, query = m.group().partition("?")
            if _FORM_TEXT.fullmatch(query):
                query = _redact_form(query, 0)
            return f"{head}?{query}"

        text = _URL_WITH_QUERY.sub(url, text)
    return redact_text(text)


class CardLogFilter(logging.Filter):
    """A logging filter that masks card numbers in a log line, and the
    sensitive values of a URL's query string. For a logger this code does not
    own and that prints what it was given, such as the HTTP client's request
    line with the whole URL. Install it with :func:`mask_cards_in_logger`."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            text = record.getMessage()
            masked = redact_log_text(text)
            if masked != text:
                record.msg, record.args = masked, None
        except Exception:  # noqa: BLE001 - a log filter never breaks the caller
            pass
        return True


def mask_cards_in_logger(*names: str) -> None:
    """Mask card numbers in every line of the named loggers. Safe to call
    more than once."""
    for name in names:
        logger = logging.getLogger(name)
        if not any(isinstance(f, CardLogFilter) for f in logger.filters):
            logger.addFilter(CardLogFilter())

