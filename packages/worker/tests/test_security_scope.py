"""The scope of a security run and the guard that checks it where a socket
opens (ADR-0021 phase 1 item 2).

A scope names the endpoints one approved authorisation record allows, with
the addresses each host name resolved to when the record was approved. The
orchestrator signs it. The process that opens the socket verifies it and
connects to an approved address, never to whatever the name resolves to now.
"""

import asyncio
import threading
import time

import pytest

from payprobe_common import security_scope as ss
from payprobe_common.security_scope import ScopeError

KEY = b"k" * 32


def scope_doc(**over):
    doc = {
        "v": 1,
        "run_id": "run-1",
        "record_id": "rec-1",
        "record_hash": "h" * 64,
        "targets": [
            {"scheme": "tcp", "host": "switch.test", "port": 8583, "addresses": ["10.0.0.5"]},
            {"scheme": "https", "host": "api.test", "port": 443, "addresses": ["10.0.0.6"]},
            {"scheme": "tcp", "host": "127.0.0.1", "port": 9000, "addresses": ["127.0.0.1"]},
        ],
        "techniques": ["mac_tamper"],
        "test_card_ranges": [{"name": "test-visa", "bin": "400000", "length": 16}],
        "limits": {"max_rps": 50, "max_requests": 5, "max_duration_s": 60},
        "not_after": time.time() + 3600,
        "starter": "alice",
        "approver": "bob",
        "loopback_only": False,
    }
    doc.update(over)
    return doc


def verified(**over):
    return ss.verify_scope(ss.sign_scope(scope_doc(**over), KEY), KEY)


@pytest.fixture
def dns(monkeypatch):
    """A resolver the test controls: {host: [addresses]}."""
    table: dict[str, list[str]] = {
        "switch.test": ["10.0.0.5"],
        "api.test": ["10.0.0.6"],
    }

    async def resolve(host: str, port: int) -> list[str]:
        if host not in table:
            raise OSError(f"no such host {host}")
        return list(table[host])

    monkeypatch.setattr(ss, "RESOLVER", resolve)
    return table


# -- signature ----------------------------------------------------------------


def test_a_signed_scope_verifies_and_keeps_its_content():
    scope = verified()
    assert scope.run_id == "run-1" and scope.record_id == "rec-1"
    assert scope.starter == "alice" and scope.approver == "bob"
    assert "mac_tamper" in scope.techniques
    assert scope.max_requests == 5


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["targets"].append(
            {"scheme": "tcp", "host": "prod.bank", "port": 8583, "addresses": ["10.9.9.9"]}
        ),
        lambda d: d["targets"][0].update(port=1),
        lambda d: d["targets"][0]["addresses"].append("10.9.9.9"),
        lambda d: d.update(not_after=d["not_after"] + 10_000),
        lambda d: d["limits"].update(max_requests=20_000),
        lambda d: d["techniques"].append("frame_fuzz"),
        lambda d: d["test_card_ranges"].append({"name": "x", "bin": "5", "length": 16}),
        lambda d: d.update(loopback_only=True),
        lambda d: d.update(run_id="run-2"),
    ],
)
def test_any_change_after_signing_is_refused(change):
    signed = ss.sign_scope(scope_doc(), KEY)
    change(signed)
    with pytest.raises(ScopeError) as exc:
        ss.verify_scope(signed, KEY)
    assert exc.value.reason == "bad_signature"


def test_a_scope_signed_with_another_key_is_refused():
    signed = ss.sign_scope(scope_doc(), b"another key" * 4)
    with pytest.raises(ScopeError) as exc:
        ss.verify_scope(signed, KEY)
    assert exc.value.reason == "bad_signature"
    assert "PAYPROBE_SCOPE_KEY" in str(exc.value)


def test_a_scope_without_a_signature_is_refused():
    with pytest.raises(ScopeError) as exc:
        ss.verify_scope(scope_doc(), KEY)
    assert exc.value.reason == "bad_signature"


@pytest.mark.parametrize("junk", [None, "scope", 7, [], {"sig": "00"}])
def test_a_scope_that_is_not_a_scope_document_is_refused(junk):
    with pytest.raises(ScopeError):
        ss.verify_scope(junk, KEY)


def test_an_expired_scope_is_refused_at_verification():
    with pytest.raises(ScopeError) as exc:
        verified(not_after=time.time() - 1)
    assert exc.value.reason == "expired"


@pytest.mark.parametrize(
    "limits",
    [
        {"max_rps": 51, "max_requests": 5, "max_duration_s": 60},
        {"max_rps": 50, "max_requests": 20_001, "max_duration_s": 60},
        {"max_rps": 50, "max_requests": 5, "max_duration_s": 1_801},
        {"max_rps": 0, "max_requests": 5, "max_duration_s": 60},
        {"max_rps": 50, "max_requests": 5},
    ],
)
def test_a_scope_above_the_ceilings_in_code_is_refused_even_when_signed(limits):
    with pytest.raises(ScopeError) as exc:
        verified(limits=limits)
    assert exc.value.reason == "limit"


def test_the_key_comes_from_the_setting(monkeypatch):
    monkeypatch.setenv("PAYPROBE_SCOPE_KEY", "one shared key")
    signed = ss.sign_scope(scope_doc())
    assert ss.verify_scope(signed).run_id == "run-1"
    monkeypatch.setenv("PAYPROBE_SCOPE_KEY", "a different key")
    with pytest.raises(ScopeError):
        ss.verify_scope(signed)


def test_without_the_setting_a_scope_verifies_only_in_the_process_that_signed_it(monkeypatch):
    monkeypatch.delenv("PAYPROBE_SCOPE_KEY", raising=False)
    assert ss.key_is_shared() is False
    signed = ss.sign_scope(scope_doc())
    assert ss.verify_scope(signed).run_id == "run-1"
    # another process has another key made at its own start
    monkeypatch.setattr(ss, "_PROCESS_KEY", b"x" * 32)
    with pytest.raises(ScopeError) as exc:
        ss.verify_scope(signed)
    assert exc.value.reason == "bad_signature"


# -- scope_from_env -----------------------------------------------------------


def test_an_environment_without_a_scope_gives_none():
    assert ss.scope_from_env({"adapters": {}}) is None
    assert ss.scope_from_env({}) is None


def test_an_environment_with_a_bad_scope_gives_a_scope_that_refuses_everything(dns):
    forged = scope_doc()
    forged["sig"] = "00" * 32
    scope = ss.scope_from_env({ss.ENV_KEY: forged})
    assert scope is not None and scope.tripped
    with pytest.raises(ScopeError) as exc:
        asyncio.run(ss.guard_connect("switch.test", 8583, scope))
    assert exc.value.reason == "bad_signature"


# -- guard_connect ------------------------------------------------------------


async def test_no_scope_and_no_security_run_is_a_pass_through(monkeypatch):
    async def boom(host, port):
        raise AssertionError("an ordinary connect must not resolve anything")

    monkeypatch.setattr(ss, "RESOLVER", boom)
    assert await ss.guard_connect("anything.example", 1234) == ("anything.example", 1234)


async def test_an_endpoint_on_the_record_connects_to_the_approved_address(dns):
    scope = verified()
    assert await ss.guard_connect("switch.test", 8583, scope) == ("10.0.0.5", 8583)
    assert await ss.guard_connect("SWITCH.test", 8583, scope) == ("10.0.0.5", 8583)
    assert await ss.guard_connect("127.0.0.1", 9000, scope) == ("127.0.0.1", 9000)


async def test_a_host_that_is_not_on_the_record_is_refused(dns):
    dns["prod.bank"] = ["10.0.0.5"]  # even when it resolves to an approved address
    with pytest.raises(ScopeError) as exc:
        await ss.guard_connect("prod.bank", 8583, verified())
    assert exc.value.reason == "out_of_scope"
    assert "prod.bank:8583" in str(exc.value)


async def test_a_port_that_is_not_on_the_record_is_refused(dns):
    with pytest.raises(ScopeError) as exc:
        await ss.guard_connect("switch.test", 8584, verified())
    assert exc.value.reason == "out_of_scope"


async def test_a_scheme_that_is_not_the_approved_one_is_refused(dns):
    scope = verified()
    assert await ss.guard_connect("api.test", 443, scope, scheme="https") == ("10.0.0.6", 443)
    with pytest.raises(ScopeError) as exc:
        await ss.guard_connect("api.test", 443, scope, scheme="http")
    assert exc.value.reason == "out_of_scope"


async def test_a_name_that_now_resolves_elsewhere_is_refused(dns):
    scope = verified()
    dns["switch.test"] = ["10.9.9.9"]
    with pytest.raises(ScopeError) as exc:
        await ss.guard_connect("switch.test", 8583, scope)
    assert exc.value.reason == "dns_changed"
    assert "10.9.9.9" not in await _safe_addresses(scope)


async def _safe_addresses(scope):
    return [a for t in scope.targets for a in t.addresses]


async def test_when_a_name_resolves_to_several_addresses_only_an_approved_one_is_used(dns):
    scope = verified()
    dns["switch.test"] = ["10.9.9.9", "10.0.0.5"]
    assert await ss.guard_connect("switch.test", 8583, scope) == ("10.0.0.5", 8583)


async def test_a_name_that_does_not_resolve_is_refused(dns):
    scope = verified()
    del dns["switch.test"]
    with pytest.raises(ScopeError) as exc:
        await ss.guard_connect("switch.test", 8583, scope)
    assert exc.value.reason == "dns_changed"


async def test_a_scope_that_runs_out_of_time_refuses_the_next_connect(dns):
    scope = verified()
    scope.not_after = time.time() - 1
    with pytest.raises(ScopeError) as exc:
        await ss.guard_connect("switch.test", 8583, scope)
    assert exc.value.reason == "expired"


async def test_the_duration_limit_refuses_the_next_connect(dns):
    scope = verified()
    scope.started_at = time.monotonic() - 61
    with pytest.raises(ScopeError) as exc:
        await ss.guard_connect("switch.test", 8583, scope)
    assert exc.value.reason == "limit"


async def test_a_loopback_only_scope_refuses_any_other_address(dns):
    scope = verified(loopback_only=True)
    assert await ss.guard_connect("127.0.0.1", 9000, scope) == ("127.0.0.1", 9000)
    with pytest.raises(ScopeError) as exc:
        await ss.guard_connect("switch.test", 8583, scope)
    assert exc.value.reason == "out_of_scope"


# -- fail closed: a security run is active and the connect carries no scope -----


async def test_inside_a_security_run_a_connect_without_a_scope_is_refused(dns):
    scope = verified()
    with ss.active(scope):
        with pytest.raises(ScopeError) as exc:
            await ss.guard_connect("switch.test", 8583)
        assert exc.value.reason == "scope_required"
    # and the marker is gone afterwards
    assert await ss.guard_connect("switch.test", 8583) == ("switch.test", 8583)


async def test_a_task_started_inside_a_security_run_is_refused_without_a_scope(dns):
    scope = verified()
    with ss.active(scope):
        task = asyncio.create_task(ss.guard_connect("switch.test", 8583))
    with pytest.raises(ScopeError) as exc:
        await task
    assert exc.value.reason == "scope_required"


async def test_a_scope_on_the_instance_is_checked_from_a_task_with_no_marker(dns):
    """A reconnect loop started long ago, or by another task, holds no
    marker. The scope it carries still applies."""
    scope = verified()

    async def reconnect():
        return await ss.guard_connect("prod.bank", 8583, scope)

    task = asyncio.get_running_loop().create_task(reconnect())
    with pytest.raises(ScopeError) as exc:
        await task
    assert exc.value.reason == "out_of_scope"


def test_a_scope_on_the_instance_is_checked_from_another_thread(dns):
    scope = verified()
    seen: list = []

    def work():
        try:
            asyncio.run(ss.guard_connect("prod.bank", 8583, scope))
        except ScopeError as exc:
            seen.append(exc.reason)

    t = threading.Thread(target=work)
    t.start()
    t.join()
    assert seen == ["out_of_scope"]


def test_the_synchronous_guard_refuses_inside_a_security_run_and_passes_outside():
    ss.guard_unscoped("anything.example", 80)  # nothing active: no error
    with ss.active(verified()):
        with pytest.raises(ScopeError) as exc:
            ss.guard_unscoped("anything.example", 80, what="a Kafka client")
        assert exc.value.reason == "scope_required"
        assert "Kafka" in str(exc.value)


# -- guard_send: limits and test cards --------------------------------------------


async def test_the_request_limit_stops_the_run(dns):
    scope = verified()
    for _ in range(5):
        await ss.guard_send(scope, {"values": {"3": "000000"}})
    with pytest.raises(ScopeError) as exc:
        await ss.guard_send(scope, {"values": {"3": "000000"}})
    assert exc.value.reason == "limit"
    # the scope is stopped: nothing connects afterwards
    with pytest.raises(ScopeError) as exc:
        await ss.guard_connect("switch.test", 8583, scope)
    assert exc.value.reason == "limit"


async def test_sends_are_paced_to_the_rate_limit(dns):
    scope = verified(limits={"max_rps": 20, "max_requests": 5, "max_duration_s": 60})
    start = time.monotonic()
    for _ in range(4):
        await ss.guard_send(scope, {})
    # 4 sends at 20 per second: the last one leaves no earlier than 150 ms in
    assert time.monotonic() - start >= 0.14


async def test_a_card_inside_the_test_ranges_is_sent(dns):
    scope = verified()
    await ss.guard_send(scope, {"values": {"2": "4000001234567899", "4": "000000001000"}})
    await ss.guard_send(scope, {"card": {"number": "4000001234567899"}})


@pytest.mark.parametrize(
    "payload, where",
    [
        ({"values": {"2": "5555555555554444"}}, "DE 2"),
        ({"values": {"35": "5555555555554444=29122010000000000"}}, "DE 35"),
        ({"values": {"45": "B5555555555554444^DOE/J^29122010000000000"}}, "DE 45"),
        ({"values": {"55": "5A085555555555554444"}}, "DE 55 tag 5A"),
        ({"values": {"55": "57115555555555554444D29122010000000000"}}, "DE 55 tag 57"),
        ({"emv": {"5A": "5555555555554444"}}, "tag 5A"),
        ({"card": {"number": "5555555555554444"}}, "card.number"),
        ({"note": "charge card 5555555555554444 now"}, "note"),
        ("pan=5555555555554444&amount=10", ""),
        ({"body": '{"pan": "5555555555554444"}'}, "body"),
        ({"values": {"2": "4000001234567899012"}}, "DE 2"),  # right BIN, wrong length
    ],
)
async def test_a_card_outside_the_test_ranges_stops_the_run_and_is_never_quoted(
    dns, payload, where
):
    scope = verified()
    with pytest.raises(ScopeError) as exc:
        await ss.guard_send(scope, payload)
    assert exc.value.reason == "card_out_of_range"
    text = str(exc.value)
    assert "5555555555554444" not in text and "4444" not in text and "555555" not in text
    assert where in text
    # the run is stopped, with the same reason
    with pytest.raises(ScopeError) as again:
        await ss.guard_connect("switch.test", 8583, scope)
    assert again.value.reason == "card_out_of_range"
    assert "5555" not in str(again.value)


async def test_a_record_with_no_test_ranges_sends_no_card_at_all(dns):
    scope = verified(test_card_ranges=[])
    with pytest.raises(ScopeError) as exc:
        await ss.guard_send(scope, {"values": {"2": "4000001234567899"}})
    assert exc.value.reason == "card_out_of_range"


async def test_a_send_without_a_scope_inside_a_security_run_is_refused(dns):
    await ss.guard_send(None, {"values": {"2": "5555555555554444"}})  # ordinary run
    with ss.active(verified()):
        with pytest.raises(ScopeError) as exc:
            await ss.guard_send(None, {})
        assert exc.value.reason == "scope_required"


# -- techniques ---------------------------------------------------------------


def test_attack_options_are_found_on_a_step_and_in_its_config():
    assert ss.attack_options({"id": "s1", "target": "switch"}) == []
    assert ss.attack_options({"id": "s1", "tamper_after_mac": True}) == [
        ("tamper_after_mac", "mac_tamper")
    ]
    assert ss.attack_options({"id": "s1", "config": {"tamper_after_mac": {"field": "4"}}}) == [
        ("tamper_after_mac", "mac_tamper")
    ]
    # an option that is switched off is not an attack
    assert ss.attack_options({"id": "s1", "tamper_after_mac": False}) == []


def test_every_registered_attack_option_names_a_known_technique():
    assert set(ss.ATTACK_OPTIONS.values()) <= set(ss.TECHNIQUES)
    assert len(ss.TECHNIQUES) == 10


def test_an_attack_option_needs_a_scope_that_lists_its_technique():
    step = {"id": "s1", "tamper_after_mac": True}
    with pytest.raises(ScopeError) as exc:
        ss.require_technique(step, None)
    assert exc.value.reason == "scope_required"
    with pytest.raises(ScopeError) as exc:
        ss.require_technique(step, verified(techniques=["frame_fuzz"]))
    assert exc.value.reason == "scope_required"
    # listed and built (ADR-0021 phase 2): the check passes and the worker
    # applies the attack. active_attacks then reports the technique.
    ss.require_technique(step, verified())
    assert ss.active_attacks(step, verified()) == {"mac_tamper"}
    ss.require_technique({"id": "s2"}, None)  # no attack option: nothing to check


def test_a_listed_but_unbuilt_technique_is_refused_not_implemented(monkeypatch):
    # an option whose technique is not yet built is never ignored silently
    monkeypatch.setattr(ss, "BUILT_TECHNIQUES", frozenset())
    with pytest.raises(ScopeError) as exc:
        ss.require_technique({"id": "s1", "tamper_after_mac": True}, verified())
    assert exc.value.reason == "not_implemented"
    assert ss.active_attacks({"id": "s1", "tamper_after_mac": True}, verified()) == set()


def test_attack_options_are_found_anywhere_in_a_document():
    scenario = {
        "id": "sc",
        "steps": [{"id": "a"}, {"id": "b", "config": {"tamper_after_mac": True}}],
        "subflows": {"child": {"steps": [{"id": "c", "tamper_after_mac": True}]}},
    }
    found = ss.find_attack_options(scenario)
    assert found == ["steps[1].config.tamper_after_mac", "subflows.child.steps[0].tamper_after_mac"]
    assert ss.find_attack_options({"steps": [{"id": "a", "payload": {"x": 1}}]}) == []
    flow = {"nodes": [{"id": "n", "config": {"tamper_after_mac": True}}]}
    assert ss.find_attack_options(flow) == ["nodes[0].config.tamper_after_mac"]


# -- providers and loopback ---------------------------------------------------


@pytest.mark.parametrize(
    "host",
    ["api.stripe.com", "API.Stripe.com", "checkout-test.adyen.com", "api-m.sandbox.paypal.com"],
)
def test_a_provider_host_is_on_the_deny_list(host):
    assert ss.provider_host(host) is not None


@pytest.mark.parametrize("host", ["stripe.test", "notstripe.com", "127.0.0.1", "sim-stripe"])
def test_a_simulator_or_a_look_alike_name_is_not(host):
    assert ss.provider_host(host) is None


def test_loopback_is_decided_on_the_address():
    assert ss.all_loopback(["127.0.0.1", "127.8.0.9", "::1"]) is True
    assert ss.all_loopback(["127.0.0.1", "10.0.0.1"]) is False
    assert ss.all_loopback([]) is False
    assert ss.all_loopback(["localhost"]) is False  # a name is not an address


def test_card_ranges_match_by_prefix_and_length():
    ranges = [{"name": "v", "bin": "400000", "length": 16}, {"name": "any", "bin": "22"}]
    assert ss.in_card_ranges("4000001234567899", ranges) is True
    assert ss.in_card_ranges("400000123456789", ranges) is False
    assert ss.in_card_ranges("2212345678901", ranges) is True
    assert ss.in_card_ranges("5555555555554444", ranges) is False
    assert ss.in_card_ranges("4000001234567899", []) is False
