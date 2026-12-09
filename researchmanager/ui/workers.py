"""Background job hub: bounded pools, cancellation, stale-result rejection, exclusive keys.

* Workers receive plain data. They never touch the session SQLite connection.
* Every job records the session ``epoch`` at submit time. Results arriving after the epoch changed
  (workspace closed/switched) or after cancel/abandon are dropped (``on_stale`` lets callers clean up,
  e.g. close a session that opened too late).
* ``exclusive_key`` prevents overlapping operations on the same resource (destructive jobs).
* An abandoned job keeps running in its thread, but its result is discarded; destructive operations must be
  journaled (Phase 3) because abandoning does not stop them.
* Thread affinity: Qt objects are created and destroyed on the GUI thread only. The hub owns ONE long-lived
  signal object (job ids travel in the payload); a per-job QObject would be destroyed wherever its last Python
  reference happened to drop (a pool thread, via the auto-deleted runnable), which crashes Qt.
"""

from __future__ import annotations

import itertools
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from researchmanager.errors import Cancelled

log = logging.getLogger(__name__)

POOL_LIMITS = {"io": 2, "work": 2, "db_bg": 1}


class CancelToken:
    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def __call__(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise Cancelled()


class _Signals(QObject):
    done = Signal(int, object)
    failed = Signal(int, object)
    progress = Signal(int, int, int)


class JobContext:
    """Passed to the worker function: cancellation token and throttled progress reporting."""

    def __init__(self, job_id: int, token: CancelToken, signals: _Signals) -> None:
        self.cancel = token
        self._id = job_id
        self._signals = signals
        self._last = 0.0

    def progress(self, done: int, total: int) -> None:
        now = time.monotonic()
        if done >= total or now - self._last >= 0.1:
            self._last = now
            self._signals.progress.emit(self._id, done, total)


@dataclass
class Job:
    id: int
    epoch: int
    token: CancelToken
    key: str | None
    on_done: Callable[[object], None] | None
    on_error: Callable[[BaseException], None] | None
    on_progress: Callable[[int, int], None] | None
    on_stale: Callable[[object], None] | None
    abandoned: bool = False
    finished: bool = False
    pool_name: str = "io"
    extra: dict = field(default_factory=dict)

    def cancel(self) -> None:
        self.token.cancel()

    def abandon(self) -> None:
        """Stop waiting: the result (if any) is discarded. Does not stop the thread."""
        self.abandoned = True
        self.token.cancel()


class _Runnable(QRunnable):
    def __init__(self, fn: Callable[[JobContext], object], ctx: JobContext, signals: _Signals, job_id: int) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._fn, self._ctx, self._signals, self._id = fn, ctx, signals, job_id

    def run(self) -> None:  # runs in a pool thread
        try:
            result = self._fn(self._ctx)
        except BaseException as exc:  # noqa: BLE001 - delivered to the GUI thread
            self._signals.failed.emit(self._id, exc)
        else:
            self._signals.done.emit(self._id, result)


class WorkerHub(QObject):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.pools: dict[str, QThreadPool] = {}
        for name, limit in POOL_LIMITS.items():
            pool = QThreadPool(self)
            pool.setMaxThreadCount(limit)
            self.pools[name] = pool
        self._ids = itertools.count(1)
        self._jobs: dict[int, Job] = {}
        self.epoch = 0
        # Created on the GUI thread, parented to the hub: emits from pool threads are queued to this thread and
        # the object is never destroyed anywhere else.
        self._signals = _Signals(self)
        self._signals.done.connect(self._handle_done)
        self._signals.failed.connect(self._handle_failed)
        self._signals.progress.connect(self._handle_progress)

    # ------------------------------------------------------------------ session epochs
    def bump_epoch(self) -> int:
        """Called when a workspace is opened or closed: older results become stale."""
        self.epoch += 1
        for job in list(self._jobs.values()):
            job.token.cancel()
        return self.epoch

    @property
    def active_count(self) -> int:
        return len(self._jobs)

    def is_busy(self, key: str) -> bool:
        return any(j.key == key and not j.finished for j in self._jobs.values())

    # ------------------------------------------------------------------ submit
    def submit(
        self,
        fn: Callable[[JobContext], object],
        *,
        pool: str = "io",
        on_done: Callable[[object], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
        on_progress: Callable[[int, int], None] | None = None,
        on_stale: Callable[[object], None] | None = None,
        key: str | None = None,
    ) -> Job | None:
        """Queue *fn(ctx)*. Returns None (and does nothing) if a job with the same *key* is active."""
        if key is not None and self.is_busy(key):
            return None
        job_id = next(self._ids)
        token = CancelToken()
        job = Job(
            id=job_id, epoch=self.epoch, token=token, key=key, on_done=on_done, on_error=on_error,
            on_progress=on_progress, on_stale=on_stale, pool_name=pool,
        )
        self._jobs[job_id] = job
        self.pools[pool].start(_Runnable(fn, JobContext(job_id, token, self._signals), self._signals, job_id))
        return job

    # ------------------------------------------------------------------ GUI-thread delivery
    def _is_stale(self, job: Job) -> bool:
        return job.abandoned or job.epoch != self.epoch

    @Slot(int, object)
    def _handle_done(self, job_id: int, result: object) -> None:
        job = self._jobs.pop(job_id, None)
        if job is None:
            return
        job.finished = True
        if self._is_stale(job):
            if job.on_stale is not None:
                self._safe(job.on_stale, result)
            return
        if job.on_done is not None:
            self._safe(job.on_done, result)

    @Slot(int, object)
    def _handle_failed(self, job_id: int, exc: object) -> None:
        job = self._jobs.pop(job_id, None)
        if job is None:
            return
        job.finished = True
        if self._is_stale(job):
            return
        if job.on_error is not None:
            self._safe(job.on_error, exc)
        else:
            log.error("unhandled job failure: %r", exc)

    @Slot(int, int, int)
    def _handle_progress(self, job_id: int, done: int, total: int) -> None:
        job = self._jobs.get(job_id)
        if job is None or self._is_stale(job) or job.on_progress is None:
            return
        self._safe(job.on_progress, done, total)

    @staticmethod
    def _safe(callback: Callable, *args: object) -> None:
        try:
            callback(*args)
        except Exception:  # noqa: BLE001
            log.exception("job callback failed")

    # ------------------------------------------------------------------ shutdown
    def shutdown(self, timeout_ms: int = 3000) -> bool:
        """Cancel everything and wait (bounded). Returns False if threads are still stuck."""
        for job in list(self._jobs.values()):
            job.token.cancel()
        deadline = time.monotonic() + timeout_ms / 1000
        for pool in self.pools.values():
            remaining = max(0, int((deadline - time.monotonic()) * 1000))
            if not pool.waitForDone(remaining):
                return False
        return True
