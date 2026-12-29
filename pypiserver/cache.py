from __future__ import annotations

#
# The cache implementation is only used when the watchdog package
# is installed
#
import os
import threading
import typing as t
from os.path import dirname, realpath
from pathlib import Path

try:
    from watchdog.observers import Observer
    from watchdog.observers.api import BaseObserver
    from watchdog.observers.polling import PollingEmitter

    ENABLE_CACHING = True

except ImportError:
    ENABLE_CACHING = False

if t.TYPE_CHECKING:
    from watchdog.events import FileSystemEvent, FileSystemEventHandler
    from watchdog.observers.api import EventQueue, ObservedWatch

    from pypiserver.core import PkgFile


class CacheManager:
    """
    A naive cache implementation for listdir and digest_file

    The listdir_cache is just a giant list of PkgFile objects, and
    for simplicity it is invalidated anytime a modification occurs
    within the directory it represents. If we were smarter about
    the way that the listdir data structure were created/stored,
    then we could do more granular invalidation. In practice, this
    is good enough for now.

    The digest_cache exists on a per-file basis, because computing
    hashes on large files can get expensive, and it's very easy to
    invalidate specific filenames.
    """

    def __init__(self, follow_links: bool = False):
        if not ENABLE_CACHING:
            raise RuntimeError(
                "Please install the extra cache requirements by running 'pip "
                "install pypiserver[cache]' to use the CachingFileBackend"
            )

        self.follow_links = follow_links
        if follow_links:
            self.observer = BaseObserver(_polling_emitter)  # type: ignore[arg-type]
        else:
            self.observer = Observer()

        # Cache for listdir output
        self.listdir_cache: dict[str, list[PkgFile]] = {}

        # Cache for hashes: two-level dictionary
        # -> key: hash_algo, value: dict
        #    -> key: file path, value: hash
        # We assume that the hash_algo value will never be erased
        self.digest_cache: dict[str, dict[str, str]] = {}

        self.observer.start()

        # Directories being watched
        self.watched: set[str] = set()

        self.watch_lock = threading.Lock()
        self.digest_lock = threading.Lock()
        self.listdir_lock = threading.Lock()

    def listdir(
        self,
        root: t.Union[Path, str],
        impl_fn: t.Callable[[Path], t.Iterable["PkgFile"]],
    ) -> t.Iterable["PkgFile"]:
        root = str(root)
        with self.listdir_lock:
            try:
                return self.listdir_cache[root]
            except KeyError:
                # check to see if we're watching
                with self.watch_lock:
                    if root not in self.watched:
                        self._watch(root)

                v = list(impl_fn(Path(root)))
                self.listdir_cache[root] = v
                return v

    def digest_file(
        self, fpath: str, hash_algo: str, impl_fn: t.Callable[[str, str], str]
    ) -> str:
        with self.digest_lock:
            try:
                cache = self.digest_cache[hash_algo]
            except KeyError:
                cache = self.digest_cache.setdefault(hash_algo, {})

            try:
                return cache[fpath]
            except KeyError:
                root = dirname(fpath)
                with self.watch_lock:
                    if root not in self.watched:
                        self._watch(root)

            # TODO: move this outside of the lock... but there's not a good
            #       way to do this without a race condition if the file
            #       gets modified
            v = impl_fn(fpath, hash_algo)
            cache[fpath] = v
            return v

    def _watch(self, root: str) -> None:
        handler = t.cast("FileSystemEventHandler", _EventHandler(self, root))
        self.observer.schedule(handler, root, recursive=True)
        self.watched.add(root)

    def invalidate_root_cache(self, root: t.Union[Path, str]) -> None:
        with self.listdir_lock:
            self.listdir_cache.pop(str(root), None)


def _polling_emitter(
    event_queue: EventQueue,
    watch: ObservedWatch,
    *,
    timeout: float,
    event_filter: list[type[FileSystemEvent]] | None = None,
) -> PollingEmitter:
    seen_dirs: set[str] = set()

    def scan(path: str | None) -> t.Iterator[os.DirEntry[str]]:
        if path == watch.path:
            seen_dirs.clear()
        target = realpath(path or os.curdir)
        if target in seen_dirs:
            return
        seen_dirs.add(target)
        with os.scandir(path) as entries:
            yield from entries

    return PollingEmitter(
        event_queue,
        watch,
        timeout=timeout,
        event_filter=event_filter,
        listdir=scan,
    )


class _EventHandler:
    def __init__(self, cache: CacheManager, root: str):
        self.cache = cache
        self.root = root

    def dispatch(self, event: FileSystemEvent) -> None:
        """Called by watchdog observer"""
        cache = self.cache

        if event.is_directory and (
            not cache.follow_links or event.event_type == "modified"
        ):
            return

        # Lazy: just invalidate the whole cache
        cache.invalidate_root_cache(self.root)

        # Digests are more expensive: invalidate specific paths
        paths = []

        paths.append(os.fsdecode(event.src_path))
        if event.event_type == "moved":
            paths.append(os.fsdecode(event.dest_path))

        with cache.digest_lock:
            for subcache in cache.digest_cache.values():
                if cache.follow_links:
                    subcache.clear()
                else:
                    for path in paths:
                        subcache.pop(path, None)
