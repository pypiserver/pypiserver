import errno
import io
import os
import stat
import threading
from pathlib import Path

import pytest

from pypiserver.backend import listdir, write_file


def create_path(root: Path, path: Path):
    if path.is_absolute():
        raise ValueError(
            "Only test using relative paths"
            " to prevent leaking outside test environment"
        )
    fullpath = root / path
    if not fullpath.parent.exists():
        fullpath.parent.mkdir(parents=True)
    fullpath.touch()


valid_paths = ["direct-in-root.zip", "some/nested/pkg.zip"]


@pytest.mark.parametrize("path_name", valid_paths)
def test_listdir_generates_pkgfile_for_valid_package(tmp_path, path_name):
    path = Path(path_name)
    create_path(tmp_path, path)
    assert len(list(listdir(tmp_path))) == 1


invalid_paths = [
    ".hidden-pkg.zip",
    ".hidden/dir/pkg.zip",
    "in/between/.hidden/pkg.zip",
    "invalid-wheel.whl",
]


@pytest.mark.parametrize("path_name", invalid_paths)
def test_listdir_doesnt_generate_pkgfile_for_invalid_file(tmp_path, path_name):
    path = Path(path_name)
    create_path(tmp_path, path)
    assert not list(listdir(tmp_path))


def test_write_file_no_overwrite_preserves_existing(tmp_path):
    dest = tmp_path / "pkg-1.0.tar.gz"
    dest.write_bytes(b"first-upload")

    with pytest.raises(FileExistsError):
        write_file(io.BytesIO(b"second-upload"), dest, overwrite=False)

    assert dest.read_bytes() == b"first-upload"
    assert [p.name for p in tmp_path.iterdir()] == ["pkg-1.0.tar.gz"]


def test_write_file_overwrite_replaces_existing(tmp_path):
    dest = tmp_path / "pkg-1.0.tar.gz"
    dest.write_bytes(b"first-upload")

    write_file(io.BytesIO(b"second-upload"), dest, overwrite=True)

    assert dest.read_bytes() == b"second-upload"


def test_write_file_no_overwrite_concurrent_race(tmp_path):
    dest = tmp_path / "pkg-1.0.tar.gz"
    barrier = threading.Barrier(2)
    payloads = [b"upload-A" * 1024, b"upload-B" * 1024]
    outcomes: list[str] = []
    lock = threading.Lock()

    def worker(payload: bytes) -> None:
        stream = io.BytesIO(payload)
        barrier.wait()
        try:
            write_file(stream, dest, overwrite=False)
            result = "ok"
        except FileExistsError:
            result = "exists"
        with lock:
            outcomes.append(result)

    threads = [
        threading.Thread(target=worker, args=(payload,)) for payload in payloads
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(outcomes) == ["exists", "ok"]
    assert dest.read_bytes() in payloads
    assert [p.name for p in tmp_path.iterdir()] == ["pkg-1.0.tar.gz"]


def test_write_file_no_overwrite_fallback_when_hardlink_unsupported(
    tmp_path, monkeypatch
):
    dest = tmp_path / "pkg-1.0.tar.gz"

    def unsupported_link(_src, _dst):
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(os, "link", unsupported_link)

    write_file(io.BytesIO(b"first-upload"), dest, overwrite=False)
    assert dest.read_bytes() == b"first-upload"

    with pytest.raises(FileExistsError):
        write_file(io.BytesIO(b"second-upload"), dest, overwrite=False)

    assert dest.read_bytes() == b"first-upload"
    assert [p.name for p in tmp_path.iterdir()] == ["pkg-1.0.tar.gz"]


def test_write_file_no_overwrite_matches_default_file_mode(tmp_path):
    overwrite_dest = tmp_path / "pkg_overwrite-1.0.tar.gz"
    exclusive_dest = tmp_path / "pkg_exclusive-1.0.tar.gz"

    write_file(io.BytesIO(b"a"), overwrite_dest, overwrite=True)
    write_file(io.BytesIO(b"b"), exclusive_dest, overwrite=False)

    assert stat.S_IMODE(exclusive_dest.stat().st_mode) == stat.S_IMODE(
        overwrite_dest.stat().st_mode
    )


def test_write_file_no_overwrite_long_filename(tmp_path):
    long_name = f"{'a' * 235}-1.0.tar.gz"
    assert len(long_name) == 246
    dest = tmp_path / long_name

    write_file(io.BytesIO(b"payload"), dest, overwrite=False)
    assert dest.read_bytes() == b"payload"
    assert [p.name for p in tmp_path.iterdir()] == [long_name]
