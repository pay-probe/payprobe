"""KafkaFlowResponder: a listening Kafka consumer whose reply is computed by a
participant-flow graph (ADR-0015).

The Kafka counterpart of :class:`~worker.adapters.nats.flow_responder.NatsFlowResponder`.
It is a :class:`~worker.adapters.kafka.responder.KafkaResponder` (consumer group,
codec decode, metrics, chaos, reply routing) whose rule matching is swapped for
a **graph walk**: each record runs through a participant flow and the reply
node's payload is produced to the request's reply topic, in the same
``respond`` shape a KafkaResponder rule returns::

    {"json": {...}, "topic"?: "override.reply.topic", "headers"?: {...},
     "drop"?, "delay_ms"?}

The flow runtime and the correlated trace come from
:class:`~worker.adapters.flow_mixin.FlowTraceMixin`; this class overrides only
the Kafka-shaped trace hooks (topic / partition / offset / group where TCP
records MTI / DE 39).
"""

from __future__ import annotations

import uuid
from typing import Any

from ..flow_mixin import FlowTraceMixin
from .responder import KafkaResponder


class KafkaFlowResponder(FlowTraceMixin, KafkaResponder):
    TRACE_KIND = "kafka"

    def __init__(
        self,
        config: dict,
        flow: dict,
        *,
        downstream: dict | None = None,
        sink=None,
        run_id: str = "flow",
    ) -> None:
        super().__init__(config)  # KafkaResponder.__init__
        self._init_flow(flow, downstream=downstream, sink=sink, run_id=run_id)

    # -- Kafka-shaped correlation / trace hooks ------------------------------

    def _correlation_field(self) -> str:
        """Body key carrying the business correlation id (``correlation_id`` by
        default; a DE number such as ``11`` for the ``iso8583`` codec)."""
        return str((self.config.get("correlation") or {}).get("field", "correlation_id"))

    def _correlation_id(self, parsed: dict) -> str:
        """The body field first (it travels through every hop), then the
        request/reply correlation header, else a fresh id."""
        field = self._correlation_field()
        body = parsed.get("body")
        val = None
        if isinstance(body, dict):
            val = body.get(field)
            if val is None and isinstance(body.get("de"), dict):
                val = body["de"].get(field)
        if val is None and parsed.get("correlation"):
            val = bytes(parsed["correlation"]).decode("utf-8", errors="replace")
        return str(val) if val else uuid.uuid4().hex[:12]

    def _inject_correlation(self, payload: Any, cid: str) -> None:
        if not isinstance(payload, dict):
            return
        payload.setdefault(self._correlation_field(), cid)
        de = payload.get("de")
        if isinstance(de, dict):
            de.setdefault("11", cid)

    def _trace_request(self, parsed: dict) -> dict:
        return {
            "topic": parsed.get("topic"),
            "partition": parsed.get("partition"),
            "offset": parsed.get("offset"),
            "key": parsed.get("key"),
            "group": self.group_id,
            "reply_topic": parsed.get("reply_topic") or None,
            "headers": parsed.get("headers"),
            **({"schema_id": parsed["schema_id"]} if parsed.get("schema_id") is not None else {}),
            "body": parsed.get("body"),
        }

    def _trace_label(self, parsed: dict) -> str:
        return str(parsed.get("topic") or "?")

    async def stop(self) -> None:
        await super().stop()
        try:
            await self._registry.disconnect_all()
        except Exception:  # noqa: S110, BLE001 - best-effort teardown
            pass
