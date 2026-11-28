import ctypes
import os
import select
import struct
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class FileOpens:
    descriptor: int

    def wait(self, count: int) -> None:
        deadline = time.monotonic() + 10
        opens = 0
        event = struct.Struct('iIII')
        while opens < count:
            remaining = deadline - time.monotonic()
            assert remaining > 0 and select.select([self.descriptor], [], [], remaining)[0]
            raw = os.read(self.descriptor, 65536)
            offset = 0
            while offset < len(raw):
                _, mask, _, length = event.unpack_from(raw, offset)
                opens += bool(mask & 0x20)
                offset += event.size + length


@contextmanager
def watch_opens(path: Path) -> Iterator[FileOpens]:
    library = ctypes.CDLL(None, use_errno=True)
    initialize = library.inotify_init1
    initialize.argtypes = (ctypes.c_int,)
    initialize.restype = ctypes.c_int
    add_watch = library.inotify_add_watch
    add_watch.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32)
    add_watch.restype = ctypes.c_int
    descriptor = initialize(os.O_CLOEXEC | os.O_NONBLOCK)
    if descriptor < 0:
        raise OSError(ctypes.get_errno(), 'test observation initialization failed')
    try:
        if add_watch(descriptor, os.fsencode(path), 0x20 | 0x10) < 0:
            raise OSError(ctypes.get_errno(), 'test observation subscription failed')
        yield FileOpens(descriptor)
    finally:
        os.close(descriptor)
