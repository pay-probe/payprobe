"""File-backed orchestrator stores must be on the data volume in every compose
file (ADR-0021 phase 0 item 5).

`SignoffStore` and `ScheduleStore` keep their data in memory unless
`SIGNOFFS_FILE` / `SCHEDULES_FILE` is set. A compose file that mounts `/data`
into the orchestrator and leaves one unset loses sign-offs and schedules when
the container is created again. A default path in code would not help: the
compose files default to `PAYPROBE_ENV: dev`.

The files are read as text on purpose: the orchestrator's test dependencies do
not include a YAML parser.
"""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
COMPOSE_FILES = sorted(
    list((REPO / "infra" / "docker").glob("docker-compose*.yml"))
    + list((REPO / "deploy").glob("docker-compose*.yml"))
)
REQUIRED = (
    "RUN_DB", "SIMULATORS_FILE", "ORCH_RUNTIME_FILE", "SIGNOFFS_FILE", "SCHEDULES_FILE",
    "SECURITY_DB",  # ADR-0021 Decision 21: records and the audit chain
)


def _service_block(text: str, name: str) -> str | None:
    """The lines of one service: from `  <name>:` to the next key at that indent."""
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.rstrip() == f"  {name}:"), None)
    if start is None:
        return None
    block = []
    for ln in lines[start + 1 :]:
        if ln.strip() and not ln.startswith("   ") and not ln.lstrip().startswith("#"):
            break
        block.append(ln)
    return "\n".join(block)


def _orchestrators_with_data_volume() -> list[tuple[str, str]]:
    found = []
    for path in COMPOSE_FILES:
        block = _service_block(path.read_text(), "orchestrator")
        if block and re.search(r"^\s*-\s*\S+:/data\s*$", block, re.M):
            found.append((str(path.relative_to(REPO)), block))
    return found


def test_the_compose_files_are_found():
    names = [name for name, _ in _orchestrators_with_data_volume()]
    assert "infra/docker/docker-compose.yml" in names
    assert "deploy/docker-compose.yml" in names
    assert len(names) >= 4, names


@pytest.mark.parametrize("variable", REQUIRED)
def test_every_orchestrator_with_a_data_volume_persists_its_stores(variable):
    missing = [
        name
        for name, block in _orchestrators_with_data_volume()
        if not re.search(rf"^\s*{variable}:\s*/data/\S+", block, re.M)
    ]
    assert not missing, f"{variable} is not set to a /data path in: {missing}"
