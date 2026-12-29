from __future__ import annotations

import threading
from pathlib import Path

import pytest
from pydantic import ValidationError

from colony.schemas import Message, Result, Role, TaskSpec, TaskStatus
from colony.store import Store


def spec(role: Role = Role.EXECUTOR, **kw: object) -> TaskSpec:
    return TaskSpec(role=role, title="t", instructions="do it", **kw)  # type: ignore[arg-type]


def test_claim_respects_priority_then_fifo(store: Store, clock) -> None:
    a = store.enqueue(spec(priority=5))
    clock.advance(1)
    b = store.enqueue(spec(priority=1))
    clock.advance(1)
    c = store.enqueue(spec(priority=5))
    order = [store.claim(Role.EXECUTOR, "w").id for _ in range(3)]  # type: ignore[union-attr]
    assert order == [b, a, c]
    assert store.claim(Role.EXECUTOR, "w") is None


def test_claim_only_matching_role(store: Store) -> None:
    store.enqueue(spec(Role.TESTER))
    assert store.claim(Role.EXECUTOR, "w") is None
    assert store.claim(Role.TESTER, "w") is not None


def test_complete_requires_lease_owner(store: Store) -> None:
    tid = store.enqueue(spec())
    store.claim(Role.EXECUTOR, "w1")
    assert not store.complete(tid, "w2", Result(task_id=tid, ok=True))
    assert store.complete(tid, "w1", Result(task_id=tid, ok=True, output="hi"))
    rec = store.get(tid)
    assert rec and rec.status is TaskStatus.DONE and rec.result and rec.result.output == "hi"


def test_fail_retries_then_dies(store: Store) -> None:
    tid = store.enqueue(spec(max_attempts=2))
    store.claim(Role.EXECUTOR, "w")
    assert store.fail(tid, "w", "boom") is TaskStatus.QUEUED
    store.claim(Role.EXECUTOR, "w")
    assert store.fail(tid, "w", "boom") is TaskStatus.DEAD
    assert store.claim(Role.EXECUTOR, "w") is None
    assert store.counts()["dead"] == 1


def test_expired_lease_is_requeued(store: Store, clock) -> None:
    tid = store.enqueue(spec(timeout_s=10))
    store.claim(Role.EXECUTOR, "w")
    clock.advance(5)
    assert store.heartbeat(tid, "w")
    clock.advance(9)
    assert store.requeue_expired() == []
    clock.advance(2)
    assert store.expired_running() == 1
    assert store.requeue_expired() == [(tid, TaskStatus.QUEUED)]
    # the old worker lost its lease and can no longer finish the task
    assert not store.heartbeat(tid, "w")
    assert not store.complete(tid, "w", Result(task_id=tid, ok=True))


def test_concurrent_claims_never_duplicate(tmp_path: Path) -> None:
    db = tmp_path / "q.db"
    setup = Store(db)
    ids = {setup.enqueue(spec()) for _ in range(60)}
    claimed: list[str] = []
    lock = threading.Lock()

    def worker(n: int) -> None:
        s = Store(db)  # separate connection, like a separate process
        while (t := s.claim(Role.EXECUTOR, f"w{n}")) is not None:
            with lock:
                claimed.append(t.id)
        s.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    setup.close()
    assert len(claimed) == len(set(claimed)) == 60
    assert set(claimed) == ids


def test_messages_inbox(store: Store, clock) -> None:
    store.post(Message(kind="question", sender=Role.TESTER, recipient=Role.MANAGER, body={"q": 1}))
    store.post(Message(kind="note", sender=Role.TESTER, recipient=Role.EXECUTOR))
    inbox = store.inbox(Role.MANAGER)
    assert [m.body for m in inbox] == [{"q": 1}]
    assert store.inbox(Role.MANAGER, since=inbox[-1].created_at) == []


def test_spec_limits() -> None:
    with pytest.raises(ValidationError):
        TaskSpec(role=Role.EXECUTOR, title="t", instructions="x" * 8001)
    with pytest.raises(ValidationError):
        TaskSpec(role=Role.EXECUTOR, title="t", instructions="x", priority=10)


def test_children_lists_subtasks_in_order(store: Store) -> None:
    parent = store.enqueue(spec(Role.MANAGER))
    a = store.enqueue(spec(Role.EXECUTOR, parent_id=parent))
    b = store.enqueue(spec(Role.TESTER, parent_id=parent))
    store.enqueue(spec(Role.EXECUTOR))
    assert [r.id for r in store.children(parent)] == [a, b]
    assert store.children("nope") == []
