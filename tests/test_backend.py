from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from pypiserver.backend import BackendProxy, SimpleFileBackend, listdir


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


def _make_simple_backend(root: Path) -> SimpleFileBackend:
    return SimpleFileBackend(SimpleNamespace(hash_algo=None, roots=[root]))  # type: ignore[arg-type]


def test_add_package_writes_valid_filename(tmp_path):
    root = tmp_path / "packages"
    root.mkdir()
    backend = _make_simple_backend(root)

    backend.add_package("demo-1.0.tar.gz", BytesIO(b"pkg-bytes"))

    dest = root / "demo-1.0.tar.gz"
    assert dest.exists()
    assert dest.read_bytes() == b"pkg-bytes"


@pytest.mark.parametrize(
    "bad_filename",
    [
        "",
        ".",
        "..",
        "../escape.tar.gz",
        "../../escape.tar.gz",
        "subdir/demo-1.0.tar.gz",
        r"subdir\demo-1.0.tar.gz",
        r"..\escape.tar.gz",
        "/tmp/escape.tar.gz",
    ],
)
def test_add_package_rejects_invalid_filename(tmp_path, bad_filename):
    root = tmp_path / "packages"
    root.mkdir()
    backend = _make_simple_backend(root)

    with pytest.raises(ValueError, match="Invalid package filename"):
        backend.add_package(bad_filename, BytesIO(b"payload"))

    assert not (tmp_path / "escape.tar.gz").exists()


def test_add_package_rejects_symlink_escaping_root(tmp_path):
    root = tmp_path / "packages"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("original")
    link = root / "demo-1.0.tar.gz"
    link.symlink_to(outside)

    backend = _make_simple_backend(root)

    with pytest.raises(ValueError, match="escapes repository root"):
        backend.add_package("demo-1.0.tar.gz", BytesIO(b"overwritten"))

    assert outside.read_text() == "original"


@pytest.mark.parametrize(
    "bad_filename", ["", ".", "..", "../pkg.whl", r"..\pkg.whl"]
)
def test_backend_proxy_rejects_invalid_filename(tmp_path, bad_filename):
    root = tmp_path / "packages"
    root.mkdir()
    proxy = BackendProxy(_make_simple_backend(root))

    with pytest.raises(ValueError, match="Invalid package filename"):
        proxy.add_package(bad_filename, BytesIO(b"payload"))

    with pytest.raises(ValueError, match="Invalid package filename"):
        proxy.exists(bad_filename)
