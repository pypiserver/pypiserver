from io import BytesIO
from pathlib import Path
import threading

import pytest

from pypiserver.backend import SimpleFileBackend, listdir, write_file
from tests.doubles import Namespace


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


def test_add_package_no_overwrite_allows_only_one_concurrent_writer(tmp_path):
    cfg = Namespace(roots=[str(tmp_path)], hash_algo=None, overwrite=False)
    backend = SimpleFileBackend(cfg)  # type: ignore[arg-type]
    barrier = threading.Barrier(2)
    payloads = [b"first-payload-bytes", b"second-payload-bytes"]
    outcomes = []
    lock = threading.Lock()

    def upload(data: bytes):
        barrier.wait()
        try:
            backend.add_package("demo-1.0.tar.gz", BytesIO(data))
            result = ("ok", data)
        except FileExistsError:
            result = ("exists", data)
        with lock:
            outcomes.append(result)

    t1 = threading.Thread(target=upload, args=(payloads[0],))
    t2 = threading.Thread(target=upload, args=(payloads[1],))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    winners = [data for status, data in outcomes if status == "ok"]
    conflicts = [data for status, data in outcomes if status == "exists"]
    assert len(winners) == 1
    assert len(conflicts) == 1
    assert (tmp_path / "demo-1.0.tar.gz").read_bytes() == winners[0]


def test_write_file_no_overwrite_removes_partial_file_on_error(tmp_path):
    target = tmp_path / "broken-1.0.tar.gz"

    class FailingStream:
        def tell(self):
            return 0

        def seek(self, _offset):
            return 0

        def read(self, _size=-1):
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        write_file(FailingStream(), target, overwrite=False)  # type: ignore[arg-type]

    assert not target.exists()


def test_write_file_overwrite_replaces_existing_file(tmp_path):
    target = tmp_path / "demo-1.0.tar.gz"
    target.write_bytes(b"old")
    write_file(BytesIO(b"new"), target, overwrite=True)
    assert target.read_bytes() == b"new"
