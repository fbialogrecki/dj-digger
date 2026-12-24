"""Operation admission and settlement; execution remains with the caller."""

from dataclasses import dataclass, field
from threading import Event, RLock
from typing import Literal
from uuid import uuid4


class OperationBusy(RuntimeError):
    pass


@dataclass(eq=False)
class OperationHandle:
    name: str
    total: int | None = None
    cancel: Event = field(default_factory=Event)
    detail: str = ''
    animate: bool = True
    done: int = 0
    failed: int = 0
    id: str = field(default_factory=lambda: uuid4().hex)
    lane: Literal['main', 'scan', 'search', 'refresh'] = 'main'
    state: Literal['running', 'cancelling', 'finished'] = 'running'
    unit: str = 'items'
    cancellable: bool = True
    background: bool = False
    _lock: RLock = field(default_factory=RLock, repr=False)

    def report(self, stage, done=0, total=None, unit='tracks'):
        """Absolute counts for one stage, from any worker. Use only static stage keys."""
        with self._lock:
            if self.state != 'finished':
                self.detail, self.done, self.total, self.unit = stage, done, total, unit

    def files(self, done, total=None):
        self.report('', done, total, 'files')


def _counter(value):
    # Both QML and extension JavaScript use IEEE 754 numbers.
    return min(max(value, 0), 2**53 - 1) if type(value) is int else 0


class OperationCoordinator:
    """Independent slots; cancellation requests never release a slot."""

    def __init__(self):
        self._lock = RLock()
        self._slots: dict[str, OperationHandle] = {}
        self._accepting = True

    @property
    def visible(self) -> OperationHandle | None:
        with self._lock:
            # A scan nobody asked for must not hide a store search, nor take its Cancel.
            scan = self._slots.get('scan')
            order = ('main', 'search', 'scan', 'refresh') if scan and scan.background else ('main', 'scan', 'search', 'refresh')
            return next((self._slots[lane] for lane in order if lane in self._slots), None)

    def active(self, lane='main'):
        with self._lock:
            return self._slots.get(lane)

    def start(self, name, total=None, *, lane='main', cancel=None, detail='', animate=True, cancellable=True,
              background=False):
        with self._lock:
            if not self._accepting:
                raise OperationBusy('Application is closing')
            if lane in self._slots:
                raise OperationBusy(f'{self._slots[lane].name} is still running')
            handle = OperationHandle(name, total, cancel or Event(), detail, animate, lane=lane,
                                     cancellable=cancellable, background=background, _lock=self._lock)
            self._slots[lane] = handle
            return handle

    def snapshot(self, handle=None):
        """Detached presentation state. A just-finished handle can supply its final counts."""
        with self._lock:
            job = handle or self.visible
            if job is None:
                return dict(id='', name='', stage='', label='', done=0, total=0, unit='',
                            state='idle', busy=False, cancelled=False, cancellable=False)
            cancelled = job.cancel.is_set()
            state = 'cancelling' if cancelled and job.state == 'running' else job.state
            return dict(id=job.id, name=job.name, stage=job.detail, label=job.detail or job.name,
                        done=_counter(job.done), total=_counter(job.total), unit=job.unit,
                        state=state, busy=state != 'finished', cancelled=cancelled,
                        cancellable=job.cancellable and state == 'running')

    def current(self, handle: OperationHandle) -> bool:
        with self._lock:
            return self._slots.get(handle.lane) is handle

    def progress(self, handle, done=0, *, failed=0, detail=None):
        with self._lock:
            if not self.current(handle):
                return False
            handle.done += done
            handle.failed += failed
            if detail is not None:
                handle.detail = detail
            return True

    def cancel(self, handle):
        with self._lock:
            if not self.current(handle) or handle.cancel.is_set() or (self._accepting and not handle.cancellable):
                return False
            handle.state = 'cancelling'
            handle.cancel.set()
            return True

    def finish(self, handle):
        with self._lock:
            if not self.current(handle):
                return False
            handle.state = 'finished'
            del self._slots[handle.lane]
            return True

    def stop_accepting(self):
        with self._lock:
            self._accepting = False
            for handle in self._slots.values():
                self.cancel(handle)
