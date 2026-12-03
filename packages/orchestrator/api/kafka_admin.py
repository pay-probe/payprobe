"""Kafka cluster observation and topic administration (ADR-0015 decision 11).

The cluster is the team's own; PayProbe connects to it, it never runs it. These
functions let the portal and MCP *observe* a cluster (brokers, topics, consumer
groups with lag) and, as an explicit operator action, create or delete a topic.

A cluster is addressed by a **connection** (its worker-shaped config, already
decrypted), not by a registry of its own: the connection that produces or
consumes is the cluster's address. The aiokafka clients come from the worker
adapter's factories, so tests substitute the in-memory cluster and the
optional dependency stays lazy.

Cost: every call opens one admin client (plus one consumer for lag) and closes
it. With the ``avro`` codec (ADR-0016) :func:`probe` also reads the Schema
Registry: one subject lookup per named topic, read-only, stopping at the first
"unreachable". ``groups`` makes one offsets request per group, so it is capped at
``MAX_GROUPS`` and filterable by prefix.
"""

from __future__ import annotations

import contextlib
from typing import Any

#: groups examined per ``groups`` call; more are reported as truncated.
MAX_GROUPS = 50
#: topic names a Test connection returns for a picker (``list_topics``).
MAX_TOPIC_NAMES = 2000


def _kafka():
    from worker.adapters.kafka import adapter

    return adapter


async def _admin(cfg: dict):
    k = _kafka()
    admin = k._make_admin(bootstrap_servers=k.bootstrap_from(cfg), **k.client_opts(cfg))
    await admin.start()
    return admin


def _user_topics(names) -> list[str]:
    return sorted(n for n in names if not str(n).startswith("__"))


async def cluster_overview(cfg: dict) -> dict:
    """Brokers, controller and user-topic count of the connection's cluster."""
    admin = await _admin(cfg)
    try:
        desc = await admin.describe_cluster()
        topics = _user_topics(await admin.list_topics())
    finally:
        with contextlib.suppress(Exception):
            await admin.close()
    brokers = [
        {"node_id": b.get("node_id"), "host": b.get("host"), "port": b.get("port"),
         "rack": b.get("rack")}
        for b in desc.get("brokers") or []
    ]
    return {
        "bootstrap": _kafka().bootstrap_from(cfg),
        "cluster_id": desc.get("cluster_id"),
        "controller_id": desc.get("controller_id"),
        "brokers": brokers,
        "topics": len(topics),
    }


async def list_topics(cfg: dict) -> dict:
    """User topics with partition count, replication factor and how many
    partitions are under-replicated (ISR smaller than the replica set)."""
    admin = await _admin(cfg)
    try:
        names = _user_topics(await admin.list_topics())
        described = await admin.describe_topics(names) if names else []
    finally:
        with contextlib.suppress(Exception):
            await admin.close()
    rows = []
    for t in described:
        parts = t.get("partitions") or []
        rows.append({
            "name": t.get("topic"),
            "partitions": len(parts),
            "replication_factor": len(parts[0].get("replicas") or []) if parts else 0,
            "under_replicated": sum(
                1 for p in parts if len(p.get("isr") or []) < len(p.get("replicas") or [])
            ),
        })
    rows.sort(key=lambda r: str(r["name"]))
    return {"topics": rows}


async def create_topic(
    cfg: dict, *, name: str, partitions: int = 3, replication_factor: int | None = None,
    retention_ms: int | None = None,
) -> dict:
    """Create one topic. The replication factor defaults to min(3, brokers) and
    retention to the adapter's bounded default (1 h)."""
    k = _kafka()
    admin = await _admin(cfg)
    try:
        if replication_factor is None:
            desc = await admin.describe_cluster()
            replication_factor = min(3, max(1, len(desc.get("brokers") or [])))
        configs = {"retention.ms": str(int(retention_ms or k.DEFAULT_RETENTION_MS))}
        resp = await admin.create_topics(
            [k._new_topic(name, int(partitions), int(replication_factor), configs)]
        )
    finally:
        with contextlib.suppress(Exception):
            await admin.close()
    for err in getattr(resp, "topic_errors", None) or ():
        if err[1] != 0:
            raise ValueError(f"create topic '{name}': {err[2] or f'error code {err[1]}'}")
    return {"name": name, "partitions": int(partitions),
            "replication_factor": int(replication_factor), "retention_ms": configs["retention.ms"]}


async def delete_topic(cfg: dict, *, name: str) -> dict:
    admin = await _admin(cfg)
    try:
        resp = await admin.delete_topics([name])
    finally:
        with contextlib.suppress(Exception):
            await admin.close()
    for err in getattr(resp, "topic_error_codes", None) or ():
        if err[1] != 0:
            raise ValueError(f"delete topic '{name}': error code {err[1]}")
    return {"deleted": name}


async def list_groups(cfg: dict, *, prefix: str = "") -> dict:
    """Consumer groups (optionally only those starting with ``prefix``) with
    committed offset, end offset and lag per partition."""
    k = _kafka()
    admin = await _admin(cfg)
    consumer = None
    try:
        all_groups = sorted(
            str(g[0] if isinstance(g, (tuple, list)) else g)
            for g in await admin.list_consumer_groups()
        )
        wanted = [g for g in all_groups if g.startswith(prefix)]
        truncated = len(wanted) > MAX_GROUPS
        wanted = wanted[:MAX_GROUPS]
        committed: dict[str, dict] = {}
        for g in wanted:
            committed[g] = await admin.list_consumer_group_offsets(g) or {}
        tps = {tp for offs in committed.values() for tp in offs}
        ends: dict[Any, int] = {}
        if tps:
            consumer = k._make_consumer(
                bootstrap_servers=k.bootstrap_from(cfg), group_id=None,
                enable_auto_commit=False, **k.client_opts(cfg),
            )
            await consumer.start()
            ends = await consumer.end_offsets(list(tps))
    finally:
        with contextlib.suppress(Exception):
            await admin.close()
        if consumer is not None:
            with contextlib.suppress(Exception):
                await consumer.stop()
    groups = []
    for g in wanted:
        parts = []
        for tp, meta in sorted(committed[g].items(), key=lambda kv: (kv[0].topic, kv[0].partition)):
            offset = getattr(meta, "offset", meta)
            end = ends.get(tp)
            parts.append({
                "topic": tp.topic, "partition": tp.partition, "committed": offset, "end": end,
                "lag": (end - offset) if end is not None and offset is not None and offset >= 0
                else None,
            })
        groups.append({
            "group_id": g,
            "lag": sum(p["lag"] or 0 for p in parts),
            "partitions": parts,
        })
    return {"groups": groups, "truncated": truncated, "total": len(all_groups)}


def named_topics(cfg: dict) -> list[str]:
    """Every topic a connection names: ``topic``, the responder's ``topics`` and
    ``reply_topic``, in that order, without duplicates."""
    many = cfg.get("topics") or []
    if isinstance(many, str):
        many = many.split(",")
    names = [cfg.get("topic"), *many, cfg.get("reply_topic")]
    return list(dict.fromkeys(str(n).strip() for n in names if n and str(n).strip()))


async def probe(cfg: dict, *, with_names: bool = False) -> dict:
    """Read-only: brokers in metadata and the partition count of every topic the
    connection names (None = missing). Never creates anything. With
    ``with_names`` also the cluster's user topic names, capped at
    ``MAX_TOPIC_NAMES``, for a picker."""
    admin = await _admin(cfg)
    try:
        desc = await admin.describe_cluster()
        existing = set(await admin.list_topics())
        names = named_topics(cfg)
        present = [n for n in names if n in existing]
        described = await admin.describe_topics(present) if present else []
    finally:
        with contextlib.suppress(Exception):
            await admin.close()
    parts = {t.get("topic"): len(t.get("partitions") or []) for t in described}
    out: dict[str, Any] = {
        "brokers": len(desc.get("brokers") or []),
        "cluster_id": desc.get("cluster_id"),
        "topics": {n: parts.get(n) if n in existing else None for n in names},
    }
    if with_names:
        user = _user_topics(existing)
        out["topic_names"] = user[:MAX_TOPIC_NAMES]
        out["topic_names_truncated"] = len(user) > MAX_TOPIC_NAMES
    registry = await registry_probe(cfg)
    if registry is not None:
        out["registry"] = registry
    return out


async def registry_probe(cfg: dict) -> dict | None:
    """Read-only Schema Registry check for an ``avro`` connection (ADR-0016
    decision 10): the value subject of every topic the connection names, and
    the schema id it resolves to. None for any other codec. Never raises."""
    from worker.adapters.messaging import avro, codecs

    url = avro.redact_url((cfg.get("schema_registry") or {}).get("url"))
    try:
        if codecs.check(cfg.get("codec"), "kafka") != "avro":
            return None
        codec = _kafka().make_avro("avro", cfg)
    except Exception as exc:  # noqa: BLE001 - a config error is the result, never raised
        return {"url": url, "error": str(exc)}
    out: dict[str, Any] = {"url": codec.registry.url, "subjects": {}}
    try:
        for topic in named_topics(cfg):
            out["subjects"][topic] = await codec.describe(topic)
    except avro.RegistryUnreachable as exc:
        out["error"] = str(exc)
    finally:
        await codec.close()
    return out


def _registry_reading(reg: dict) -> tuple[list[str], str | None]:
    """Facts and the first error of a :func:`registry_probe` result."""
    if reg.get("error"):
        return [], str(reg["error"])
    facts, errors = [], []
    for topic, row in (reg.get("subjects") or {}).items():
        label = row.get("subject") or f"pinned id {row.get('schema_id')}"
        if row.get("error"):
            errors.append(f"topic '{topic}' ({label}): {row['error']}")
        else:
            facts.append(f"{label}: schema id {row.get('schema_id')}")
    return facts, (f"schema registry reachable; {errors[0]}" if errors else None)


def verdict(cfg: dict, res: dict) -> dict:
    """One reading of a :func:`probe` result, shared by Test connection and the
    diagnostics ``kafka`` layer so the two never disagree.

    A missing topic fails, unless the connection sets ``create_topics``: then it
    is created at the first connect of a run, and the check passes with a note.
    With the ``avro`` codec an unreachable registry or a topic whose value
    subject does not resolve fails too (ADR-0016 decision 10).
    """
    v = _topic_verdict(cfg, res)
    reg = res.get("registry")
    if reg is None:
        return v
    facts, error = _registry_reading(reg)
    v["detail"] = "; ".join([v["detail"], *facts]) if facts else v["detail"]
    if error and v["ok"]:
        v.update(ok=False, error=error)
    return v


def _topic_verdict(cfg: dict, res: dict) -> dict:
    brokers = int(res.get("brokers") or 0)
    topics = res.get("topics") or {}
    create = bool(cfg.get("create_topics"))
    present = {n: p for n, p in topics.items() if p}
    missing = [n for n, p in topics.items() if not p]
    facts = [f"{brokers} broker(s)"] + [f"{n}: {p} partition(s)" for n, p in present.items()]
    if not topics:
        facts.append("no topic set on the connection")
    if brokers == 0:
        return {"ok": False, "error": "the cluster answered with no brokers in its metadata",
                "detail": "; ".join(facts), "missing": missing, "will_create": []}
    if missing and create:
        facts.append("created at the first connect of a run (create_topics): "
                     + ", ".join(missing))
        return {"ok": True, "error": None, "detail": "; ".join(facts),
                "missing": [], "will_create": missing}
    if missing:
        quoted = ", ".join(f"'{n}'" for n in missing)
        return {"ok": False,
                "error": f"brokers reachable ({brokers}); topic {quoted} "
                         f"{'does' if len(missing) == 1 else 'do'} not exist",
                "detail": "; ".join(facts), "missing": missing, "will_create": []}
    return {"ok": True, "error": None, "detail": "; ".join(facts),
            "missing": [], "will_create": []}
