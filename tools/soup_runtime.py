"""Build the pinned private libsoup release dependency.

Source, patch, build and license remain
beside the library; the renderer receives only its read-only library directory.
"""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PIN = json.loads((ROOT / "native/libsoup.json").read_text())
PATCH = ROOT / "native/patches/libsoup-connect-http2.patch"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(directory):
    if digest(PATCH) != PIN["patch_sha256"]:
        raise ValueError("network patch disagrees with the pin")
    if shutil.disk_usage(directory).free < PIN["archive_bytes"]:
        raise ValueError("not enough free space for the pinned network source")
    destination = directory / "native-network"
    destination.mkdir(mode=0o700)
    archive = destination / "upstream.tar.gz"
    with urllib.request.urlopen(PIN["url"], timeout=60) as response, archive.open("xb") as stream:
        length = 0
        while chunk := response.read(1024*1024):
            length += len(chunk)
            if length > PIN["archive_bytes"]:
                raise ValueError("network source exceeds its pinned size")
            stream.write(chunk)
    if length != PIN["archive_bytes"] or digest(archive) != PIN["sha256"]:
        raise ValueError("network source SHA-256 or size mismatch")
    with tarfile.open(archive) as packed:
        expanded_bytes = sum(member.size for member in packed.getmembers())
        if expanded_bytes > 128 * 1024**2:
            raise ValueError("network source exceeds its extraction bound")
        if expanded_bytes > shutil.disk_usage(destination).free:
            raise ValueError("not enough free space to extract the network source")
        packed.extractall(destination, filter="data")
    source = destination / f"libsoup-{PIN['commit']}"
    subprocess.run(["/usr/bin/patch", "-p1", "--batch", "--fuzz=0", "--input", str(PATCH)], cwd=source, check=True, timeout=15)
    if digest(source / "libsoup/soup-connection.c") != PIN["patched_connection_sha256"]:
        raise ValueError("network patch did not produce the pinned source")
    shutil.copyfile(PATCH, destination / PATCH.name)
    environment = dict(os.environ, CC="cc", CXX="c++")
    build = destination / "build"
    subprocess.run(["meson", "setup", str(build), str(source), "--buildtype=release", "--wrap-mode=nofallback",
                    "-Dtests=false", "-Dintrospection=disabled", "-Dvapi=disabled", "-Ddocs=disabled",
                    "-Dsysprof=disabled"], env=environment, check=True, timeout=90)
    subprocess.run(["ninja", "-C", str(build), "-j1", f"libsoup/{PIN['library']}"],
                   env=environment, check=True, timeout=180)
    library_directory = destination / "lib"
    library_directory.mkdir()
    library = library_directory / "libsoup-3.0.so.0"
    shutil.copyfile(build / "libsoup" / PIN["library"], library)
    receipt = {"pin": PIN, "library_sha256": digest(library)}
    (destination / "provenance.json").write_text(json.dumps(receipt, indent=2)+"\n")
    return library


def selected(directory):
    receipt_path = directory / "native-network/provenance.json"
    if not receipt_path.exists():
        return None
    receipt = json.loads(receipt_path.read_text())
    if receipt["pin"] != PIN:
        raise ValueError("prepared network library does not match the repository pin")
    library = directory / "native-network/lib/libsoup-3.0.so.0"
    if not library.resolve().is_relative_to(directory.resolve() / "native-network/lib"):
        raise ValueError("network library escapes the prepared library directory")
    if digest(library) != receipt["library_sha256"]:
        raise ValueError("prepared network library changed")
    return library


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    args = parser.parse_args()
    args.workspace.mkdir(parents=True, exist_ok=False)
    print(prepare(args.workspace.resolve()))


if __name__ == "__main__":
    main()
