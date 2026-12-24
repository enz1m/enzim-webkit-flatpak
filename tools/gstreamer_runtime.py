#!/usr/bin/env python3
"""Build the pinned GStreamer against the base SDK, for use in place of the base's older copy.

The options follow the base runtime's own build, so the result has the same
plugins, paths and ABI.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PIN = json.loads((ROOT / 'native/gstreamer.json').read_text())
BASE_VERSION = '26.08'
LIBDIR = 'lib/x86_64-linux-gnu'
CFLAGS = ('-O2 -pipe -g -Wp,-D_FORTIFY_SOURCE=3 -Wp,-D_GLIBCXX_ASSERTIONS -fexceptions -fstack-protector-strong '
          '-fasynchronous-unwind-tables -fstack-clash-protection -fcf-protection -fno-omit-frame-pointer '
          '-mno-omit-leaf-frame-pointer')
VERSIONED = re.compile(r'(libgst.+\.so\.0)\.\d+\.0')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def fetch(module, directory):
    archive = directory / f"{module['name']}-{PIN['version']}.tar.xz"
    if not archive.exists():
        with urllib.request.urlopen(PIN['url'].format(name=module['name'], version=PIN['version']), timeout=60) as response:
            with archive.open('xb') as stream:
                shutil.copyfileobj(response, stream)
    if digest(archive) != module['sha256']:
        raise ValueError('GStreamer source differs from its pin: ' + archive.name)
    return archive


def build(workspace, archives, jobs):
    workspace.mkdir(parents=True)
    archives.mkdir(parents=True, exist_ok=True)
    sdk = workspace / 'sdk'
    subprocess.run(['flatpak', 'build-init', '--writable-sdk', str(sdk), 'dev.enzim.GStreamerBuild',
                    'org.freedesktop.Sdk//' + BASE_VERSION, 'org.freedesktop.Platform//' + BASE_VERSION, BASE_VERSION], check=True)
    # Each module installs into the writable SDK, so that the next one builds on it.
    staged = workspace / 'staged'
    for module in PIN['modules']:
        with tarfile.open(fetch(module, archives)) as packed:
            packed.extractall(workspace, filter='data')
        source = workspace / f"{module['name']}-{PIN['version']}"
        if 'patch_file' in module:
            patch = ROOT / 'native' / module['patch_file']
            if digest(patch) != module['patch_sha256']:
                raise ValueError('GStreamer patch differs from its pin: ' + patch.name)
            subprocess.run(['/usr/bin/patch', '-p1', '--batch', '--fuzz=0', '--input', str(patch)], cwd=source, check=True)
        flags = CFLAGS
        if module['name'] == 'gst-libav':
            flags += ' -DTRIPLET=\'"x86_64-linux-gnu"\''
        options = ['--prefix=/usr', '--libdir=/usr/' + LIBDIR, '--sysconfdir=/etc', '--localstatedir=/var',
                   '--buildtype=plain', '--wrap-mode=nofallback', '-Dauto_features=enabled', '-Db_pie=true',
                   '-Ddefault_library=shared', '-Db_lto=true', f'-Db_lto_threads={jobs}',
                   '-Dpackage-origin=freedesktop-sdk', '-Dtests=disabled', '-Ddoc=disabled', *module['options']]
        if module['name'] == 'gstreamer':
            options.append('--libexecdir=/usr/' + LIBDIR)
        script = ('set -eu; meson setup build "$@"; ninja -C build -j' + str(jobs)
                  + '; DESTDIR="$STAGED" meson install -C build --no-rebuild --quiet'
                  # Translations belong to a separate extension and have no directories here.
                  '; tar -C "$STAGED/usr" --exclude=./share/locale -c . | tar -C /usr -x')
        subprocess.run(['flatpak', 'build', '--filesystem=' + str(workspace), '--build-dir=' + str(source),
                        '--env=CFLAGS=' + flags,
                        '--env=CXXFLAGS=' + flags + (' -std=c++20' if module['name'] == 'gst-plugins-bad' else ''),
                        '--env=LDFLAGS=-Wl,-z,relro,-z,now -Wl,--as-needed', '--env=STAGED=' + str(staged),
                        str(sdk), 'sh', '-c', script, 'sh', *options], check=True)
    return staged / 'usr'


def verify(built):
    if json.loads((built / 'gstreamer.json').read_text()) != PIN:
        raise ValueError('GStreamer build does not match the repository pin')


def replace(usr, built):
    """Put the built files over the base's older copies and return their paths."""
    changed = set()
    for old in [path for path in (usr / LIBDIR).glob('libgst*.so*') if VERSIONED.fullmatch(path.resolve().name)]:
        old.unlink()
    for path in sorted((built / 'usr').rglob('*')):
        relative = path.relative_to(built / 'usr')
        target = usr / relative
        library = path.parent == built / 'usr' / LIBDIR and re.fullmatch(r'libgst.+\.so\.0(\.\d+\.0)?', path.name)
        development = path.parent == built / 'usr' / LIBDIR and path.is_symlink() and (usr / 'include/gstreamer-1.0').is_dir()
        if path.is_dir() and not path.is_symlink() or not (library or development or target.is_symlink() or target.exists()):
            continue
        target.unlink(missing_ok=True)
        shutil.copy2(path, target, follow_symlinks=False)
        changed.add(str(relative))
    for plugin in (usr / LIBDIR / 'gstreamer-1.0').glob('libgst*.so'):
        if str(plugin.relative_to(usr)) not in changed and plugin.stem.removeprefix('libgst') not in PIN['other_plugins']:
            raise ValueError('the GStreamer build lacks a plugin of the base runtime: ' + plugin.name)
    return sorted(changed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--archives', type=Path, required=True, help='directory for the pinned source archives')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--jobs', type=int, default=os.cpu_count())
    args = parser.parse_args()
    if args.workspace.exists() or args.output.exists():
        raise SystemExit('use a fresh workspace and output directory')
    built = build(args.workspace.resolve(), args.archives.resolve(), args.jobs)
    shutil.copytree(built, args.output / 'usr', symlinks=True)
    for path in (args.output / 'usr').rglob('*'):
        if path.is_file() and not path.is_symlink():
            with path.open('rb') as stream:
                binary = stream.read(4) == b'\x7fELF'
            if binary:
                subprocess.run(['strip', '--strip-unneeded', str(path)], check=True)
    (args.output / 'gstreamer.json').write_text(json.dumps(PIN, indent=2) + '\n')
    print(args.output)


if __name__ == '__main__':
    main()
