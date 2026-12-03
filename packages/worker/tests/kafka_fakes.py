"""An in-memory Kafka cluster with the aiokafka surface the Kafka adapter family
uses (ADR-0015). Shared by the adapter, responder and flow-responder suites.

It models what the family's correctness depends on: partitions with offsets,
manual assignment with seek-to-end, consumer groups that split partitions,
headers, keys and record timestamps. It does not model replication, retries or
wire errors; the opt-in real-broker tests cover those.
"""

from __future__ import annotations

import asyncio
import time
import zlib
from collections import namedtuple
from dataclasses import dataclass, field

TopicPartition = namedtuple("TopicPartition", ["topic", "partition"])
OffsetAndTimestamp = namedtuple("OffsetAndTimestamp", ["offset", "timestamp"])
OffsetAndMetadata = namedtuple("OffsetAndMetadata", ["offset", "metadata"])


@dataclass
class Record:
    topic: str
    partition: int
    offset: int
    key: bytes | None
    value: bytes
    headers: tuple
    timestamp: int


@dataclass
class Metadata:
    topic: str
    partition: int
    offset: int
    timestamp: int


class _ClusterMeta:
    def __init__(self, cluster: FakeCluster) -> None:
        self._cluster = cluster

    def partitions_for_topic(self, topic):
        parts = self._cluster.topics.get(topic)
        return set(range(len(parts))) if parts is not None else None


class _Client:
    def __init__(self, cluster: FakeCluster) -> None:
        self._cluster = cluster

    async def fetch_all_metadata(self):
        if self._cluster.down:
            raise ConnectionError("Unable to bootstrap from fake cluster")
        return _ClusterMeta(self._cluster)


@dataclass
class FakeCluster:
    topics: dict[str, list[list[Record]]] = field(default_factory=dict)
    configs: dict[str, dict] = field(default_factory=dict)
    groups: dict[str, list] = field(default_factory=dict)
    brokers: int = 1
    down: bool = False
    clock_ms: int | None = None
    created: list = field(default_factory=list)
    deleted: list = field(default_factory=list)
    kwargs_seen: list = field(default_factory=list)
    group_offsets: dict = field(default_factory=dict)

    def rebalance(self, group: str) -> None:
        """Split the subscribed partitions round-robin over the group's
        members; each member applies its share at its next getmany()."""
        members = self.groups.get(group, [])
        topics = sorted({t for m in members for t in m.subscribed})
        tps = [TopicPartition(t, p) for t in topics for p in range(len(self.topics.get(t, [])))]
        plan: dict[int, list] = {id(m): [] for m in members}
        for i, tp in enumerate(tps):
            plan[id(members[i % len(members)])].append(tp)
        for m in members:
            m._pending_assign = plan[id(m)]

    def now_ms(self) -> int:
        return self.clock_ms if self.clock_ms is not None else int(time.time() * 1000)

    def add_topic(self, name: str, partitions: int = 3, **configs) -> None:
        self.topics[name] = [[] for _ in range(partitions)]
        self.configs[name] = dict(configs)

    def append(self, topic, value, key=None, headers=None, partition=None) -> Record:
        parts = self.topics.get(topic)
        if parts is None:
            raise ValueError(f"UnknownTopicOrPartitionError: {topic}")
        if partition is None:
            partition = (zlib.crc32(key) % len(parts)) if key else 0
        log = parts[partition]
        rec = Record(topic, partition, len(log), key, value, tuple(headers or ()), self.now_ms())
        log.append(rec)
        return rec

    def records(self, topic) -> list[Record]:
        return [r for part in self.topics.get(topic, []) for r in part]

    # -- factories the adapter family calls --------------------------------

    def install(self, monkeypatch, module) -> None:
        """Point one adapter module's aiokafka factories at this cluster."""
        monkeypatch.setattr(module, "_make_producer", self.producer, raising=False)
        monkeypatch.setattr(module, "_make_consumer", self.consumer, raising=False)
        monkeypatch.setattr(module, "_make_admin", self.admin, raising=False)
        monkeypatch.setattr(module, "_topic_partition", TopicPartition, raising=False)
        monkeypatch.setattr(
            module,
            "_new_topic",
            lambda n, p, r, c: {"name": n, "partitions": p, "replication": r, "configs": c},
            raising=False,
        )

    def producer(self, **kw):
        self.kwargs_seen.append(("producer", kw))
        return FakeProducer(self, kw)

    def consumer(self, *topics, **kw):
        self.kwargs_seen.append(("consumer", kw))
        return FakeConsumer(self, topics, kw)

    def admin(self, **kw):
        self.kwargs_seen.append(("admin", kw))
        return FakeAdmin(self)


class FakeProducer:
    def __init__(self, cluster: FakeCluster, kw: dict) -> None:
        self.cluster = cluster
        self.kw = kw
        self.client = _Client(cluster)
        self.started = False
        self.sent: list[Record] = []

    async def start(self):
        if self.cluster.down:
            raise ConnectionError("KafkaConnectionError: Unable to bootstrap from fake cluster")
        self.started = True

    async def stop(self):
        self.started = False

    async def send_and_wait(self, topic, value, key=None, headers=None, partition=None):
        rec = self.cluster.append(topic, value, key, headers, partition)
        self.sent.append(rec)
        await asyncio.sleep(0)
        return Metadata(rec.topic, rec.partition, rec.offset, rec.timestamp)

    async def partitions_for(self, topic):
        parts = self.cluster.topics.get(topic)
        if parts is None:
            raise ValueError(f"unknown topic {topic}")
        return set(range(len(parts)))


class FakeConsumer:
    def __init__(self, cluster: FakeCluster, topics, kw: dict) -> None:
        self.cluster = cluster
        self.kw = kw
        self.subscribed = list(topics)
        self.group = kw.get("group_id")
        self.listener = None
        self._client = _Client(cluster)
        self._assigned: list[TopicPartition] = []
        self._pos: dict[TopicPartition, int] = {}
        self.committed: dict[TopicPartition, int] = {}
        self.started = False
        self.stopped = False
        self._pending_assign: list | None = None
        self.seeked_to_end: list = []

    async def start(self):
        if self.cluster.down:
            raise ConnectionError("KafkaConnectionError: Unable to bootstrap from fake cluster")
        self.started = True
        if self.group and self.subscribed:
            self._join()

    def subscribe(self, topics, listener=None):
        self.subscribed = list(topics)
        self.listener = listener

    def _join(self) -> None:
        members = self.cluster.groups.setdefault(self.group, [])
        if self not in members:
            members.append(self)
        self.cluster.rebalance(self.group)

    async def _apply_rebalance(self) -> None:
        new, self._pending_assign = self._pending_assign, None
        if self.listener is not None and self._assigned:
            await self.listener.on_partitions_revoked(set(self._assigned))
        offsets = self.cluster.group_offsets.setdefault(self.group, {})
        self._assigned = list(new)
        self._pos = {}
        for tp in new:
            log = self.cluster.topics[tp.topic][tp.partition]
            self._pos[tp] = offsets.get(tp, len(log))  # committed, else latest
        if self.listener is not None:
            await self.listener.on_partitions_assigned(set(new))

    def assign(self, tps):
        self._assigned = list(tps)

    def assignment(self):
        return frozenset(self._assigned)

    async def seek_to_end(self, *tps):
        for tp in tps or self._assigned:
            self.seeked_to_end.append(tp)
            self._pos[tp] = len(self.cluster.topics[tp.topic][tp.partition])

    def seek(self, tp, offset):
        self._pos[tp] = offset

    async def position(self, tp):
        return self._pos.setdefault(tp, len(self.cluster.topics[tp.topic][tp.partition]))

    async def offsets_for_times(self, query):
        out = {}
        for tp, ts in query.items():
            log = self.cluster.topics[tp.topic][tp.partition]
            hit = next((r for r in log if r.timestamp >= ts), None)
            out[tp] = OffsetAndTimestamp(hit.offset, hit.timestamp) if hit else None
        return out

    async def end_offsets(self, tps):
        return {tp: len(self.cluster.topics[tp.topic][tp.partition]) for tp in tps}

    async def getmany(self, timeout_ms=0):
        deadline = time.monotonic() + timeout_ms / 1000
        while True:
            if self._pending_assign is not None:
                await self._apply_rebalance()
            batch = {}
            for tp in list(self._assigned):
                pos = self._pos.get(tp)
                if pos is None:
                    pos = self._pos[tp] = len(self.cluster.topics[tp.topic][tp.partition])
                recs = self.cluster.topics[tp.topic][tp.partition][pos:]
                if recs:
                    batch[tp] = recs
                    self._pos[tp] = pos + len(recs)
                    self.committed[tp] = self._pos[tp]
                    if self.group:
                        self.cluster.group_offsets.setdefault(self.group, {})[tp] = self._pos[tp]
            if batch or time.monotonic() >= deadline:
                return batch
            await asyncio.sleep(0.005)

    async def stop(self):
        self.stopped = True
        self.started = False
        members = self.cluster.groups.get(self.group) or []
        if self in members:
            members.remove(self)
            self.cluster.rebalance(self.group)


class FakeAdmin:
    def __init__(self, cluster: FakeCluster) -> None:
        self.cluster = cluster

    async def start(self):
        if self.cluster.down:
            raise ConnectionError("KafkaConnectionError: Unable to bootstrap from fake cluster")

    async def close(self):
        pass

    async def list_topics(self):
        return list(self.cluster.topics)

    async def describe_cluster(self):
        return {
            "cluster_id": "fake",
            "controller_id": 1,
            "brokers": [
                {"node_id": i + 1, "host": "fake", "port": 9092 + i}
                for i in range(self.cluster.brokers)
            ],
        }

    async def create_topics(self, new_topics):
        errors = []
        for t in new_topics:
            if t["name"] in self.cluster.topics:
                errors.append((t["name"], 36, f"Topic '{t['name']}' already exists."))
                continue
            self.cluster.add_topic(t["name"], t["partitions"], **t["configs"])
            self.cluster.created.append(t)
            errors.append((t["name"], 0, None))

        class Resp:
            topic_errors = errors

        return Resp()

    async def delete_topics(self, names):
        codes = []
        for n in names:
            codes.append((n, 0 if n in self.cluster.topics else 3))
            self.cluster.topics.pop(n, None)
            self.cluster.deleted.append(n)

        class Resp:
            topic_error_codes = codes

        return Resp()

    async def describe_topics(self, names):
        out = []
        for n in names:
            parts = self.cluster.topics.get(n) or []
            out.append(
                {
                    "topic": n,
                    "error_code": 0,
                    "partitions": [
                        {"partition": i, "leader": 1, "replicas": [1], "isr": [1]}
                        for i in range(len(parts))
                    ],
                }
            )
        return out

    async def list_consumer_groups(self):
        return [(g, "consumer") for g in sorted(self.cluster.group_offsets)]

    async def list_consumer_group_offsets(self, group):
        return {
            tp: OffsetAndMetadata(off, "")
            for tp, off in (self.cluster.group_offsets.get(group) or {}).items()
        }
