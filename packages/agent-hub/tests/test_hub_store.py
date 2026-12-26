"""RegistryStore lifecycle against PostgreSQL — the provenance discipline applied to prompts."""

import pytest
from agent_hub.store import (
    Conflict,
    Guardrail,
    NotFound,
    heartbeat_list_sql,
    run_list_sql,
    spec_hash,
)
from hub_testkit import agent_spec


async def test_create_makes_version_1_draft(store):
    d = await store.create("agent", "a1", agent_spec(), by="dave")
    assert d["status"] == "draft"
    assert d["active_version"] is None
    assert d["latest_version"] == 1
    assert d["versions"][0]["status"] == "draft"
    assert d["spec"] is None  # nothing active yet


async def test_create_twice_conflicts(store):
    await store.create("agent", "a1", agent_spec())
    with pytest.raises(Conflict):
        await store.create("agent", "a1", agent_spec())


async def test_publish_activates_and_supersedes(store):
    await store.create("agent", "a1", agent_spec(role="v1"))
    v1 = await store.publish("agent", "a1", 1, by="dave")
    assert v1["status"] == "active" and v1["published_by"] == "dave"
    assert (await store.get("agent", "a1"))["status"] == "active"

    await store.add_version("agent", "a1", agent_spec(role="v2"))
    await store.publish("agent", "a1", 2)
    d = await store.get("agent", "a1")
    assert d["active_version"] == 2
    assert [v["status"] for v in d["versions"]] == ["superseded", "active"]
    assert d["spec"]["role"] == "v2"


async def test_published_version_is_immutable(store):
    await store.create("agent", "a1", agent_spec())
    await store.publish("agent", "a1", 1)
    with pytest.raises(Conflict):
        await store.update_draft("agent", "a1", 1, agent_spec(role="edited"))
    with pytest.raises(Conflict):
        await store.publish("agent", "a1", 1)  # already active


async def test_draft_edit_changes_hash(store):
    await store.create("agent", "a1", agent_spec())
    before = (await store.get_version("agent", "a1", 1))["spec_sha256"]
    after = (await store.update_draft("agent", "a1", 1, agent_spec(role="edited")))["spec_sha256"]
    assert before != after
    assert after == spec_hash(agent_spec(role="edited"))


async def test_resolve_bare_name_and_pins(store):
    assert await store.resolve("agent", "a1") is None
    await store.create("agent", "a1", agent_spec(role="one"))
    assert await store.resolve("agent", "a1") is None  # draft is not runnable
    await store.publish("agent", "a1", 1)
    assert (await store.resolve("agent", "a1"))[1] == 1
    await store.add_version("agent", "a1", agent_spec(role="two"))
    await store.publish("agent", "a1", 2)
    _, ver, spec = await store.resolve("agent", "a1")
    assert (ver, spec["role"]) == (2, "two")
    assert (await store.resolve("agent", "a1@1"))[2]["role"] == "one"  # pin survives
    assert await store.resolve("agent", "a1@3") is None
    assert await store.resolve("agent", "a1@x") is None


async def test_retire_stops_resolution_and_new_versions(store):
    await store.create("agent", "a1", agent_spec())
    await store.publish("agent", "a1", 1)
    d = await store.retire("agent", "a1", by="dave")
    assert d["status"] == "retired"
    assert await store.resolve("agent", "a1") is None
    assert await store.resolve("agent", "a1@1") is None
    with pytest.raises(Conflict):
        await store.add_version("agent", "a1", agent_spec())
    with pytest.raises(Conflict):
        await store.publish("agent", "a1", 1)


async def test_builtin_cannot_be_retired(store):
    await store.create("agent", "seeded", agent_spec(), builtin=True)
    with pytest.raises(Guardrail):
        await store.retire("agent", "seeded")


async def test_not_found_paths(store):
    with pytest.raises(NotFound):
        await store.get("agent", "nope")
    await store.create("agent", "a1", agent_spec())
    with pytest.raises(NotFound):
        await store.get_version("agent", "a1", 9)
    with pytest.raises(NotFound):
        await store.add_version("workflow", "a1", {})  # kinds are separate namespaces


async def test_pause_flag_round_trips(store):
    assert await store.paused() == {"paused": False, "by": None, "at": None}
    v = await store.set_paused(True, by="dave")
    assert v["paused"] is True and v["by"] == "dave" and v["at"]
    assert (await store.paused())["paused"] is True
    assert (await store.set_paused(False))["paused"] is False


async def test_migrations_are_recorded_and_idempotent(store):
    assert await store.schema_version() >= 1
    assert await store.migrate() == []  # nothing new to apply
    await store.create("agent", "a1", agent_spec())
    await store.publish("agent", "a1", 1)
    # a second pool over the same database sees the committed state
    from agent_hub.store import RegistryStore
    from hub_testkit import TEST_DSN

    other = await RegistryStore.connect(TEST_DSN, pool_max=1)
    try:
        assert (await other.resolve("agent", "a1"))[1] == 1
    finally:
        await other.close()


async def test_restart_watchdog_fails_only_orphaned_running_rows(store):
    """A `running` row older than its version's wall_clock_s (+ grace) belongs
    to a dead process; a fresh one is left alone (it may be mid-flight)."""
    await store.create("agent", "a1", agent_spec())
    await store.publish("agent", "a1", 1)
    ver = await store.get_version("agent", "a1", 1)

    def hb(hb_id: str) -> dict:
        return {
            "id": hb_id,
            "agent": "a1",
            "version": 1,
            "spec_sha256": ver["spec_sha256"],
            "wake": "manual",
        }

    fresh = await store.start_heartbeat(hb("fresh"))
    assert fresh["status"] == "running"
    assert await store.reconcile_running() == []  # inside its wall clock: untouched

    # a second running row for the same agent is impossible (coalescing index),
    # so finish the fresh one, then plant a stale running row and backdate it
    await store.record_heartbeat(
        "fresh", "done", steps=[], proposed=[], journal=[], tokens={}, result="ok", error=None
    )
    await store.start_heartbeat(hb("stale"))
    await store._pool.execute(
        "UPDATE agent_hub_heartbeats SET started_at = NOW() - interval '1 hour' WHERE id='stale'"
    )
    orphaned = await store.reconcile_running()
    assert [o["id"] for o in orphaned] == ["stale"]
    assert orphaned[0]["status"] == "failed" and orphaned[0]["error"] == "orphaned by restart"
    assert orphaned[0]["finished_at"]
    assert await store.running_heartbeat("a1") is None  # the agent can wake again
    assert (await store.get_heartbeat("fresh"))["status"] == "done"  # finished rows untouched


async def test_one_active_version_is_enforced_by_the_database(store):
    """Belt and braces: even a buggy code path cannot leave two actives."""
    import asyncpg

    await store.create("agent", "a1", agent_spec())
    await store.publish("agent", "a1", 1)
    await store.add_version("agent", "a1", agent_spec())
    with pytest.raises(asyncpg.UniqueViolationError):
        await store._pool.execute(
            "UPDATE agent_hub_versions SET status='active' WHERE name='a1' AND version=2"
        )


async def test_list_carries_what_a_card_shows_and_flags_an_unpublished_draft(store):
    """The registry page builds its cards from the list alone: triggers and
    tools (or workflow nodes) come from the active spec, from the draft while
    nothing is published, and a draft newer than the active version is flagged."""
    await store.create(
        "agent",
        "a1",
        agent_spec(
            role="v1",
            instructions="never listed",
            triggers=[
                {"kind": "schedule", "interval_sec": 900},
                {"kind": "event", "event": "run.failed"},
            ],
        ),
    )
    (only,) = await store.list("agent")
    assert only["spec_from"] == "latest" and only["latest_status"] == "draft"
    assert only["role"] == "v1" and only["mode"] == "advisor"
    assert only["tools"] == ["list_runs", "platform_status"]
    assert only["triggers"] == [
        {"kind": "schedule", "interval_sec": 900},
        {"kind": "event", "event": "run.failed"},
    ]
    assert "instructions" not in only and "nodes" not in only

    await store.publish("agent", "a1", 1)
    await store.add_version("agent", "a1", agent_spec(role="v2", mode="plan"))
    (only,) = await store.list("agent")
    # the card describes what runs today, and says a newer draft is waiting
    assert only["spec_from"] == "active" and only["role"] == "v1" and only["mode"] == "advisor"
    assert only["active_version"] == 1 and only["latest_version"] == 2
    assert only["latest_status"] == "draft"

    await store.create(
        "workflow",
        "w1",
        {
            "description": "gate then run",
            "nodes": [
                {"id": "gate", "type": "approval", "roles": ["admin"]},
                {
                    "id": "rerun",
                    "type": "run",
                    "kind": "scenario_run",
                    "request": {"scenario_ids": ["s"]},
                },
            ],
            "edges": [{"from": "gate", "to": "rerun", "when": "approved"}],
            "triggers": [
                {"kind": "event", "event": "run.failed", "inputs": {"x": "${event.run_id}"}}
            ],
        },
    )
    (wf,) = await store.list("workflow")
    assert wf["role"] == "gate then run" and wf["mode"] is None
    assert wf["nodes"] == [{"id": "gate", "type": "approval"}, {"id": "rerun", "type": "run"}]
    assert wf["triggers"] == [{"kind": "event", "event": "run.failed"}]  # no request bodies
    assert "tools" not in wf


# -- the activity lists (heartbeats, workflow runs) ------------------------------------

_SEED_HEARTBEATS = """
INSERT INTO agent_hub_heartbeats (id, agent, version, spec_sha256, wake, status, subject, started_at)
SELECT 'hb' || g, CASE WHEN g = 7 THEN 'rare' ELSE 'observer' END, 1, 'x', 'schedule', 'done',
       CASE WHEN g = 9 THEN 'run:r9' END, NOW() - (g || ' minutes')::interval
  FROM generate_series(1, $1) g"""
_SEED_RUNS = """
INSERT INTO agent_hub_runs (id, workflow, version, spec_sha256, status, started_at)
SELECT 'run' || g, CASE WHEN g = 7 THEN 'rare' ELSE 'nightly' END, 1, 'x',
       CASE WHEN g = 9 THEN 'waiting' ELSE 'done' END, NOW() - (g || ' minutes')::interval
  FROM generate_series(1, $1) g"""


async def _plan(store, statement: tuple[str, list], cached: bool = False) -> str:
    """The plan PostgreSQL picks for a list statement.

    ``cached`` asks for the generic plan: the one a connection keeps once it
    has run the statement a few times, built without looking at the values.
    Plain EXPLAIN with values only shows the plan of a first execution.
    """
    sql, args = statement
    async with store._pool.acquire() as con:
        if not cached:
            rows = await con.fetch("EXPLAIN " + sql, *args)
            return "\n".join(r[0] for r in rows)
        types = ", ".join(["text"] * (len(args) - 1) + ["int"])
        values = ", ".join(f"'{a}'" if isinstance(a, str) else str(a) for a in args)
        async with con.transaction():
            await con.execute("SET LOCAL plan_cache_mode = force_generic_plan")
            await con.execute(f"PREPARE activity_list ({types}) AS {sql}")
            rows = await con.fetch(f"EXPLAIN EXECUTE activity_list ({values})")
            await con.execute("DEALLOCATE activity_list")
        return "\n".join(r[0] for r in rows)


async def test_activity_lists_come_newest_first_and_every_filter_narrows(store):
    await store._pool.execute(_SEED_HEARTBEATS, 12)
    await store._pool.execute(_SEED_RUNS, 12)

    beats = await store.list_heartbeats(limit=5)
    assert [h["id"] for h in beats] == ["hb1", "hb2", "hb3", "hb4", "hb5"]
    assert [h["id"] for h in await store.list_heartbeats("rare")] == ["hb7"]
    assert [h["id"] for h in await store.list_heartbeats(subject="run:r9")] == ["hb9"]
    assert await store.list_heartbeats("rare", subject="run:r9") == []
    assert await store.list_heartbeats("nobody") == []

    runs = await store.list_runs(limit=5)
    assert [r["id"] for r in runs] == ["run1", "run2", "run3", "run4", "run5"]
    assert [r["id"] for r in await store.list_runs("rare")] == ["run7"]
    assert [r["id"] for r in await store.list_runs(status="waiting")] == ["run9"]
    assert await store.list_runs("rare", "waiting") == []
    assert len(await store.list_runs("nightly", "done", limit=100)) == 10


async def test_newest_activity_reads_the_started_at_index_instead_of_sorting_the_table(store):
    assert await store.schema_version() >= 6
    await store._pool.execute(_SEED_HEARTBEATS, 5000)
    await store._pool.execute(_SEED_RUNS, 5000)
    await store._pool.execute("ANALYZE agent_hub_heartbeats")
    await store._pool.execute("ANALYZE agent_hub_runs")

    # what the Agents page asks for every 15 s: the newest 100, no filter.
    # It holds on a first execution and on the plan a connection caches.
    for cached in (False, True):
        plan = await _plan(store, heartbeat_list_sql(None, None, 100), cached)
        assert "agent_hub_heartbeats_started" in plan and "Sort" not in plan, plan
        plan = await _plan(store, run_list_sql(None, None, 100), cached)
        assert "agent_hub_runs_started" in plan and "Sort" not in plan, plan


async def test_a_lookup_by_subject_reads_the_subject_index_on_a_cached_plan_too(store):
    await store._pool.execute(_SEED_HEARTBEATS, 5000)
    await store._pool.execute("ANALYZE agent_hub_heartbeats")

    # a filter that is not set is not in the statement. Written as
    # ($1 IS NULL OR subject=$1) the cached plan read every row for the run
    # report's verdicts (measured 2026-12-26, see the README).
    sql, args = heartbeat_list_sql(None, "run:r9", 100)
    assert "IS NULL" not in sql and args == ["run:r9", 100]
    for cached in (False, True):
        plan = await _plan(store, (sql, args), cached)
        assert "agent_hub_heartbeats_subject" in plan and "Seq Scan" not in plan, plan
    plan = await _plan(store, heartbeat_list_sql("observer", "run:r9", 100), cached=True)
    assert "agent_hub_heartbeats_subject" in plan, plan


async def test_a_rare_agent_workflow_or_status_reads_its_own_index_on_a_first_execution(store):
    await store._pool.execute(_SEED_HEARTBEATS, 5000)
    await store._pool.execute(_SEED_RUNS, 5000)
    await store._pool.execute("ANALYZE agent_hub_heartbeats")
    await store._pool.execute("ANALYZE agent_hub_runs")

    # Known cost, not asserted here: on a cached plan these three walk the
    # started_at index and filter, because the plan is built for an average
    # agent, workflow or status (README, "Activity lists").
    plan = await _plan(store, heartbeat_list_sql("rare", None, 100))
    assert "agent_hub_heartbeats_agent_started" in plan and "Seq Scan" not in plan, plan
    plan = await _plan(store, run_list_sql("rare", None, 100))
    assert "agent_hub_runs_workflow_started" in plan and "Seq Scan" not in plan, plan
    plan = await _plan(store, run_list_sql(None, "waiting", 100))
    assert "agent_hub_runs_active" in plan and "Seq Scan" not in plan, plan
