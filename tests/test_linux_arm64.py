# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Linux ARM64 support (#127): a wrong-CPU ``dwg2dxf`` must never pass for
a converter, and the packaging must name aarch64 artifacts everywhere the
x86_64 ones are named. The ELF tests run on any host by forging headers
and naming the host CPU; the packaging tests read the recipes, the way
test_dwg_bridge.py reads the workflows."""
from __future__ import annotations

import subprocess
from pathlib import Path

from formats import dwg_bridge

ROOT = Path(__file__).resolve().parents[1]

# ELF e_machine values (uint16 at offset 18).
EM_X86_64 = 62
EM_AARCH64 = 183


def _elf(e_machine: int, *, big_endian: bool = False) -> bytes:
    """A minimal ELF header naming *e_machine*, in the declared byte order."""
    head = bytearray(20)
    head[:4] = b"\x7fELF"
    head[4] = 2                       # EI_CLASS: 64-bit
    head[5] = 2 if big_endian else 1  # EI_DATA: 2 = big-endian, 1 = little
    head[6] = 1                       # EI_VERSION
    order = "big" if big_endian else "little"
    head[18:20] = e_machine.to_bytes(2, order)
    return bytes(head)


def _host_is(monkeypatch, machine: str) -> None:
    """A Linux host of this CPU, whatever the tests run on."""
    monkeypatch.setattr(dwg_bridge.sys, "platform", "linux")
    monkeypatch.setattr(dwg_bridge.platform, "machine", lambda: machine)


# ---- The vendored converter is another CPU's binary -------------------------

def test_x86_64_elf_is_refused_on_an_aarch64_host(tmp_path, monkeypatch):
    """#127: before the e_machine check, the vendored x86_64 dwg2dxf passed
    the ELF magic on ARM64 and only failed at exec time."""
    tool = tmp_path / "dwg2dxf"
    tool.write_bytes(_elf(EM_X86_64))
    _host_is(monkeypatch, "aarch64")
    assert dwg_bridge._is_native_executable(tool) is False


def test_aarch64_elf_is_accepted_on_an_aarch64_host(tmp_path, monkeypatch):
    tool = tmp_path / "dwg2dxf"
    tool.write_bytes(_elf(EM_AARCH64))
    _host_is(monkeypatch, "aarch64")
    assert dwg_bridge._is_native_executable(tool) is True
    _host_is(monkeypatch, "arm64")          # the other spelling of the arch
    assert dwg_bridge._is_native_executable(tool) is True


def test_each_host_refuses_the_other_archs_elf(tmp_path, monkeypatch):
    x86 = tmp_path / "dwg2dxf-x86"
    x86.write_bytes(_elf(EM_X86_64))
    arm = tmp_path / "dwg2dxf-arm"
    arm.write_bytes(_elf(EM_AARCH64))
    _host_is(monkeypatch, "x86_64")
    assert dwg_bridge._is_native_executable(x86) is True
    assert dwg_bridge._is_native_executable(arm) is False


def test_big_endian_elf_machine_is_read_in_its_own_byte_order(tmp_path, monkeypatch):
    tool = tmp_path / "dwg2dxf"
    tool.write_bytes(_elf(EM_AARCH64, big_endian=True))
    _host_is(monkeypatch, "aarch64")
    assert dwg_bridge._is_native_executable(tool) is True


def test_unknown_host_arch_falls_back_to_the_magic(tmp_path, monkeypatch):
    """An arch the table does not know keeps the old best-effort behaviour:
    the magic decides, nothing is refused on a guess."""
    tool = tmp_path / "dwg2dxf"
    tool.write_bytes(_elf(EM_X86_64))
    _host_is(monkeypatch, "riscv64")
    assert dwg_bridge._is_native_executable(tool) is True


def test_truncated_elf_is_not_a_converter_on_a_known_arch(tmp_path, monkeypatch):
    tool = tmp_path / "dwg2dxf"
    tool.write_bytes(b"\x7fELF\x02\x01")        # magic, no e_machine
    _host_is(monkeypatch, "aarch64")
    assert dwg_bridge._is_native_executable(tool) is False


def test_find_dwg2dxf_ignores_the_vendored_x86_binary_on_aarch64(tmp_path, monkeypatch):
    """End to end through discovery: a plain ARM64 checkout (x86_64 binary
    in vendor/, nothing on PATH) reports DWG as unavailable instead of
    handing back a binary the kernel cannot exec."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "dwg2dxf").write_bytes(_elf(EM_X86_64))
    monkeypatch.setattr(dwg_bridge, "_VENDOR_BIN", bin_dir)
    monkeypatch.setattr(dwg_bridge, "_SIBLING_BIN", tmp_path / "none")
    monkeypatch.setattr(dwg_bridge.shutil, "which", lambda name: None)
    monkeypatch.setattr(dwg_bridge.sys, "platform", "linux")
    _host_is(monkeypatch, "aarch64")
    assert dwg_bridge.find_dwg2dxf() is None
    _host_is(monkeypatch, "x86_64")
    assert dwg_bridge.find_dwg2dxf() == bin_dir / "dwg2dxf"


def test_the_vendored_binary_matches_this_hosts_verdict():
    """The binary in git is x86_64: native exactly on x86_64 hosts. On an
    ARM64 machine this stays False until a build replaces it (release.yml
    builds LibreDWG from source for the aarch64 artifacts)."""
    import platform as _platform
    import sys

    if not sys.platform.startswith("linux"):
        return            # the verdict compared here is the Linux ELF one
    vendored = ROOT / "vendor" / "libredwg" / "bin" / "dwg2dxf"
    if not vendored.is_file():
        return
    assert int.from_bytes(vendored.read_bytes()[18:20], "little") == EM_X86_64
    native = dwg_bridge._is_native_executable(vendored)
    assert native == (_platform.machine() in ("x86_64", "amd64"))


# ---- The packaging names aarch64 where it names x86_64 -----------------------

def test_build_appimage_defaults_to_the_host_arch_and_validates():
    script = (ROOT / "packaging" / "build-appimage.sh").read_text(encoding="utf-8")
    assert "ARCH=${ARCH:-$(uname -m)}" in script
    assert "aarch64" in script and "arm64) ARCH=aarch64" in script
    assert "unsupported ARCH=" in script
    # And it is still a syntactically valid shell script.
    subprocess.run(["bash", "-n", str(ROOT / "packaging" / "build-appimage.sh")],
                   check=True)


def test_release_workflow_builds_both_linux_arches():
    rel = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "ubuntu-24.04-arm" in rel and "arch: aarch64" in rel
    assert "arch: x86_64" in rel
    # The aarch64 leg builds LibreDWG from source: the vendored ELF is x86_64.
    assert "if: matrix.arch == 'aarch64'" in rel
    assert ("libredwg-$V.tar.xz" in rel and "sha256sum -c" in rel
            and "programs/dwg2dxf" in rel)


def test_flatpak_workflow_builds_both_arches():
    rel = (ROOT / ".github" / "workflows" / "release-flatpak.yml").read_text(encoding="utf-8")
    assert "ubuntu-24.04-arm" in rel and "arch: aarch64" in rel
    assert "arch: x86_64" in rel
    assert "IngeTrazo-${VERSION}-${{ matrix.arch }}.flatpak" in rel


def test_flatpak_manifest_builds_dwg2dxf_for_aarch64():
    recipe = (ROOT / "packaging/flatpak/com.ingetrazo.IngeTrazo.yml").read_text(encoding="utf-8")
    assert 'if [ "$ARCH" = "aarch64" ]' in recipe
    assert "libredwg-$LDWG_VER.tar.xz" in recipe and "sha256sum -c -" in recipe
    # x86_64 keeps installing the vendored binary (asserted in test_dwg_bridge).
    assert "install -Dm755 vendor/libredwg/bin/dwg2dxf" in recipe


def test_ci_has_an_arm64_smoke_job():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "ubuntu-24.04-arm" in ci and "Linux ARM64 smoke" in ci
    assert "tests/test_linux_arm64.py" in ci


def test_the_spec_refuses_a_wrong_arch_vendored_binary():
    spec = (ROOT / "ingetrazo.spec").read_text(encoding="utf-8")
    assert "_elf_matches_host" in spec
    assert 'if _plat == "linux" and not _elf_matches_host(_src)' in spec
