"""Deterministic CI-only pytest sharding, without changing local test runs."""
from __future__ import annotations

import os
import sys

import pytest


class Shard:
    def __init__(self, index: int, count: int) -> None:
        self.index = index
        self.count = count

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(
        self, config: pytest.Config, items: list[pytest.Item],
    ) -> None:
        # Assign by sorted node ID, not filename. Large files such as
        # test_v3_make_contract.py are distributed across all workers.
        ordered = sorted(item.nodeid for item in items)
        if len(set(ordered)) != len(ordered):
            raise pytest.UsageError("Duplicate pytest node IDs in CI collection")
        if len(ordered) < self.count:
            raise pytest.UsageError("Too few tests for the requested CI shard count")
        selected_ids = set(ordered[self.index::self.count])
        selected = [item for item in items if item.nodeid in selected_ids]
        deselected = [item for item in items if item.nodeid not in selected_ids]
        if not selected:
            raise pytest.UsageError("Empty CI pytest shard")
        print(
            f"CI_PYTEST_SHARD: {self.index + 1}/{self.count}: "
            f"{len(selected)}/{len(ordered)} collected tests",
            flush=True,
        )
        config.hook.pytest_deselected(items=deselected)
        items[:] = selected


def main() -> int:
    try:
        index = int(os.environ["CI_PYTEST_SHARD"])
        count = int(os.environ["CI_PYTEST_SHARDS"])
    except (KeyError, ValueError) as exc:
        raise SystemExit("Invalid CI pytest shard settings") from exc
    if not 0 <= index < count:
        raise SystemExit("Invalid CI pytest shard index/count")
    return int(pytest.main(["tests/", "--durations=15"], plugins=[Shard(index, count)]))


if __name__ == "__main__":
    sys.exit(main())
