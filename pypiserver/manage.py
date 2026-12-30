"""Management operations for pypiserver."""

from __future__ import absolute_import, print_function, unicode_literals

import itertools
import json
import os
import pathlib
import sys
from collections.abc import Generator, Iterable, Sequence, ValuesView
from pathlib import Path
from subprocess import call
from urllib.error import URLError
from urllib.request import Request, urlopen

import pip
from packaging.version import parse as packaging_parse

from .backend import listdir
from .core import PkgFile
from .pkg_helpers import YANKED_SUFFIX, normalize_pkgname, parse_version


def is_stable_version(pversion: Sequence[str]) -> bool:
    for x in ("*c", "*@", "*b"):
        if x in pversion:
            return False
    for x in pversion:
        if x.startswith("*final"):
            return True
        if x.startswith("*"):
            return False
    return False


def filter_stable_releases(releases: Iterable[PkgFile]) -> Generator[PkgFile]:
    for pkg in releases:
        if is_stable_version(pkg.parsed_version):
            yield pkg


def filter_latest_pkgs(pkgs: Iterable[PkgFile]) -> ValuesView[PkgFile]:
    pkgname2latest = {}

    for x in pkgs:
        pkgname = normalize_pkgname(x.pkgname)

        if (
            pkgname not in pkgname2latest
            or x.parsed_version > pkgname2latest[pkgname].parsed_version
        ):
            pkgname2latest[pkgname] = x

    return pkgname2latest.values()


def build_releases(pkg: PkgFile, versions: Iterable[str]) -> Generator[PkgFile]:
    for x in versions:
        parsed_version = parse_version(x)
        if parsed_version > pkg.parsed_version:
            yield PkgFile(pkgname=pkg.pkgname, version=x, replaces=pkg)


def get_package_releases(pkgname: str) -> str | None:
    pypi_json_content_type = "application/vnd.pypi.simple.v1+json"

    req = Request(
        f"https://pypi.org/simple/{pkgname}",
        headers={"Accept": pypi_json_content_type},
    )
    try:
        with urlopen(req) as resp:
            parsed = json.load(resp)
            return parsed["versions"]
    except URLError as error:
        # TODO(tech-debt): use a proper logging approach
        print(type(error), error.reason, sep=": ")
        return None


def find_updates(
    pkgset: Iterable[PkgFile], stable_only: bool = True
) -> set[PkgFile]:
    no_releases = set()
    if stable_only:
        filter_releases = filter_stable_releases
    else:
        filter_releases = lambda x: x  # type: ignore

    def write(s: str) -> None:
        sys.stdout.write(s)
        sys.stdout.flush()

    latest_pkgs = frozenset(filter_latest_pkgs(pkgset))

    sys.stdout.write(
        f"checking {len(latest_pkgs)} packages for newer version\n"
    )
    need_update = set()

    for count, pkg in enumerate(latest_pkgs):
        if count % 40 == 0:
            write("\n")

        pypi_versions = get_package_releases(pkg.pkgname)
        if pypi_versions:
            releases = filter_releases(build_releases(pkg, pypi_versions))
            status = "."
            try:
                need_update.add(max(releases, key=lambda x: x.parsed_version))
                status = "u"
            except ValueError:
                pass
        else:
            status = "e"
            no_releases.add(pkg.pkgname)

        write(status)

    write("\n\n")

    if no_releases:
        sys.stdout.write(
            f"no releases found on pypi for"
            f" {', '.join(sorted(no_releases))}\n\n"
        )

    return need_update


class PipCmd:
    """Methods for generating pip commands."""

    @staticmethod
    def update_root(pip_version: str) -> Generator[str]:
        """Yield an appropriate root command depending on pip version.

        Use `pip install` for `pip` 9 or lower, and `pip download` otherwise.
        """
        legacy_pip = packaging_parse(pip_version).major < 10
        pip_command = "install" if legacy_pip else "download"
        for part in ("pip", "-q", pip_command):
            yield part

    @staticmethod
    def update(
        cmd_root: Iterable[str] | str,
        destdir: str,
        pkg_name: str,
        pkg_version: str,
        index: str = "https://pypi.org/simple",
    ) -> Generator[str]:
        """Yield an update command for pip."""
        for part in cmd_root:
            yield part
        for part in ("--no-deps", "-i", index, "-d", destdir):
            yield part
        yield "{}=={}".format(pkg_name, pkg_version)


def update_package(
    pkg: PkgFile, destdir: str | None, dry_run: bool = False
) -> None:
    """Print and optionally execute a package update."""
    assert pkg.replaces is not None
    print(
        f"# update {pkg.pkgname} from {pkg.replaces.version} to {pkg.version}"
    )

    cmd = tuple(
        PipCmd.update(
            PipCmd.update_root(pip.__version__),
            destdir or os.path.dirname(pkg.replaces.fn),  # type: ignore
            pkg.pkgname,
            pkg.version,
        )
    )

    print(" ".join(cmd), end="\n\n")
    if not dry_run:
        call(cmd)


def update(
    pkgset: Iterable[PkgFile],
    destdir: str | None = None,
    dry_run: bool = False,
    stable_only: bool = True,
) -> None:
    """Print and optionally execute pip update commands.

    :param pkgset: the set of currently available packages
    :param str destdir: the destination directory for downloads
    :param dry_run: whether commands should be executed (rather than
        just being printed)
    :param stable_only: whether only stable (non prerelease) updates
        should be considered.
    """
    need_update = find_updates(pkgset, stable_only=stable_only)
    for pkg in sorted(need_update, key=lambda x: x.pkgname):
        update_package(pkg, destdir, dry_run=dry_run)


def yank_file(package_file: pathlib.Path, reason: str) -> pathlib.Path:
    """Write the PEP 592 marker for one package file.

    The marker is named ``<filename>.yanked`` and sits next to the file.
    Its content is the yank reason, which pip shows when the yanked file
    is installed.
    """
    package_file = package_file.expanduser()
    if not package_file.is_file():
        raise FileNotFoundError(f"No such package file: {package_file}")
    if package_file.name.endswith(YANKED_SUFFIX):
        raise ValueError(f"Refusing to yank a marker file: {package_file}")

    marker = package_file.with_name(package_file.name + YANKED_SUFFIX)
    marker.write_text(reason)
    return marker


def unyank_file(package_file: pathlib.Path) -> bool:
    """Remove the PEP 592 marker for one package file.

    Returns True when a marker was removed and False when there was none.
    """
    package_file = package_file.expanduser()
    if not package_file.is_file():
        raise FileNotFoundError(f"No such package file: {package_file}")

    marker = package_file.with_name(package_file.name + YANKED_SUFFIX)
    if not marker.is_file():
        return False
    marker.unlink()
    return True


def update_all_packages(
    roots: Sequence[str],
    destdir: str | None = None,
    dry_run: bool = False,
    stable_only: bool = True,
    ignorelist: Iterable[str] | None = None,
) -> None:
    all_packages = itertools.chain.from_iterable(
        listdir(Path(r)) for r in roots
    )

    skip_packages = set(ignorelist or ())

    packages = frozenset(
        [pkg for pkg in all_packages if pkg.pkgname not in skip_packages]
    )

    update(packages, destdir, dry_run, stable_only)
