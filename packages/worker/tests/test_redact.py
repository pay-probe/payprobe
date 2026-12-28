"""The one redactor (payprobe_common/redact.py, ADR-0021 Decision 12).

One case per class of data. Every card number here is a public test number.
"""

import json

from payprobe_common.redact import (
    is_masked,
    is_removed,
    mask_pan,
    redact_hsm_payload,
    redact_payload,
    redact_text,
    redact_trace,
    redact_values,
)

PAN = "4111111111111111"
PAN_MASKED = "411111******1111"
PAN2 = "5555555555554444"
TRACK2 = f"{PAN}=30121010000012345678"
PIN_BLOCK = "1A2B3C4D5E6F7081"


def _stars(value) -> bool:
    return bool(value) and set(str(value)) == {"*"}


def _gone(value, kind: str) -> bool:
    """Removed, not masked: the marker names the kind and has no length."""
    return value == f"[removed:{kind}]"


# -- card number ---------------------------------------------------------------


def test_pan_in_an_iso_de_map_keeps_first_six_and_last_four():
    assert redact_values({"2": PAN})["2"] == PAN_MASKED


def test_pan_under_a_known_json_key():
    out = redact_payload({"card_number": PAN, "cardNumber": PAN, "pan": PAN, "amount": 500})
    assert out == {
        "card_number": PAN_MASKED,
        "cardNumber": PAN_MASKED,
        "pan": PAN_MASKED,
        "amount": 500,
    }


def test_pan_found_by_value_under_any_key():
    out = redact_payload({"note": f"paid with {PAN} today", "ref": PAN2})
    assert out["note"] == f"paid with {PAN_MASKED} today"
    assert out["ref"] == "555555******4444"


def test_pan_sent_as_a_json_number():
    assert redact_payload({"number": int(PAN)}) == {"number": PAN_MASKED}


def test_pan_inside_a_json_text_body():
    body = json.dumps({"card": {"number": PAN, "cvc": "123"}, "amount": 10})
    out = json.loads(redact_payload({"body": body})["body"])
    assert out["card"]["number"] == PAN_MASKED
    assert _gone(out["card"]["cvc"], "cvv")
    assert out["amount"] == 10


def test_a_digit_run_that_fails_the_luhn_check_is_kept():
    assert redact_text("order 4111111111111112 shipped") == "order 4111111111111112 shipped"


def test_a_longer_digit_run_is_not_cut_into_a_pan():
    # 24 digits: no card number is that long
    assert redact_text("411111111111111100000000") == "411111111111111100000000"


def test_a_masked_pan_stays_as_it_is():
    assert mask_pan(PAN_MASKED) == PAN_MASKED
    assert redact_payload({"pan": PAN_MASKED}) == {"pan": PAN_MASKED}


# -- ISO 8583: by field only ---------------------------------------------------


def test_iso_fields_are_redacted_by_field_number_not_by_value():
    # a 12-digit RRN that happens to pass the Luhn check must survive in a DE
    # map, or one trace in ten would lose its retrieval reference
    rrn = "000000000018"
    out = redact_values({"2": PAN, "37": rrn, "4": "000000000500", "11": "000001"})
    assert out == {"2": PAN_MASKED, "37": rrn, "4": "000000000500", "11": "000001"}


def test_expiry_is_masked_and_tracks_and_the_pin_block_are_removed_in_a_de_map():
    out = redact_values(
        {"14": "3012", "35": TRACK2, "36": "9" * 30, "45": "B" + PAN, "52": PIN_BLOCK, "53": "01"}
    )
    assert _stars(out["14"]) and _stars(out["53"])
    assert out["35"] == out["36"] == out["45"] == "[removed:track]"
    assert out["52"] == "[removed:pin_block]"


def test_the_raw_decode_shape_is_redacted_too():
    # the responder's raw decode keeps {de: {"value": ...}}
    out = redact_payload(
        {"mti": "0200", "fields": {"2": {"value": PAN}, "52": {"value": PIN_BLOCK}}}
    )
    assert out["fields"]["2"]["value"] == PAN_MASKED
    assert _gone(out["fields"]["52"]["value"], "pin_block")


# -- PIN, PIN block, CVV, track data --------------------------------------------


def test_pin_cvv_and_track_keys_are_removed_and_the_marker_has_no_length():
    out = redact_payload(
        {
            "pin": "1234",
            "pin_block": PIN_BLOCK,
            "pinBlock": PIN_BLOCK,
            "pvv": "4321",
            "cvv": "123",
            "cvv2": "123",
            "cvc": "1234",
            "securityCode": "123",
            "track2": TRACK2,
            "track1": "B" + PAN + "^DOE/J^3012",
            "expiry": "3012",
        }
    )
    assert out == {
        "pin": "[removed:pin]",
        "pin_block": "[removed:pin_block]",
        "pinBlock": "[removed:pin_block]",
        "pvv": "[removed:pin]",
        "cvv": "[removed:cvv]",
        "cvv2": "[removed:cvv]",
        "cvc": "[removed:cvv]",
        "securityCode": "[removed:cvv]",
        "track2": "[removed:track]",
        "track1": "[removed:track]",
        "expiry": "****",
    }


def test_an_empty_or_absent_never_store_field_stays_as_it_is():
    assert redact_payload({"pin": "", "cvv": None, "de": {"52": ""}}) == {
        "pin": "",
        "cvv": None,
        "de": {"52": ""},
    }


def test_track_data_in_free_text_keeps_the_masked_card_number_only():
    out = redact_payload({"note": f"swiped {TRACK2} at pos 4", "raw1": f"B{PAN}^DOE/J^30121010000"})
    assert out["note"] == f"swiped {PAN_MASKED}=[removed:track] at pos 4"
    assert out["raw1"] == f"B{PAN_MASKED}^[removed:track]"
    assert "DOE" not in json.dumps(out)


def test_redacting_twice_changes_nothing():
    """Stores redact again what a builder already redacted (ADR-0018)."""
    payload = {
        "de": {"2": PAN, "14": "3012", "35": TRACK2, "52": PIN_BLOCK, "55": "5A08" + PAN},
        "fields": {"2": {"value": PAN, "raw": PAN}, "52": {"value": PIN_BLOCK, "raw": "x"}},
        "card": {"number": PAN, "cvc": "123", "pin": "1234"},
        "zpk": "0123456789ABCDEF",
        "body": f"card[number]={PAN}&card[cvc]=123&amount=5",
        "text": json.dumps({"cvv": "123", "track2": TRACK2}),
        "note": f"swiped {TRACK2}",
        "frame": {"header": "H", "command": "CA", "data": "U" + PIN_BLOCK},
        "emv": {"5A": PAN, "57": TRACK2.replace("=", "D"), "9F26": "AABB"},
    }
    once = redact_payload(payload)
    assert redact_payload(once) == once
    assert redact_hsm_payload(redact_hsm_payload({"key": "0123"})) == {"key": "[removed:key]"}
    assert PAN not in json.dumps(once) and PIN_BLOCK not in json.dumps(once)


def test_is_masked_knows_stars_and_the_marker():
    assert is_masked("411111******1111") and is_masked("****")
    assert is_masked("[removed:pin_block]") and is_masked("x=[removed:track]")
    assert is_removed("[removed:cvv]") and not is_removed("x=[removed:track]")
    assert not is_masked("000000000500") and not is_masked(None) and not is_masked(5)


# -- keys, passwords, credentials -----------------------------------------------


def test_secret_named_keys_and_credential_headers_are_masked():
    out = redact_payload(
        {
            "headers": {
                "authorization": "Bearer abc.def.ghi",
                "Cookie": "sid=1",
                "x-api-key": "k",
                "content-type": "application/json",
            },
            "api_key": "sk_test_123",
            "password": "hunter2",
            "zmk": "0123456789ABCDEF",
            "mac": {"key": "0123456789ABCDEF"},
        }
    )
    assert out["headers"]["content-type"] == "application/json"
    for path in (
        ("headers", "authorization"),
        ("headers", "Cookie"),
        ("headers", "x-api-key"),
        ("api_key",),
        ("password",),
        ("mac", "key"),
    ):
        value = out
        for part in path:
            value = value[part]
        assert _stars(value), path
    # a payment key by its name is removed: its length says which key it is
    assert out["zmk"] == "[removed:key]"


# -- shape and safety ------------------------------------------------------------


def test_the_input_is_never_changed():
    live = {"de": {"2": PAN}, "body": {"card_number": PAN, "items": [{"pan": PAN}]}}
    before = json.dumps(live, sort_keys=True)
    out = redact_payload(live)
    assert json.dumps(live, sort_keys=True) == before
    assert out is not live and out["body"] is not live["body"]


def test_bytes_are_replaced_by_their_length():
    assert redact_payload({"raw": PAN.encode()}) == {"raw": "[bytes:16]"}


def test_scalars_pass_through():
    assert redact_payload("plain") == "plain"
    assert redact_payload(None) is None
    assert redact_payload(42) == 42


def test_nothing_survives_past_the_depth_limit():
    deep: dict = {"pan_here": PAN}
    for _ in range(40):
        deep = {"next": deep}
    assert PAN not in json.dumps(redact_payload(deep))


# -- a trace record --------------------------------------------------------------


def test_trace_record_redacts_request_and_calls_and_keeps_the_rest():
    rec = {
        "correlation_id": "000001",
        "mti": "0200",
        "ts": 1.5,
        "ok": True,
        "request": {"mti": "0200", "de": {"2": PAN, "11": "000001"}},
        "calls": [
            {
                "target": "issuer",
                "ok": True,
                "request": {"mti": "0200", "de": {"2": PAN, "52": PIN_BLOCK}},
                "response": {"response_code": "00", "fields": {"2": PAN}},
            }
        ],
    }
    before = json.dumps(rec, sort_keys=True)
    out = redact_trace(rec)
    assert json.dumps(rec, sort_keys=True) == before  # the live record is untouched
    text = json.dumps(out)
    assert PAN not in text and PIN_BLOCK not in text
    assert out["correlation_id"] == "000001" and out["ts"] == 1.5 and out["ok"] is True
    assert out["request"]["de"] == {"2": PAN_MASKED, "11": "000001"}
    assert out["calls"][0]["target"] == "issuer"
    assert out["calls"][0]["response"]["response_code"] == "00"


# -- gaps closed after review (2026-12-26) ----------------------------------------


def test_a_dict_named_fields_that_is_not_a_de_map_is_redacted_by_key_and_value():
    # "fields" / "values" / "de" are ordinary words in a JSON body too
    out = redact_payload({"body": {"fields": {"card_number": PAN, "cvv": "123", "note": PAN}}})
    assert out["body"]["fields"] == {
        "card_number": PAN_MASKED,
        "cvv": "[removed:cvv]",
        "note": PAN_MASKED,
    }


def test_a_de_map_with_a_stray_named_key_still_redacts_both():
    out = redact_payload({"de": {"2": PAN, "52": PIN_BLOCK, "cvv": "123", "11": "000001"}})
    assert out["de"]["2"] == PAN_MASKED
    assert _gone(out["de"]["52"], "pin_block") and _gone(out["de"]["cvv"], "cvv")
    assert out["de"]["11"] == "000001"


def test_an_hsm_command_keeps_its_header_and_command_only():
    # header-echo (payShield) frames carry PIN blocks and keys as free text:
    # nothing in `data` can be recognised, so none of it is kept
    frame = {
        "header": "HDR1",
        "command": "CA",
        "data": "U1234ABCD" + PIN_BLOCK + "0112",
        "raw": "HDR1CAU1234ABCD" + PIN_BLOCK + "0112",
    }
    out = redact_payload(frame)
    assert out["header"] == "HDR1" and out["command"] == "CA"
    assert _gone(out["data"], "hsm_data") and _gone(out["raw"], "hsm_data")
    assert PIN_BLOCK not in json.dumps(out)


def test_a_form_encoded_body_is_redacted_by_key_and_value():
    body = f"amount=1000&card[number]={PAN}&card[cvc]=123&card[exp_month]=12&description=test"
    out = redact_payload({"body": body})["body"]
    assert PAN not in out and "123" not in out.replace("1000", "")
    assert "amount=1000" in out and "description=test" in out
    assert "411111%2A%2A%2A%2A%2A%2A1111" in out or PAN_MASKED in out


def test_a_plain_sentence_with_an_equals_sign_is_left_alone():
    assert redact_payload("a = b, and c=d") == "a = b, and c=d"


def test_reference_numbers_and_timestamps_are_not_card_numbers():
    # a retrieval reference number and an epoch-millisecond time pass the Luhn
    # check about one time in ten; under these keys they are never a card
    rrn = "000000000018"
    ts = 1798300000006
    assert redact_text(rrn) != rrn  # by value alone it would be masked
    out = redact_payload(
        {"rrn": rrn, "stan": "000018", "ts": ts, "timestamp": ts, "created_at": ts, "other": rrn}
    )
    assert out["rrn"] == rrn and out["ts"] == ts and out["timestamp"] == ts
    assert out["created_at"] == ts
    assert out["other"] != rrn  # anywhere else the value rule still applies


def test_an_hsm_response_hides_the_key_it_returned():
    key = "U" + "AB" * 16
    resp = {
        "header": "0001",
        "response_code": "A1",
        "error_code": "00",
        "ok": True,
        "data": key + "123456",
        "raw": "0001A100" + key + "123456",
        "key": key,
        "kcv": "123456",
        "pin_block": PIN_BLOCK,
        "cvv": "123",
    }
    out = redact_payload(resp)
    assert key not in json.dumps(out) and PIN_BLOCK not in json.dumps(out)
    assert out["kcv"] == "123456" and out["error_code"] == "00" and out["ok"] is True
    assert _gone(out["key"], "key") and _gone(out["cvv"], "cvv")


def test_an_hsm_call_in_a_trace_is_redacted_on_both_sides():
    rec = {
        "calls": [
            {
                "kind": "hsm",
                "request": {
                    "action": "translate_pin",
                    "command": "CA",
                    "data": "U1234" + PIN_BLOCK,
                },
                "response": {
                    "header": "0001",
                    "response_code": "CB",
                    "error_code": "00",
                    "data": "04" + PIN_BLOCK,
                    "raw": "0001CB0004" + PIN_BLOCK,
                    "pin_length": "04",
                    "pin_block": PIN_BLOCK,
                },
            }
        ]
    }
    out = redact_trace(rec)
    assert PIN_BLOCK not in json.dumps(out)
    assert out["calls"][0]["request"]["command"] == "CA"
    assert PIN_BLOCK in json.dumps(rec)  # the input is not changed


def test_a_card_number_under_card_number_is_masked_even_when_it_fails_luhn():
    out = redact_payload({"card": {"number": "4000000000000001", "exp_month": 12, "cvc": "123"}})
    assert out["card"]["number"] == "400000******0001"
    assert _stars(out["card"]["exp_month"]) and _gone(out["card"]["cvc"], "cvv")


# -- second review pass (2026-12-26) -------------------------------------------------


def test_track_two_under_a_neutral_key_is_not_mistaken_for_a_form():
    # "PAN=expiry..." has the shape of name=value
    for sep in ("=", "D"):
        track = f"{PAN}{sep}30121010000012345678"
        for out in (redact_payload({"note": track})["note"], redact_payload(track)):
            assert PAN not in out and out.startswith(PAN_MASKED)
            assert "3012101" not in out, "expiry and discretionary data are masked whole"


def test_a_card_number_used_as_a_form_key_is_masked():
    out = redact_payload(f"a=1&{PAN}=x&card[{PAN2}]=y")
    assert PAN not in out and PAN2 not in out and "a=1" in out


def test_the_payload_of_a_failed_hsm_call_hides_keys_and_pin_block():
    # the HSM adapter records {"action", "payload"} when the command was never built
    key = "U" + "AB" * 16
    rec = {
        "calls": [
            {
                "kind": "hsm",
                "request": {
                    "action": "translate_pin_zpk_zpk",
                    "payload": {
                        "src_key": key,
                        "dst_zpk": key,
                        "key": key,
                        "tpk": key,
                        "pin_block": PIN_BLOCK,
                        "pan": PAN,
                        "pvv": "1234",
                        "max_pin_len": "12",
                    },
                },
                "response": {},
            }
        ]
    }
    out = redact_trace(rec)
    text = json.dumps(out)
    assert key not in text and PIN_BLOCK not in text and PAN not in text
    assert out["calls"][0]["request"]["payload"]["max_pin_len"] == "12"


def test_a_message_key_outside_an_hsm_call_is_kept():
    # Kafka and NATS records carry a message `key`; it correlates, it is no secret
    rec = {"calls": [{"kind": "kafka", "request": {"key": "order-17", "value": {"a": 1}}}]}
    assert redact_trace(rec)["calls"][0]["request"]["key"] == "order-17"


def test_the_first_query_parameter_of_a_url_is_redacted_by_name():
    out = redact_payload({"url": f"https://shop.test/pay?cvv=123&card_number={PAN2}&amount=5"})
    assert out["url"] == (
        "https://shop.test/pay?cvv=[removed:cvv]&card_number=555555******4444&amount=5"
    )
    assert redact_payload("/v1/charge?api_key=sk_test_abc") == "/v1/charge?api_key=***********"


# -- a value that sits next to the name of its field (ADR-0021 phase 1) --------


def test_a_value_is_redacted_by_the_path_it_was_read_from():
    from payprobe_common.redact import redact_at

    assert redact_at("fields.52", "F0E1D2C3B4A59687") == "[removed:pin_block]"
    assert redact_at("response.card.cvv", "987") == "[removed:cvv]"
    assert redact_at("fields.2", "4000001234567899") == "400000******7899"
    assert redact_at("response_code", "00") == "00"
    assert redact_at("", {"cvv": "987"}) == {"cvv": "[removed:cvv]"}
    assert redact_at(None, "4000001234567899") == "400000******7899"


def test_the_log_filter_masks_a_card_number_and_is_installed_once():
    import logging

    from payprobe_common.redact import CardLogFilter, mask_cards_in_logger

    logger = logging.getLogger("payprobe.test.card-filter")
    mask_cards_in_logger("payprobe.test.card-filter")
    mask_cards_in_logger("payprobe.test.card-filter")
    assert sum(isinstance(f, CardLogFilter) for f in logger.filters) == 1
    seen: list[str] = []

    class Keep(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    handler = Keep()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        logger.info("HTTP Request: %s %s", "GET", "http://host/cards/4000001234567899?x=1")
        logger.info("no card here: %d", 42)
    finally:
        logger.removeHandler(handler)
    assert seen == ["HTTP Request: GET http://host/cards/400000******7899?x=1", "no card here: 42"]


def test_the_log_filter_redacts_the_query_of_a_url_by_parameter_name():
    """An ``http`` action may send payload keys as query parameters (ADR-0022
    Decision 37). The HTTP client prints the whole URL: a value is redacted
    there by the name of its parameter, as it is in a stored payload."""
    from payprobe_common.redact import redact_log_text

    line = (
        "HTTP Request: GET http://host:8080/v1/cards/c-9?pan=4000001234567890&cvv=837"
        '&api_key=sk-canary-51f0a2&expand=limits "HTTP/1.1 200 OK"'
    )
    out = redact_log_text(line)
    for clear in ("4000001234567890", "cvv=837", "sk-canary-51f0a2"):
        assert clear not in out, out
    assert "pan=400000******7890" in out and "cvv=[removed:cvv]" in out
    assert out.startswith("HTTP Request: GET http://host:8080/v1/cards/c-9?")
    assert out.endswith('&expand=limits "HTTP/1.1 200 OK"')
    # nothing to redact: the line is not touched
    plain = 'HTTP Request: GET http://host/orders?status=open&limit=5 "HTTP/1.1 200 OK"'
    assert redact_log_text(plain) == plain
    assert redact_log_text("a = b ? c : d") == "a = b ? c : d"
    assert redact_log_text("why? because x=1") == "why? because x=1"
