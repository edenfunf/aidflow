"""Give decoded-image memory back to the operating system.

glibc serves a large allocation with its own memory mapping and returns it on
free — until the first such free, after which it raises that threshold (up to
32 MiB) and keeps later blocks inside one arena per thread. Every worker thread
that has ever decoded a photo can then hold on to up to 200 MiB, so resident
memory grows with the number of threads instead of with the work in progress.

A threshold that is set explicitly stays fixed. The container image sets it
through the environment (apps/api/Dockerfile); this call covers every other way
of starting the API. Elsewhere than on glibc there is nothing to do.
"""
from __future__ import annotations

import ctypes
import logging

logger = logging.getLogger("aidflow")

_M_TRIM_THRESHOLD = -1
_M_MMAP_THRESHOLD = -3
THRESHOLD_BYTES = 1024 * 1024


def keep_large_blocks_out_of_arenas() -> bool:
    """True when the allocator accepted the fixed thresholds."""
    try:
        mallopt = ctypes.CDLL(None).mallopt
    except (OSError, AttributeError, TypeError):
        logger.info("memory: this C library has no mallopt; allocator defaults stay in place")
        return False
    mallopt.argtypes = (ctypes.c_int, ctypes.c_int)
    mallopt.restype = ctypes.c_int
    return bool(mallopt(_M_MMAP_THRESHOLD, THRESHOLD_BYTES)) and bool(mallopt(_M_TRIM_THRESHOLD, THRESHOLD_BYTES))
