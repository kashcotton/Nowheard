from __future__ import annotations

import re
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Iterable, Iterator

from werkzeug.local import LocalProxy

MAIN = ""
NOBODY = "nobody"
_SPACE = re.compile(r"[0-9a-f]{16}")
_here: ContextVar[str] = ContextVar("nowheard_person")
_lock = threading.RLock()
_stores: list[dict[str, Any]] = []
_gone: set[str] = set()


class NotSignedIn(PermissionError):
    pass


def valid(space: str) -> bool:
    return space == MAIN or (space not in _gone and bool(_SPACE.fullmatch(space)))


def current() -> str:
    space = whoever()
    if space == NOBODY or space in _gone:
        raise NotSignedIn("No account is in use here.")
    return space


def whoever() -> str:
    return _here.get(MAIN if threading.current_thread() is threading.main_thread() else NOBODY)


def is_main() -> bool:
    return current() == MAIN


def switch(space: str) -> str:
    if space != NOBODY and not valid(space):
        raise NotSignedIn("That account doesn't exist.")
    before = whoever()
    _here.set(space)
    return before


@contextmanager
def acting_as(space: str) -> Iterator[None]:
    before = switch(space)
    try:
        yield
    finally:
        _here.set(before)


def bound(fn: Callable[..., Any]) -> Callable[..., Any]:
    space = current()

    def run(*args: Any, **kwargs: Any) -> Any:
        with acting_as(space):
            return fn(*args, **kwargs)

    return run


def thread(target: Callable[..., Any], name: str, args: tuple = ()) -> threading.Thread:
    return threading.Thread(target=bound(target), args=args, daemon=True, name=name)


class Turn:
    def __init__(self) -> None:
        self.stop = threading.Event()
        self.thread: Any = None

    def working(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def wait(self, timeout: float) -> None:
        thread = self.thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def start(self, target: Callable[..., Any], name: str, room: threading.Semaphore, args: tuple = ()) -> None:
        def run() -> None:
            got = False
            while not got and not self.stop.is_set():
                got = room.acquire(timeout=0.5)
            try:
                target(*args)
            finally:
                if got:
                    room.release()

        self.stop.clear()
        self.thread = thread(run, name)
        self.thread.start()


def stream(items: Iterable[Any]) -> Iterator[Any]:
    return _stream(current(), iter(items))


def _stream(space: str, walker: Iterator[Any]) -> Iterator[Any]:
    try:
        while True:
            with acting_as(space):
                try:
                    item = next(walker)
                except StopIteration:
                    return
            yield item
    except NotSignedIn:
        return
    finally:
        close = getattr(walker, "close", None)
        if close:
            try:
                with acting_as(space):
                    close()
            except NotSignedIn:
                pass


def each(make: Callable[[], Any]) -> Any:
    store: dict[str, Any] = {}
    with _lock:
        _stores.append(store)

    def mine() -> Any:
        space = current()
        try:
            return store[space]
        except KeyError:
            with _lock:
                if space not in store:
                    store[space] = make()
                return store[space]

    return LocalProxy(mine)


def forget(space: str) -> None:
    with _lock:
        _gone.add(space)
        for store in _stores:
            store.pop(space, None)

