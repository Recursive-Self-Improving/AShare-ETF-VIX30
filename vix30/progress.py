"""Time-based progress for the updater, including waits inside blocking downloads."""
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event, Lock, Thread, TIMEOUT_MAX
from time import monotonic

DEFAULT_INTERVAL = 30
# The updater opts in for each stage. Other callers of the same fetchers stay quiet.
_active = ContextVar('vix30_progress', default=None)


def detail(message, *, periodic_only=False):
    """Keep the latest operation for the next tick without printing every record."""
    progress = _active.get()
    if progress is not None:
        progress.current = message
        if progress.verbose and not periodic_only:
            progress.log(f'{progress.name} {message}')


def summary(message, verbose_suffix=''):
    """Keep the result until the stage succeeds and its heartbeat has stopped."""
    progress = _active.get()
    if progress is None:
        print(message + verbose_suffix, flush=True)
    else:
        progress.summary = message + (verbose_suffix if progress.verbose else '')


class Progress:
    def __init__(self, interval=DEFAULT_INTERVAL, verbose=False):
        if interval < 0:
            raise ValueError('--progress-interval 不能为负数')
        if interval > TIMEOUT_MAX:
            raise ValueError('--progress-interval 超过系统允许的等待时间')
        self.interval = interval
        self.verbose = verbose
        self.started = monotonic()
        self._output = Lock()

    def log(self, message, *, file=None):
        with self._output:
            minutes, seconds = divmod(int(monotonic() - self.started), 60)
            print(f'[{minutes:02d}:{seconds:02d}] {message}', file=file, flush=True)

    @contextmanager
    def stage(self, name, message):
        self.name, self.current, self.summary = name, message, None
        self.log(f'{name} {message}')
        started = monotonic()
        stopped = Event()

        def heartbeat():
            while not stopped.wait(self.interval):
                self.log(f'{name} {self.current}（本阶段已用 {monotonic() - started:.0f} 秒）')

        if self.interval:
            worker = Thread(target=heartbeat, daemon=True)
            worker.start()
        token = _active.set(self)
        try:
            yield
        finally:
            _active.reset(token)
            if self.interval:
                stopped.set()
                worker.join()
        if self.summary:
            self.log(f'{self.summary}（耗时 {monotonic() - started:.1f} 秒）')
