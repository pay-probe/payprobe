"""Proxy capture buffer — redaction, bounding, and scenario synthesis."""

from worker.adapters.tcp.capture import (
    CaptureBuffer,
    build_scenario_draft,
    mask_pan,
    match_log_rules,
    redact_values,
)


def test_mask_pan_keeps_bin_and_last4():
    assert mask_pan("4111111111111111") == "411111******1111"
    assert mask_pan("123456") == "******"  # too short to reveal anything


def test_redact_masks_sensitive_des_only():
    out = redact_values(
        {
            "2": "4111111111111111",
            "4": "000000010000",
            "35": "4111=2512",
            "52": "ABCDEF",
            "39": "00",
        }
    )
    assert out["2"] == "411111******1111"
    assert out["4"] == "000000010000"  # amount untouched
    assert out["35"] == "[removed:track]"  # track 2 is never kept
    assert out["52"] == "[removed:pin_block]"  # nor the PIN block
    assert out["39"] == "00"


def test_capture_redacts_by_default():
    buf = CaptureBuffer()
    buf.add("c2u", {"mti": "0200", "de": {"2": "4111111111111111", "39": ""}})
    row = buf.rows()[0]
    assert row["values"]["2"] == "411111******1111"
    assert row["direction"] == "c2u" and row["seq"] == 1


def test_capture_can_keep_raw_when_opted_in():
    buf = CaptureBuffer(store_raw=True)
    buf.add("u2c", {"mti": "0210", "de": {"39": "00"}}, raw=b"\x01\x02")
    assert buf.rows()[0]["raw"] == "0102"
    # default: no raw
    buf2 = CaptureBuffer()
    buf2.add("u2c", {"mti": "0210", "de": {}}, raw=b"\x01\x02")
    assert "raw" not in buf2.rows()[0]


def test_capture_is_bounded_and_counts_drops():
    buf = CaptureBuffer(max_frames=3)
    for i in range(5):
        buf.add("c2u", {"mti": "0200", "de": {"11": str(i)}})
    rows = buf.rows()
    assert len(rows) == 3
    assert [r["values"]["11"] for r in rows] == ["2", "3", "4"]  # oldest evicted
    assert buf.dropped == 2


def test_capture_disabled_records_nothing():
    buf = CaptureBuffer(enabled=False)
    buf.add("c2u", {"mti": "0200", "de": {}})
    assert len(buf) == 0


def test_build_scenario_pairs_request_with_response():
    rows = [
        {
            "seq": 1,
            "direction": "c2u",
            "mti": "0200",
            "values": {"2": "411111******1111", "4": "1000"},
        },
        {"seq": 2, "direction": "u2c", "mti": "0210", "values": {"39": "00"}},
        {"seq": 3, "direction": "c2u", "mti": "0200", "values": {"4": "999999"}},
        {"seq": 4, "direction": "u2c", "mti": "0210", "values": {"39": "61"}},
    ]
    draft = build_scenario_draft(rows, "captured-run", baseline=False)
    assert draft["name"] == "captured-run"
    assert len(draft["steps"]) == 2
    s1 = draft["steps"][0]
    assert s1["action"] == "send_message"
    assert s1["target"] == "tcp_iso8583"
    assert s1["payload"]["mti"] == "0200"
    assert s1["payload"]["values"]["4"] == "1000"
    # baseline off (ADR-0018): only the response code, as before
    assert s1["assertions"] == [{"field": "response_code", "operator": "eq", "expected": "00"}]
    assert draft["steps"][1]["assertions"][0]["expected"] == "61"


RULES = [
    {"when": {"de": {"39": {"ne": "00"}}}, "log": {"tag": "declined", "level": "warn"}},
    {"when": {"mti": "0200", "de": {"4": {"gte": "000000100000"}}}, "log": {"tag": "high-value"}},
]


def test_match_log_rules_first_match_wins_and_ne_operator():
    decline = match_log_rules({"mti": "0210", "de": {"39": "05"}}, RULES)
    assert decline == {"tag": "declined", "level": "warn"}
    big = match_log_rules({"mti": "0200", "de": {"39": "00", "4": "000000200000"}}, RULES)
    assert big == {"tag": "high-value"}
    # DE values compare as strings, so amounts are the zero-padded wire form.
    small = {"mti": "0200", "de": {"39": "00", "4": "000000001000"}}
    assert match_log_rules(small, RULES) is None


def test_match_log_rules_direction_scope():
    rules = [{"when": {"direction": "u2c", "de": {"39": {"ne": "00"}}}, "log": {"tag": "decline"}}]
    assert match_log_rules({"direction": "u2c", "de": {"39": "05"}}, rules)
    assert match_log_rules({"direction": "c2u", "de": {"39": "05"}}, rules) is None


def test_capture_tags_matched_frames_in_all_mode():
    buf = CaptureBuffer(rules=RULES, mode="all")
    buf.add("u2c", {"mti": "0210", "de": {"39": "05"}})  # declined → tagged
    buf.add("u2c", {"mti": "0210", "de": {"39": "00"}})  # approved → kept, untagged
    rows = buf.rows()
    assert len(rows) == 2
    assert rows[0]["tag"] == "declined" and rows[0]["level"] == "warn"
    assert "tag" not in rows[1]


def test_capture_matched_mode_logs_only_matches():
    buf = CaptureBuffer(rules=RULES, mode="matched")
    buf.add("u2c", {"mti": "0210", "de": {"39": "05"}})  # matches → logged
    buf.add("u2c", {"mti": "0210", "de": {"39": "00"}})  # no match → skipped
    buf.add("c2u", {"undecoded": True})  # can't match → skipped
    rows = buf.rows()
    assert len(rows) == 1
    assert rows[0]["tag"] == "declined"
    assert buf.skipped == 2


def test_capture_note_is_stamped():
    buf = CaptureBuffer(
        rules=[
            {
                "when": {"de": {"2": {"prefix": "400000"}}},
                "log": {"tag": "watchlist", "note": "blocked BIN"},
            }
        ]
    )
    buf.add("c2u", {"mti": "0200", "de": {"2": "4000001234567890"}})
    assert buf.rows()[0]["note"] == "blocked BIN"
    assert buf.rows()[0]["tag"] == "watchlist"


def test_build_scenario_skips_undecoded_and_unpaired():
    rows = [
        {"seq": 1, "direction": "u2c", "undecoded": True},  # ignored
        {"seq": 2, "direction": "c2u", "mti": "0200", "values": {}},  # no response yet
    ]
    assert build_scenario_draft(rows, "x")["steps"] == []


# -- ADR-0018: captured traffic as a runnable baseline -------------------------

PAN = "5111111111111118"


def _emv(*tlvs: tuple[str, str]) -> str:
    from payprobe_common.iso8583.tlv import build_tlv

    return build_tlv([{"tag": t, "value": v} for t, v in tlvs])


def test_redact_masks_extended_pan_track3_and_emv_card_tags():
    de55 = _emv(
        ("5A", PAN),
        ("57", PAN + "D2812F"),
        ("5F24", "281231"),
        ("9F26", "1122334455667788"),
        ("9F36", "0001"),
    )
    out = redact_values({"34": "X" * 20, "36": "9" * 30, "55": de55})
    assert out["34"] == "*" * 20 and out["36"] == "[removed:track]"
    from payprobe_common.iso8583.tlv import tag_map

    tags = tag_map(out["55"])
    # the cardholder tags are gone, the terminal / cryptogram tags stay
    assert set(tags) == {"9F26", "9F36"}
    assert PAN not in out["55"]


def test_redact_masks_an_unparseable_de55_whole():
    # a length byte that claims more than is there: a partial parse must not leak
    out = redact_values({"55": "5A10" + PAN})
    assert out["55"] == "*" * len("5A10" + PAN)
    assert redact_values({"55": "not hex"})["55"] == "*" * 7


def test_redaction_is_idempotent():
    once = redact_values({"2": PAN, "35": PAN + "=2812", "55": _emv(("5A", PAN), ("9F36", "0001"))})
    assert redact_values(once) == once


def test_draft_from_an_unredacted_capture_holds_no_card_data():
    """``capture.redact: false`` is a proxy setting; no builder may copy its
    clear values into a stored scenario (ADR-0018 #2)."""
    import json

    buf = CaptureBuffer(redact=False)
    buf.add("c2u", {"mti": "0200", "de": {"2": PAN, "11": "000001", "35": PAN + "=2812"}}, conn=1)
    buf.add("u2c", {"mti": "0210", "de": {"2": PAN, "11": "000001", "39": "00"}}, conn=1)
    assert buf.rows()[0]["values"]["2"] == PAN  # the buffer itself was told not to mask
    for tokenize in (True, False):
        draft = build_scenario_draft(buf.rows(), "x", tokenize=tokenize)
        assert PAN not in json.dumps(draft), tokenize


def test_pairing_keeps_interleaved_connections_apart():
    from worker.adapters.tcp.replay import pair_exchanges

    rows = [
        {
            "seq": 1,
            "conn": 1,
            "direction": "c2u",
            "mti": "0200",
            "values": {"11": "000001", "4": "100"},
        },
        {
            "seq": 2,
            "conn": 2,
            "direction": "c2u",
            "mti": "0200",
            "values": {"11": "000001", "4": "200"},
        },
        {
            "seq": 3,
            "conn": 2,
            "direction": "u2c",
            "mti": "0210",
            "values": {"11": "000001", "39": "05"},
        },
        {
            "seq": 4,
            "conn": 1,
            "direction": "u2c",
            "mti": "0210",
            "values": {"11": "000001", "39": "00"},
        },
    ]
    pairs, stats = pair_exchanges(rows)
    got = {(req["values"]["4"], resp["values"]["39"]) for req, resp in pairs}
    assert got == {("100", "00"), ("200", "05")}
    assert stats["unanswered"] == 0


def test_pairing_matches_out_of_order_answers_by_stan_and_terminal():
    from worker.adapters.tcp.replay import pair_exchanges

    rows = [
        {
            "seq": 1,
            "conn": 1,
            "direction": "c2u",
            "mti": "0100",
            "values": {"11": "000001", "41": "T1"},
        },
        {
            "seq": 2,
            "conn": 1,
            "direction": "c2u",
            "mti": "0100",
            "values": {"11": "000002", "41": "T1"},
        },
        {"seq": 3, "conn": 1, "direction": "c2u", "mti": "0800", "values": {"70": "301"}},
        {
            "seq": 4,
            "conn": 1,
            "direction": "u2c",
            "mti": "0110",
            "values": {"11": "000002", "41": "T1", "39": "51"},
        },
        {"seq": 5, "conn": 1, "direction": "u2c", "mti": "0810", "values": {"39": "00"}},
        {
            "seq": 6,
            "conn": 1,
            "direction": "u2c",
            "mti": "0110",
            "values": {"11": "000001", "41": "T1", "39": "00"},
        },
    ]
    pairs, _ = pair_exchanges(rows)
    by_req = {req["seq"]: resp["seq"] for req, resp in pairs}
    # STAN pairs the 0110s, the response class pairs the 0810 without a STAN
    assert by_req == {1: 6, 2: 4, 3: 5}
    assert [req["seq"] for req, _ in pairs] == [1, 2, 3]  # request order


def test_host_initiated_requests_are_not_replayed_and_steal_no_pairing():
    """A host may send its own 0800 and the terminal answers 0810 on the same
    link. Neither is a client request, so neither may queue or pair."""
    from worker.adapters.tcp.replay import pair_exchanges

    rows = [
        {"seq": 1, "conn": 1, "direction": "c2u", "mti": "0200", "values": {"4": "100"}},
        {"seq": 2, "conn": 1, "direction": "u2c", "mti": "0800", "values": {"70": "301"}},
        {"seq": 3, "conn": 1, "direction": "c2u", "mti": "0810", "values": {"39": "00"}},
        {"seq": 4, "conn": 1, "direction": "u2c", "mti": "0210", "values": {"39": "00"}},
    ]
    pairs, stats = pair_exchanges(rows)
    assert [(q["seq"], r["seq"]) for q, r in pairs] == [(1, 4)]
    assert stats["host_initiated"] == 1 and stats["unanswered"] == 0


def test_no_echo_check_on_a_field_the_replay_drops():
    """A host that echoes DE 45 (track 1) would otherwise get an echo check
    against a request that no longer carries it: an unresolved reference."""
    rows = [
        {
            "seq": 1,
            "conn": 1,
            "direction": "c2u",
            "mti": "0200",
            "values": {"11": "000001", "45": "B" + PAN + "^X^2812"},
        },
        {
            "seq": 2,
            "conn": 1,
            "direction": "u2c",
            "mti": "0210",
            "values": {"11": "000001", "39": "00", "45": "B" + PAN + "^X^2812"},
        },
    ]
    step = build_scenario_draft(rows, "x")["steps"][0]
    assert "45" not in step["payload"]["values"]
    exp = [a["expected"] for a in step["assertions"]]
    assert "${request.values.45}" not in exp
    assert not any(a["field"] == "fields.45" for a in step["assertions"])  # masked


def test_unanswered_request_is_counted_not_replayed():
    rows = [
        {"seq": 1, "conn": 1, "direction": "c2u", "mti": "0200", "values": {"11": "000001"}},
        {"seq": 2, "conn": 1, "direction": "c2u", "mti": "0200", "values": {"11": "000002"}},
        {
            "seq": 3,
            "conn": 1,
            "direction": "u2c",
            "mti": "0210",
            "values": {"11": "000002", "39": "00"},
        },
        {
            "seq": 4,
            "conn": 1,
            "direction": "u2c",
            "mti": "0210",
            "values": {"11": "000099", "39": "00"},
        },
        {"seq": 5, "undecoded": True, "direction": "c2u"},
    ]
    draft = build_scenario_draft(rows, "x")
    assert len(draft["steps"]) == 1
    r = draft["_report"]
    assert (r["unanswered"], r["unmatched_responses"], r["undecoded"]) == (1, 1, 1)
    assert "1 captured request(s) had no response" in draft["description"]


def test_tokenize_makes_the_request_runnable():
    from worker.adapters.tcp.replay import tokenize_request

    values = redact_values(
        {
            "2": PAN,
            "3": "000000",
            "4": "000000001000",
            "7": "1212101010",
            "11": "000123",
            "12": "101010",
            "13": "1212",
            "14": "2812",
            "35": PAN + "=2812",
            "37": "123456789012",
            "41": "TERM0001",
            "52": "A1B2C3D4E5F60718",
            "64": "0011223344556677",
        }
    )
    out, tokenized, dropped = tokenize_request(values)
    assert out["2"] == "${card.pan}" and out["14"] == "${card.expiry}"
    assert out["35"] == "${card.track2}"
    assert out["11"] == "${seq.stan(6)}" and out["37"] == "${now.rrn}"
    assert out["7"] == "${now.fmt(%m%d%H%M%S)}" and out["12"] == "${now.fmt(%H%M%S)}"
    assert out["13"] == "${now.fmt(%m%d)}"
    # what the host decides on stays as captured
    assert out["3"] == "000000" and out["4"] == "000000001000" and out["41"] == "TERM0001"
    assert "52" not in out and "64" not in out
    assert sorted(dropped, key=int) == ["52", "64"]
    assert set(tokenized) == {"2", "7", "11", "12", "13", "14", "35", "37"}
    # a 1993-style DE 12 (YYMMDDhhmmss) keeps its length
    assert tokenize_request({"12": "261212101010"})[0]["12"] == "${now.fmt(%y%m%d%H%M%S)}"


def test_baseline_echoes_ignores_and_pins_recorded_values():
    from worker.adapters.tcp.replay import baseline_assertions

    req = redact_values({"2": PAN, "4": "000000001000", "11": "000123", "41": "TERM0001"})
    resp = {
        "mti": "0210",
        "values": redact_values(
            {
                "2": PAN,
                "4": "000000001000",
                "11": "000123",
                "37": "999999999999",
                "38": "AUTH99",
                "39": "00",
                "41": "TERM0001",
                "44": "R",
                "54": "1001840C000000010000",
            }
        ),
    }
    got = {a["field"]: a["expected"] for a in baseline_assertions(req, resp)}
    assert got["mti"] == "0210"
    assert got["de_list"] == [2, 4, 11, 37, 38, 39, 41, 44, 54]
    # echoes are checked against what this run sent
    assert got["fields.2"] == "${request.values.2}"
    assert got["fields.11"] == "${request.values.11}"
    assert got["fields.41"] == "${request.values.41}"
    # the host's own values are pinned, volatile ones are not compared
    assert got["fields.39"] == "00" and got["fields.44"] == "R"
    assert "fields.37" not in got and "fields.38" not in got and "fields.54" not in got


def test_a_removed_field_never_becomes_a_baseline_assertion():
    """ADR-0021: track data and the PIN block are stored as a marker. Like a
    starred value, the marker is not the recorded value: no ``eq`` on it."""
    from worker.adapters.tcp.replay import baseline_assertions

    req = redact_values({"2": PAN, "11": "000123"})
    resp = {
        "mti": "0210",
        "values": redact_values(
            {"11": "000123", "14": "3012", "35": PAN + "=30121010000", "39": "00", "52": "ABCDEF"}
        ),
    }
    assert resp["values"]["35"] == "[removed:track]"
    got = {a["field"]: a["expected"] for a in baseline_assertions(req, resp)}
    assert got["de_list"] == [11, 14, 35, 39, 52]  # their presence is still checked
    assert got["fields.39"] == "00"
    assert not {"fields.14", "fields.35", "fields.52"} & set(got)


def test_ignore_fields_replace_the_default_set():
    rows = [
        {"seq": 1, "conn": 1, "direction": "c2u", "mti": "0200", "values": {"11": "000001"}},
        {
            "seq": 2,
            "conn": 1,
            "direction": "u2c",
            "mti": "0210",
            "values": {"11": "000001", "38": "AUTH99", "39": "00"},
        },
    ]

    def fields(d):
        return {a["field"] for a in d["steps"][0]["assertions"]}

    assert "fields.38" not in fields(build_scenario_draft(rows, "x"))
    pinned = build_scenario_draft(rows, "x", ignore_fields=["DE 39"])
    assert "fields.38" in fields(pinned) and "fields.39" not in fields(pinned)


def test_keep_captured_values_and_the_card_pool_warning():
    rows = [
        {
            "seq": 1,
            "conn": 1,
            "direction": "c2u",
            "mti": "0200",
            "values": {"2": PAN, "11": "000001"},
        },
        {
            "seq": 2,
            "conn": 1,
            "direction": "u2c",
            "mti": "0210",
            "values": {"11": "000001", "39": "00"},
        },
    ]
    kept = build_scenario_draft(rows, "x", tokenize=False)
    assert kept["steps"][0]["payload"]["values"] == {"2": "511111******1118", "11": "000001"}
    no_pool = build_scenario_draft(rows, "x")
    assert any("card pool is empty" in w for w in no_pool["_report"]["warnings"])
    with_pool = build_scenario_draft(rows, "x", card_pool="test-cards")
    assert with_pool["card_pool"] == "test-cards"
    assert not any("card pool" in w for w in with_pool["_report"]["warnings"])


def test_a_capture_with_several_cards_warns_that_a_run_binds_one():
    rows = []
    for i, pan in enumerate((PAN, "4000000000000002"), start=1):
        rows.append(
            {
                "seq": 2 * i - 1,
                "conn": 1,
                "direction": "c2u",
                "mti": "0200",
                "values": {"2": pan, "11": f"00000{i}"},
            }
        )
        rows.append(
            {
                "seq": 2 * i,
                "conn": 1,
                "direction": "u2c",
                "mti": "0210",
                "values": {"11": f"00000{i}", "39": "00"},
            }
        )
    warnings = build_scenario_draft(rows, "x", card_pool="p")["_report"]["warnings"]
    assert any("2 different cards" in w for w in warnings)
    one = build_scenario_draft(rows[:2], "x", card_pool="p")["_report"]["warnings"]
    assert not any("different cards" in w for w in one)
