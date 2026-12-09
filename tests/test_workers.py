"""WorkerHub: stale-result rejection, cancellation, exclusive keys, bounded pools, responsiveness."""

from __future__ import annotations

import threading
import time

import pytest

from researchmanager.errors import Cancelled
from researchmanager.ui.workers import WorkerHub


@pytest.fixture
def hub(rtl_app):
    h = WorkerHub()
    yield h
    h.shutdown(2000)


def wait_for(qtbot, cond, timeout=3000):
    qtbot.waitUntil(lambda: bool(cond()), timeout=timeout)


def test_result_is_delivered_on_the_gui_thread(qtbot, hub):
    got = {}
    main_thread = threading.get_ident()
    hub.submit(lambda ctx: threading.get_ident(), on_done=lambda v: got.update(worker=v, receiver=threading.get_ident()))
    wait_for(qtbot, lambda: "worker" in got)
    assert got["worker"] != main_thread and got["receiver"] == main_thread


def test_errors_are_delivered_not_raised(qtbot, hub):
    got = {}

    def boom(ctx):
        raise ValueError("bad")

    hub.submit(boom, on_error=lambda e: got.update(err=e))
    wait_for(qtbot, lambda: "err" in got)
    assert isinstance(got["err"], ValueError)


def test_result_after_epoch_change_is_stale_and_cleaned_up(qtbot, hub):
    release = threading.Event()
    got = {"done": [], "stale": []}
    hub.submit(
        lambda ctx: (release.wait(2), "late result")[1],
        on_done=lambda v: got["done"].append(v),
        on_stale=lambda v: got["stale"].append(v),
    )
    hub.bump_epoch()  # workspace closed/switched while the job runs
    release.set()
    wait_for(qtbot, lambda: got["stale"])
    assert got["done"] == [] and got["stale"] == ["late result"]


def test_abandoned_job_result_is_discarded(qtbot, hub):
    release = threading.Event()
    got = {"done": [], "stale": []}
    job = hub.submit(lambda ctx: (release.wait(2), 1)[1], on_done=got["done"].append, on_stale=got["stale"].append)
    job.abandon()
    release.set()
    wait_for(qtbot, lambda: got["stale"])
    assert got["done"] == []


def test_cancel_token_is_visible_to_the_worker(qtbot, hub):
    got = {}

    def work(ctx):
        for _ in range(200):
            ctx.cancel.raise_if_cancelled()
            time.sleep(0.01)
        return "finished"

    job = hub.submit(work, on_error=lambda e: got.update(err=e), on_done=lambda v: got.update(done=v))
    time.sleep(0.05)
    job.cancel()
    wait_for(qtbot, lambda: got)
    assert isinstance(got.get("err"), Cancelled) and "done" not in got


def test_exclusive_key_prevents_overlapping_jobs(qtbot, hub):
    release = threading.Event()
    first = hub.submit(lambda ctx: release.wait(2), key="root:C")
    assert first is not None and hub.is_busy("root:C")
    assert hub.submit(lambda ctx: None, key="root:C") is None
    other = hub.submit(lambda ctx: "ok", key="root:D")
    assert other is not None
    release.set()
    wait_for(qtbot, lambda: not hub.is_busy("root:C"))
    assert hub.submit(lambda ctx: None, key="root:C") is not None


def test_stalled_job_does_not_block_other_pools_or_the_gui(qtbot, hub):
    stall = threading.Event()
    got = {}
    for _ in range(2):  # fill the io pool (2 threads) with stalled operations
        hub.submit(lambda ctx: stall.wait(5), pool="io")
    started = time.monotonic()
    hub.submit(lambda ctx: "export done", pool="work", on_done=lambda v: got.update(v=v))
    wait_for(qtbot, lambda: "v" in got, 1500)
    assert time.monotonic() - started < 1.5
    stall.set()


def test_progress_is_throttled_and_final_value_always_delivered(qtbot, hub):
    seen = []

    def work(ctx):
        for i in range(1, 2001):
            ctx.progress(i, 2000)
        return True

    hub.submit(work, on_progress=lambda d, t: seen.append((d, t)), on_done=lambda v: seen.append("done"))
    wait_for(qtbot, lambda: "done" in seen)
    updates = [s for s in seen if s != "done"]
    assert len(updates) < 200 and updates[-1] == (2000, 2000)


def test_shutdown_reports_stuck_threads_without_hanging(qtbot, hub):
    release = threading.Event()
    hub.submit(lambda ctx: release.wait(10), pool="io")
    started = time.monotonic()
    assert hub.shutdown(timeout_ms=300) is False
    assert time.monotonic() - started < 2
    release.set()


def test_pools_are_bounded(hub):
    assert {name: p.maxThreadCount() for name, p in hub.pools.items()} == {"io": 2, "work": 2, "db_bg": 1}


# --------------------------------------------------------------------------- Qt thread affinity regressions


def test_hub_owns_a_single_long_lived_signal_object(qtbot, hub):
    """A per-job QObject used to be destroyed on a pool thread (last reference dropped by the auto-deleted
    runnable), crashing Qt. Job ids travel in the payload instead, so no QObject is created per job."""
    from researchmanager.ui.workers import _Signals

    done = []
    for _ in range(50):
        hub.submit(lambda ctx: 1, on_done=done.append)
    wait_for(qtbot, lambda: len(done) == 50)
    assert len(hub.findChildren(_Signals)) == 1


def test_cyclic_gc_runs_on_the_gui_thread_only(rtl_app):
    import gc

    from researchmanager.ui.app import GC_INTERVAL_MS

    assert not gc.isenabled()  # automatic collection could run (and finalize Qt objects) inside a pool thread
    timer = rtl_app.property("rm_gc_timer")
    assert timer is not None and timer.isActive() and timer.interval() == GC_INTERVAL_MS


def test_many_jobs_with_cyclic_garbage_and_automatic_gc_forced_on(qtbot, hub):
    """Stress: automatic GC enabled with a tiny threshold so collections happen constantly inside pool threads,
    while jobs create Qt-free cyclic garbage. The hub itself must survive (a crash would kill the process)."""
    import gc

    class Node:
        def __init__(self):
            self.me = self

    was_enabled, thresholds = gc.isenabled(), gc.get_threshold()
    done: list[int] = []
    gc.set_threshold(5, 1, 1)
    gc.enable()
    try:
        def work(ctx):
            for _ in range(200):
                Node()
            return 1

        for _ in range(300):
            hub.submit(work, pool="work", on_done=done.append)
        wait_for(qtbot, lambda: len(done) == 300, timeout=20000)
    finally:
        gc.set_threshold(*thresholds)
        if not was_enabled:
            gc.disable()
