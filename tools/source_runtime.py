#!/usr/bin/env python3
"""Collect a runtime from the pinned WebKit fork and private dependencies."""

import argparse
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
LIBEXEC = "/usr/local/libexec/wpe-webkit-2.0"
DATADIR = "/usr/local/share/wpe-webkit-2.0"
INSPECTOR_RESOURCE = "share/wpe-webkit-2.0/inspector.gresource"
CHILDREN = ("WPEWebProcess", "WPENetworkProcess", "WPEGPUProcess")
FS_IOC_ENABLE_VERITY = 0x40806685
FS_IOC_MEASURE_VERITY = 0xC0046686
VERITY_MIN_FILE_BYTES = 1024 * 1024


def measure_verity_descriptor(descriptor):
    buffer = bytearray(struct.pack("=HH", 0, 64) + bytes(64))
    try:
        fcntl.ioctl(descriptor, FS_IOC_MEASURE_VERITY, buffer, True)
    except OSError as error:
        if error.errno in (errno.ENODATA, errno.ENOTTY, errno.EOPNOTSUPP, errno.EPERM):
            return None
        raise
    algorithm, size = struct.unpack_from("=HH", buffer)
    if algorithm != 1 or size != 32:
        raise ValueError("source runtime requires SHA-256 fs-verity digests")
    return {"algorithm": "sha256", "digest": buffer[4:36].hex()}


def measure_verity(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        return measure_verity_descriptor(descriptor)
    finally:
        os.close(descriptor)


def enable_verity(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        arguments = struct.pack("=IIIIQIIQ11Q", 1, 1, 4096, 0, 0, 0, 0, 0, *([0] * 11))
        fcntl.ioctl(descriptor, FS_IOC_ENABLE_VERITY, arguments)
        measured = measure_verity_descriptor(descriptor)
        if measured is None:
            raise ValueError("fs-verity enable completed without a measurable digest")
        return measured
    finally:
        os.close(descriptor)


def verify_file(path, expected):
    seal = expected.get("fsverity")
    if seal is not None:
        raw = expected.get("sha256")
        if (not isinstance(raw, str) or len(raw) != 64
                or any(c not in "0123456789abcdef" for c in raw)):
            raise ValueError("source runtime fs-verity record requires a portable SHA-256 identity")
        if (not isinstance(seal, dict) or set(seal) != {"algorithm", "digest"}
                or seal["algorithm"] != "sha256" or not isinstance(seal["digest"], str)
                or len(seal["digest"]) != 64 or any(c not in "0123456789abcdef" for c in seal["digest"])):
            raise ValueError("invalid source runtime fs-verity identity")
        measured = measure_verity(path)
        if measured is not None:
            if measured != seal:
                raise ValueError("source runtime fs-verity identity changed: " + str(path))
            if os.environ.get("ENZUI_WPE_FULL_RUNTIME_HASH") != "1":
                return
    if digest(path) != expected["sha256"]:
        raise ValueError("source runtime file changed: " + str(path))


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def build_options(cache):
    """Record compiler settings and enabled capabilities from the configured build."""
    keys = ("CMAKE_BUILD_TYPE", "CMAKE_C_COMPILER", "CMAKE_CXX_COMPILER", "CMAKE_C_FLAGS",
            "CMAKE_C_FLAGS_RELEASE", "CMAKE_CXX_FLAGS", "CMAKE_CXX_FLAGS_RELEASE", "LTO_MODE",
            "CMAKE_SHARED_LINKER_FLAGS", "PORT")
    options = {}
    for line in cache:
        declaration, _, value = line.partition("=")
        name, _, kind = declaration.partition(":")
        if name in keys or (kind == "BOOL" and name.startswith(("ENABLE_", "USE_"))):
            options[name] = value
    return options


# Licence texts for everything compiled into the packaged binaries, read from
# the reviewed checkout. Test and tool code under Source/ThirdParty never ships.
WEBKIT_LICENSES = {
    "WebKit-LGPL-2": "Source/WebCore/LICENSE-LGPL-2",
    "WebKit-LGPL-2.1": "Source/WebCore/LICENSE-LGPL-2.1",
    "WebKit-BSD-Apple": "Source/WebCore/LICENSE-APPLE",
    "JavaScriptCore-LGPL-2": "Source/JavaScriptCore/COPYING.LIB",
    "WTF-LLVM": "Source/WTF/LICENSE-LLVM.txt",
    "WTF-libc++": "Source/WTF/LICENSE-libc++.txt",
    "WTF-simde": "Source/WTF/LICENSE-simde.txt",
    "WTF-zmij": "Source/WTF/LICENSE-zmij.txt",
    "WTF-ICU": "Source/WTF/icu/LICENSE",
    "ANGLE": "Source/ThirdParty/ANGLE/LICENSE",
    "Skia": "Source/ThirdParty/skia/LICENSE",
    "pdf.js": "Source/ThirdParty/pdfjs/LICENSE",
    "xdgmime": "Source/ThirdParty/xdgmime/README",
    "Inspector-CodeMirror": "Source/WebInspectorUI/UserInterface/External/CodeMirror/LICENSE",
    "Inspector-CSSDocumentation": "Source/WebInspectorUI/UserInterface/External/CSSDocumentation/LICENSE",
    "Inspector-Esprima": "Source/WebInspectorUI/UserInterface/External/Esprima/LICENSE",
    "Inspector-three.js": "Source/WebInspectorUI/UserInterface/External/three.js/LICENSE",
}
DEPENDENCY_LICENSES = {"libsoup-LGPL-2": "native/patches/libsoup-COPYING", "flite": "native/patches/flite-COPYING"}


def plugin_identity(value):
    if not value:
        return None
    return {key: value[key] for key in
            ("version", "archive_url", "archive_sha256", "patch_file", "patch_sha256")}


def playback_target(manifest):
    if not manifest["source"].get("gstreamer_playback"):
        return None
    target = Path(manifest.get("gstreamer_playback_target", ""))
    if (not target.is_absolute() or ".." in target.parts
            or not target.is_relative_to("/usr/lib")
            or target.name != "libgstplayback.so" or target.parent.name != "gstreamer-1.0"):
        raise ValueError("playback overlay requires a system GStreamer plugin location")
    return target


def notice(pin, repository):
    soup = json.loads((ROOT / "native/libsoup.json").read_text())
    patches = " and ".join(f"`source-{patch['file']}`" for patch in soup["patches"])
    flite = json.loads((ROOT / "native/flite.json").read_text())
    return f"""# Native runtime source and licenses

WPE WebKit {pin['version']} is built from {pin['repository']} at
commit `{pin['source_commit']}`. WebKit and its compiled third-party components
retain their upstream licenses; see `licenses/`. All WebKit modifications are
committed in that fork. No separate WebKit patch or Git bundle is required.

The qualified original build commit, when used, is recorded in
`source-runtime.json`; `compatible_build_commits` identifies source-equivalent
builds of this engine selection.

libsoup {soup['version']}: {soup['url']}, commit `{soup['commit']}` plus
{patches} (LGPL-2.0-or-later).
Flite {flite['version']}: {flite['url']}, commit `{flite['commit']}` (BSD-like).
Dependency recipes and patches are in the enzim-webkit-flatpak repository at
commit `{repository}`. Compiler flags and packaged file hashes are recorded in
`source-runtime.json`. The native libraries are dynamically linked.
"""


def verified_plugins(pin, arguments):
    plugins = {}
    for name in ("playback", "nvcodec"):
        source = pin.get("gstreamer_" + name)
        plugin = getattr(arguments, f"gstreamer_{name}_plugin", None)
        if bool(source) != bool(plugin):
            raise ValueError(f"{name} plugin must match its reviewed source pin")
        if not source:
            continue
        receipt = json.loads(plugin.with_suffix(".json").read_text())
        if (plugin_identity(receipt.get("source")) != plugin_identity(source)
                or receipt.get("sha256") != digest(plugin)):
            raise ValueError(f"{name} plugin differs from its pinned build receipt")
        if digest(ROOT / "native" / source["patch_file"]) != source["patch_sha256"]:
            raise ValueError(f"{name} source patch differs from its reviewed pin")
        plugins[name] = plugin
    return plugins


def prepare(arguments):
    pin_path = getattr(arguments, "source_pin", None) or ROOT / "native/wpe-source.json"
    pin = json.loads(pin_path.read_text())
    plugins = verified_plugins(pin, arguments)
    playback_location = None
    if "playback" in plugins:
        plugin_directory = subprocess.check_output(
            ["pkg-config", "--variable=pluginsdir", "gstreamer-1.0"], text=True).strip()
        playback_location = str(Path(plugin_directory) / "libgstplayback.so")
        playback_target({"source": pin, "gstreamer_playback_target": playback_location})
    if pin.get("schema") != 1 or pin.get("abi") != 1:
        raise ValueError("unsupported engine definition")
    checkout = arguments.checkout.resolve()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=checkout, text=True).strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=checkout, text=True)
    if revision not in [pin["source_commit"], *pin.get("compatible_build_commits", [])] or dirty:
        raise ValueError("source checkout must match the reviewed clean revision")
    build = arguments.build.resolve()
    if "#define ENABLE_BUBBLEWRAP_SANDBOX 1" not in (build / "cmakeconfig.h").read_text():
        raise ValueError("the built-in WebKit sandbox must be enabled")
    cache = (build / "CMakeCache.txt").read_text().splitlines()
    if f"LIBEXEC_INSTALL_DIR:PATH={LIBEXEC}" not in cache:
        raise ValueError("this launcher requires the default WPE libexec install directory")
    library = build / "lib/libWPEWebKit-2.0.so"
    dynamic = subprocess.check_output(["readelf", "-d", str(library)], text=True)
    paths = [line.split("[", 1)[1].split("]", 1)[0] for line in dynamic.splitlines()
             if "(RPATH)" in line or "(RUNPATH)" in line]
    if paths != ["$ORIGIN"]:
        raise ValueError("link the runtime with CMAKE_BUILD_WITH_INSTALL_RPATH=ON and CMAKE_INSTALL_RPATH=$ORIGIN")
    packed = "(RELR)" in dynamic
    if packed:
        versions = subprocess.check_output(["readelf", "-V", str(library)], text=True)
        if "GLIBC_ABI_DT_RELR" not in versions:
            raise ValueError("packed relocations require -z pack-relative-relocs and its glibc ABI guard")
    inspector = build / "share/inspector.gresource"
    if not inspector.is_file():
        raise ValueError("native build is missing inspector.gresource")
    directory = arguments.directory.resolve()
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "lib").mkdir()
    (directory / "libexec").mkdir()
    (directory / INSPECTOR_RESOURCE).parent.mkdir(parents=True)
    shutil.copy2(inspector, directory / INSPECTOR_RESOURCE)
    shutil.copytree(ROOT / "native/patches", directory / "source-patches")
    (directory / "licenses").mkdir()
    for name, path in WEBKIT_LICENSES.items():
        shutil.copy2(checkout / path, directory / "licenses" / name)
    for name, path in DEPENDENCY_LICENSES.items():
        shutil.copy2(ROOT / path, directory / "licenses" / name)
    repository = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    (directory / "NOTICE.md").write_text(notice(pin, repository))
    for name, plugin in plugins.items():
        source = pin["gstreamer_" + name]
        target = directory / "lib/gstreamer-1.0" / f"libgst{name}.so"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(plugin, target)
        shutil.copy2(ROOT / "native/patches/gstreamer-playback-COPYING",
                     directory / f"licenses/GStreamer-{name}-LGPL-2.1")
        with (directory / "NOTICE.md").open("a") as output:
            output.write(f"\nGStreamer {name} plugin {source['version']} (LGPL-2.1-or-later): "
                         f"{source['archive_url']}, archive SHA-256 {source['archive_sha256']}; "
                         f"modified by `{source['patch_file']}` in `source-patches/`. "
                         "The recipe and source patch are provided in the enzim-webkit-flatpak repository.\n")
    for name in CHILDREN:
        shutil.copy2(build / "bin" / name, directory / "libexec" / name)
    libraries = [build / "lib/libWPEWebKit-2.0.so", build / "lib/libWPEWebKit-2.0.so.1",
                 build / "lib/libWPEInjectedBundle.so"]
    network = {}
    for dependency in arguments.dependency_directory:
        libraries.extend(sorted(dependency.resolve().glob("*.so*")))
        if (dependency / "libsoup-3.0.so.0").exists():
            network = json.loads((dependency.resolve().parent / "provenance.json").read_text())
    for library in libraries:
        target = library.resolve(strict=True)
        installed = directory / "lib" / target.name
        if installed.exists() and digest(installed) != digest(target):
            raise ValueError(f"conflicting runtime library: {target.name}")
        if not installed.exists():
            shutil.copy2(target, installed)
        if library.name != target.name:
            alias = directory / "lib" / library.name
            if not alias.exists():
                alias.symlink_to(target.name)
    files = {}
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            files[str(path.relative_to(directory))] = {"link": os.readlink(path)}
        elif path.is_file():
            record = {}
            if getattr(arguments, "fs_verity", False) and path.stat().st_size >= VERITY_MIN_FILE_BYTES:
                record["fsverity"] = enable_verity(path)
            record["sha256"] = digest(path)
            files[str(path.relative_to(directory))] = record
    (directory / "source-runtime.json").write_text(json.dumps({
        "source": dict(pin, source_commit=revision, fork_commit=pin["source_commit"]),
        "libexec": LIBEXEC, "files": files, "relocatable": True,
        "inspector_resources": DATADIR,
        "relative_relocations": "RELR-glibc-2.36" if packed else "RELA",
        "build_options": build_options(cache),
        "libsoup": network,
        "sandbox": "built-in WebKit bubblewrap; private mount provides the compiled helper paths",
        "licenses": {"notice": "NOTICE.md", "repository_revision": repository},
        **({"gstreamer_playback_target": playback_location} if playback_location else {}),
    }, indent=2) + "\n")
    print(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--source-pin", type=Path, help="defaults to native/wpe-source.json")
    commands = parser.add_subparsers(dest="action", required=True)
    package = commands.add_parser("prepare")
    package.add_argument("--build", type=Path, required=True)
    package.add_argument("--checkout", type=Path, required=True)
    package.add_argument("--dependency-directory", type=Path, action="append", default=[])
    package.add_argument("--gstreamer-playback-plugin", type=Path)
    package.add_argument("--gstreamer-nvcodec-plugin", type=Path)
    package.add_argument("--fs-verity", action="store_true")
    arguments = parser.parse_args()
    try:
        prepare(arguments)
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, str(error) + "\n")


if __name__ == "__main__":
    main()
