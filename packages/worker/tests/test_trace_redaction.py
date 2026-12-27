"""Traces hold no clear card data (ADR-0021 phase 0 item 2).

A trace hop is recorded by one of two places: `FlowTraceMixin._record_trace`
(TCP, HTTP, NATS and Kafka flow listeners) and `TcpProxy._record_relay_trace`.
Both must redact at the moment of recording, so the buffer, the API and the
fleet bus never hold a clear value. The request that is being answered must
stay untouched.
"""

import inspect
import json
from typing import ClassVar

from worker.adapters import flow_mixin
from worker.adapters.http.flow_responder import HttpFlowResponder
from worker.adapters.tcp.flow_responder import FlowResponder
from worker.adapters.tcp.proxy import TcpProxy

PAN = "4111111111111111"
PAN_MASKED = "411111******1111"
TRACK2 = f"{PAN}=30121010000012345678"
PIN_BLOCK = "1A2B3C4D5E6F7081"

ECHO_FLOW = {
    "id": "issuer",
    "nodes": [
        {"id": "t", "kind": "trigger"},
        {"id": "r", "kind": "reply", "payload": {"echo": ["2", "11"], "set": {"39": "00"}}},
    ],
    "edges": [{"source": "t", "source_port": "out", "target": "r"}],
}

SWITCH_FLOW = {
    "id": "switch",
    "nodes": [
        {"id": "t", "kind": "trigger"},
        {
            "id": "call",
            "kind": "action",
            "target": "issuer",
            "action": "send_0200",
            "payload": {"de": {"2": "${request.de.2}", "52": "${request.de.52}"}},
        },
        {"id": "r", "kind": "reply", "payload": {"echo": ["11"], "set": {"39": "00"}}},
    ],
    "edges": [
        {"source": "t", "source_port": "out", "target": "call"},
        {"source": "call", "source_port": "out", "target": "r"},
    ],
}


def _iso_request(stan="000001"):
    return {
        "mti": "0200",
        "de": {
            "2": PAN,
            "4": "000000000500",
            "11": stan,
            "14": "3012",
            "35": TRACK2,
            "52": PIN_BLOCK,
        },
    }


async def test_tcp_flow_trace_holds_no_clear_card_data():
    r = FlowResponder({"protocol": "iso8583"}, ECHO_FLOW, run_id="issuer")
    parsed = _iso_request()
    await r._resolve_async(parsed)

    hop = r.traces("000001")[0]
    de = hop["request"]["de"]
    assert de["2"] == PAN_MASKED
    assert de["4"] == "000000000500" and de["11"] == "000001"  # the rest is kept
    assert set(de["14"]) == {"*"}
    assert de["35"] == "[removed:track]" and de["52"] == "[removed:pin_block]"
    text = json.dumps(hop)
    assert PAN not in text and PIN_BLOCK not in text

    # the request being answered is untouched: the reply echoes DE 2 from it
    assert parsed["de"]["2"] == PAN and parsed["de"]["52"] == PIN_BLOCK


async def test_downstream_calls_in_a_trace_are_redacted_and_the_call_is_not():
    sent: dict = {}

    class _SR:
        success = True
        assertions: ClassVar[list] = []
        duration_ms = 3
        error = None
        raw_log = ""
        status = "passed"

        def __init__(self, payload):
            self.request_payload = payload
            self.response_payload = {"response_code": "00", "fields": {"2": PAN}}

    switch = FlowResponder({"protocol": "iso8583"}, SWITCH_FLOW, run_id="switch")

    async def fake_exec(target, action, payload, assertions):
        sent["payload"] = payload
        return _SR(payload)

    switch._execute_step = fake_exec  # type: ignore[assignment]
    await switch._resolve_async(_iso_request("000002"))

    call = switch.traces("000002")[0]["calls"][0]
    assert call["request"]["de"]["2"] == PAN_MASKED
    assert call["request"]["de"]["52"] == "[removed:pin_block]"
    assert call["response"]["fields"]["2"] == PAN_MASKED
    assert call["response"]["response_code"] == "00"
    # what went to the downstream adapter is still the clear value
    assert sent["payload"]["de"]["2"] == PAN and sent["payload"]["de"]["52"] == PIN_BLOCK


async def test_http_flow_trace_masks_the_body():
    flow = {
        "id": "pay",
        "nodes": [
            {"id": "t", "kind": "trigger"},
            {
                "id": "r",
                "kind": "reply",
                "payload": {"status": 201, "json": {"last4": "${request.body.card.number}"}},
            },
        ],
        "edges": [{"source": "t", "source_port": "out", "target": "r"}],
    }
    r = HttpFlowResponder({"protocol": "http"}, flow, run_id="pay")
    parsed = {
        "method": "POST",
        "path": "/payments",
        "query": {},
        "headers": {"x-correlation-id": "cor-9", "authorization": "Bearer t0k3n"},
        "body": {"amount": 500, "card": {"number": PAN, "cvc": "123"}},
        "raw": "",
    }
    action = await r._resolve_async(parsed)
    assert action["json"]["last4"] == PAN  # the flow still saw the clear request

    hop = r.traces("cor-9")[0]
    body = hop["request"]["body"]
    assert body["amount"] == 500
    assert body["card"]["number"] == PAN_MASKED
    assert body["card"]["cvc"] == "[removed:cvv]"
    assert PAN not in json.dumps(hop)
    assert parsed["body"]["card"]["number"] == PAN


def test_every_flow_listener_records_through_the_one_redacting_method():
    # NATS and Kafka listeners share the mixin: no subclass may record a trace
    # another way, and the mixin's method must call the redactor
    from worker.adapters.kafka.flow_responder import KafkaFlowResponder
    from worker.adapters.nats.flow_responder import NatsFlowResponder

    base = flow_mixin.FlowTraceMixin._record_trace
    for cls in (FlowResponder, HttpFlowResponder, NatsFlowResponder, KafkaFlowResponder):
        assert cls._record_trace is base, cls.__name__
    assert "redact_trace" in inspect.getsource(base)


def test_mixin_record_trace_redacts_messaging_bodies():
    r = FlowResponder({"protocol": "iso8583"}, {})
    r._record_trace(
        {
            "correlation_id": "k1",
            "ts": 1.0,
            "request": {
                "topic": "payments.in",
                "key": "k1",
                "headers": {"authorization": "Bearer x"},
                "body": {"pan": PAN, "cvv": "123", "amount": "10.00"},
            },
            "calls": [],
        }
    )
    req = r.traces("k1")[0]["request"]
    assert req["topic"] == "payments.in"
    assert req["body"] == {"pan": PAN_MASKED, "cvv": "[removed:cvv]", "amount": "10.00"}
    assert set(req["headers"]["authorization"]) == {"*"}


def test_proxy_relay_trace_masks_card_data():
    proxy = TcpProxy(
        {
            "kind": "proxy",
            "protocol": "iso8583",
            "host": "127.0.0.1",
            "port": 0,
            "upstream": {"host": "127.0.0.1", "port": 1500},
        }
    )
    parsed = _iso_request("000003")
    proxy._record_relay_trace(parsed, "c2u")
    proxy._record_relay_trace({"mti": "0210", "de": {"2": PAN, "11": "000003", "39": "00"}}, "u2c")

    rec = proxy.traces("000003")[0]
    assert rec["request"]["de"]["2"] == PAN_MASKED
    assert rec["request"]["de"]["52"] == "[removed:pin_block]"
    assert rec["response_code"] == "00"
    assert PAN not in json.dumps(rec)
    assert parsed["de"]["2"] == PAN  # the relayed frame is untouched
