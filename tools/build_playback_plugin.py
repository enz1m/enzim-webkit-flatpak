#!/usr/bin/env python3
"""Build the pinned private GStreamer plugin without installing system files."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile


ROOT = Path(__file__).resolve().parents[1]


def build(arguments):
    nvcodec = arguments.plugin == "nvcodec"
    if nvcodec:
        pin = json.loads((ROOT / "native/wpe-source.json").read_text())["gstreamer_nvcodec"]
    else:
        pin = json.loads((ROOT / "native/gstreamer-playback.json").read_text())
    archive = arguments.archive
    if hashlib.sha256(archive.read_bytes()).hexdigest() != pin["archive_sha256"]:
        raise ValueError("GStreamer source archive differs from its reviewed pin")
    patch = ROOT / "native" / pin["patch_file"]
    if hashlib.sha256(patch.read_bytes()).hexdigest() != pin["patch_sha256"]:
        raise ValueError("GStreamer source patch differs from its reviewed pin")
    workspace = arguments.workspace.resolve()
    output = arguments.output.resolve()
    if workspace.exists() or output.exists():
        raise ValueError("use a fresh workspace and output file")
    workspace.mkdir(parents=True)
    with tarfile.open(archive) as source_archive:
        source_archive.extractall(workspace, filter="data")
    source = workspace / (("gst-plugins-bad-" if nvcodec else "gst-plugins-base-") + pin["version"])
    subprocess.run(["git", "apply", "--check", str(patch)], cwd=source, check=True)
    subprocess.run(["git", "apply", str(patch)], cwd=source, check=True)
    directory = workspace / "build"
    configure = ["meson", "setup", str(directory), str(source), "--buildtype=release",
                 "--wrap-mode=nofallback", "-Dauto_features=disabled"]
    if nvcodec:
        target = "sys/nvcodec/libgstnvcodec.so"
        configure.extend(["-Dgl=enabled", "-Dnvcodec=enabled"])
        kernel = source / "sys/nvcodec/nv12.cu"
        ptx = subprocess.check_output([
            "clang++", "-x", "cuda", "--cuda-device-only", "--cuda-gpu-arch=sm_52",
            "-nocudainc", "-nocudalib", "-O3", "-S", str(kernel), "-o", "-"], text=True)
        kernel.with_name("nv12_ptx.h").write_text(
            'static const char nv12_ptx[] = R"ptx(\n' + ptx + ')ptx";\n')
    else:
        target = "gst/playback/libgstplayback.so"
        configure.extend(["-Dplayback=enabled", "-Dtests=disabled", "-Dexamples=disabled",
                          "-Dtools=disabled", "-Ddoc=disabled", "-Dintrospection=disabled",
                          "-Dnls=disabled"])
    subprocess.run(configure, check=True)
    subprocess.run(["ninja", "-C", str(directory), "-j1", target], check=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as destination:
        with (directory / target).open("rb") as compiled:
            shutil.copyfileobj(compiled, destination)
    dynamic = subprocess.check_output(["readelf", "-d", str(output)], text=True)
    paths = {entry.encode() for line in dynamic.splitlines()
             if "(RUNPATH)" in line or "(RPATH)" in line
             for entry in line.split("[", 1)[1].split("]", 1)[0].split(":")}
    from mesonbuild.scripts.depfixer import fix_rpath
    fix_rpath(str(output), paths, b"", str(output), {}, False)
    subprocess.run(["strip", "--strip-unneeded", str(output)], check=True)
    dynamic = subprocess.check_output(["readelf", "-d", str(output)], text=True)
    if "(RUNPATH)" in dynamic or "(RPATH)" in dynamic:
        raise ValueError("GStreamer plugin retains a build library search path")
    receipt = {"source": pin, "configure": configure,
               "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
               "system_install_unchanged": True}
    output.with_suffix(".json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plugin", choices=("playback", "nvcodec"), default="playback")
    parser.add_argument("--archive", type=Path, required=True, help="download the pinned upstream archive separately")
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    build(parser.parse_args())


if __name__ == "__main__":
    main()
