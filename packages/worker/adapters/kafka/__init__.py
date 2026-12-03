"""Apache Kafka adapter family (ADR-0015).

PayProbe as either side of a Kafka conversation:
:class:`~worker.adapters.kafka.adapter.KafkaAdapter` is the outbound client
(produce / request / consume); :class:`~worker.adapters.kafka.responder.KafkaResponder`
is the rules-driven consumer-group simulator;
:class:`~worker.adapters.kafka.flow_responder.KafkaFlowResponder` computes each
reply by walking a participant flow.

The cluster is the team's own, outside PayProbe: PayProbe produces to, requests
on and consumes from it, and never runs or reconfigures it (ADR-0015 decision 13). ``aiokafka`` is optional and imported
lazily, so its absence means "adapter unavailable", not an import crash.
"""
