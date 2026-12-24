"""Stop button: lets another request stop the question or query that a request is running.

A route calls start(run_id); adapters wrap the driver call in stoppable(fn); cancel(run_id) calls fn.
The run is a context variable, so asyncio.to_thread carries it into the worker thread."""
import threading
import time
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar

from common.logger import get_logger
from domain.errors import ConnectionFailed

logger = get_logger(__name__)


class Cancelled(ConnectionFailed):
    """A ConnectionFailed, because the callers that retry a failed query never retry those."""

    def __init__(self):
        super().__init__("CANCELLED", "Stopped.")


class Run:
    def __init__(self):
        self.cancelled = False
        self.stop = None
        self.lock = threading.Lock()
        self.ended = threading.Event()  # nothing to stop right now


_runs: dict[str, Run] = {}
_early: deque[str] = deque(maxlen=20)
_current: ContextVar[Run | None] = ContextVar("run", default=None)


@contextmanager
def registered(run_id: str):
    """cancel(run_id) works while the block runs."""
    run = _runs[run_id] = Run()
    if run_id in _early:
        run.cancelled = True
    try:
        yield run
    finally:
        _runs.pop(run_id, None)


@contextmanager
def active(run: Run):
    """Work in this block, and in threads started from it, belongs to `run`."""
    token = _current.set(run)
    try:
        yield
    finally:
        _current.reset(token)


@contextmanager
def start(run_id: str | None):
    if not run_id:
        yield
        return
    with registered(run_id) as run, active(run):
        yield


def cancel(run_id: str) -> bool:
    """False when nothing runs under this id. The driver ignores a stop that arrives just before the server
    starts on the query, so it is repeated until the query has ended."""
    run = _runs.get(run_id)
    if not run:
        _early.append(run_id)  # its request may still be on the way
        return False
    run.cancelled = True
    for _ in range(20):
        with run.lock:
            if not run.stop:
                break
            try:
                run.stop()
            except Exception as e:  # the query may have just ended
                logger.info("cancel: %s", e)
        run.ended.wait(0.25)
    return True


def stop_all(seconds: float = 3) -> None:
    """The app is closing. Some servers go on with a query whose client is gone, so each is told to stop."""
    threads = [threading.Thread(target=cancel, args=(run_id,), daemon=True) for run_id in list(_runs)]
    for t in threads:
        t.start()
    end = time.monotonic() + seconds
    for t in threads:
        t.join(max(0, end - time.monotonic()))


def check() -> None:
    run = _current.get()
    if run and run.cancelled:
        raise Cancelled()


@contextmanager
def stoppable(stop):
    """Runs the block; cancel() calls `stop`, and whatever error that causes becomes Cancelled."""
    run = _current.get()
    if not run:
        yield
        return
    with run.lock:
        run.stop = stop
        run.ended.clear()
    try:
        check()
        yield
    except Exception as e:
        if run.cancelled:
            raise Cancelled() from e
        raise
    finally:
        with run.lock:
            run.stop = None
            run.ended.set()
    check()
