#!/usr/bin/env python3
"""Build the pinned GnuTLS with ML-KEM, for use in place of the base's copy without it.

leancrypto supplies ML-KEM. It is linked in statically and reduced to what
GnuTLS calls, so the runtime gains no other library.
"""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import urllib.request

from gstreamer_runtime import BASE_VERSION, CFLAGS, LIBDIR, digest

ROOT = Path(__file__).resolve().parents[1]
PIN = json.loads((ROOT / 'native/gnutls.json').read_text())
LICENSES = ('COPYING', 'COPYING.LESSERv2')

BUILD = r'''set -eu
workspace=$1 jobs=$2; shift 2
lean=$workspace/lean
cd "$workspace/leancrypto"
meson setup build --prefix="$lean" --libdir=lib --buildtype=plain --wrap-mode=nofallback \
  -Ddefault_library=static -Db_staticpic=true -Ddisable-asm=true $LEANCRYPTO_OPTIONS
ninja -C build -j"$jobs"
meson install -C build --no-rebuild --quiet
cd "$workspace/gnutls"
export LEANCRYPTO_CFLAGS="-I$lean/include" LEANCRYPTO_LIBS="$lean/lib/libleancrypto.a"
./configure --prefix=/usr --libdir=/usr/"$LIBDIR" --sysconfdir=/etc --localstatedir=/var --disable-static \
  --disable-doc --disable-tests --disable-tools --disable-cxx --with-leancrypto "$@"
make -j"$jobs"
make install DESTDIR="$workspace/staged"
# leancrypto is inside the library, so applications must not look for it.
description=$workspace/staged/usr/$LIBDIR/pkgconfig
sed -i 's/, leancrypto$//' "$description/gnutls.pc"
PKG_CONFIG_PATH=$description pkg-config --print-errors --exists gnutls
'''


def fetch(module, archives):
    archive = archives / module['url'].rsplit('/', 1)[1]
    if not archive.exists():
        with urllib.request.urlopen(module['url'], timeout=60) as response, archive.open('xb') as stream:
            shutil.copyfileobj(response, stream)
    if digest(archive) != module['sha256']:
        raise ValueError('source differs from its pin: ' + archive.name)
    return archive


def build(workspace, archives, jobs):
    workspace.mkdir(parents=True)
    archives.mkdir(parents=True, exist_ok=True)
    for name, module in (('gnutls', PIN), ('leancrypto', PIN['leancrypto'])):
        with tarfile.open(fetch(module, archives)) as packed:
            packed.extractall(workspace, filter='data')
        (workspace / f"{name}-{module['version']}").rename(workspace / name)
    if PIN.get('patch_file'):
        patch = ROOT / 'native' / PIN['patch_file']
        if digest(patch) != PIN['patch_sha256']:
            raise ValueError('GnuTLS patch differs from its pin')
        subprocess.run(['/usr/bin/patch', '-p1', '--batch', '--fuzz=0', '--input', str(patch)], cwd=workspace / 'gnutls', check=True)
    options = ' '.join(f'-D{name}=disabled' for name in PIN['leancrypto']['disabled'])
    subprocess.run(['flatpak', 'run', '--no-documents-portal', '--unshare=network', '--filesystem=' + str(workspace),
                    '--env=CFLAGS=' + CFLAGS, '--env=LDFLAGS=-Wl,-z,relro,-z,now -Wl,--as-needed',
                    '--env=LEANCRYPTO_OPTIONS=' + options, '--env=LIBDIR=' + LIBDIR, '--command=sh',
                    'org.freedesktop.Sdk//' + BASE_VERSION, '-c', BUILD, 'sh', str(workspace), str(jobs),
                    *PIN['options']], check=True)
    return workspace / 'staged/usr'


def verify(built):
    if json.loads((built / 'gnutls.json').read_text()) != PIN:
        raise ValueError('GnuTLS build does not match the repository pin')


def library_version(library):
    """The version of a libgnutls file, which it contains as a plain string."""
    found = set(re.findall(rb'\0(3\.\d+\.\d+)\0', library.read_bytes()))
    if len(found) != 1:
        raise ValueError('cannot tell the GnuTLS version of ' + str(library))
    return tuple(int(part) for part in found.pop().split(b'.'))


def replace(usr, built):
    """Put the built library, and its headers in an SDK, over the base's and return their paths."""
    libraries = usr / LIBDIR
    old = (libraries / 'libgnutls.so.30').resolve()
    if library_version(old) > tuple(int(part) for part in PIN['version'].split('.')):
        raise ValueError('the base has a newer GnuTLS than the pin; update native/gnutls.json')
    old.unlink()
    changed = []
    for path in sorted((built / 'usr').rglob('*')):
        relative = path.relative_to(built / 'usr')
        target = usr / relative
        library = re.fullmatch(r'libgnutls\.so\.30(\.\d+\.\d+)?', path.name)
        if path.is_dir() and not path.is_symlink() or not (library or target.is_symlink() or target.exists()):
            continue
        target.unlink(missing_ok=True)
        shutil.copy2(path, target, follow_symlinks=False)
        changed.append(str(relative))
    notices = usr / 'local/licenses/gnutls'
    notices.mkdir(parents=True)
    for path in sorted((built / 'licenses').iterdir()):
        shutil.copy2(path, notices / path.name)
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--archives', type=Path, required=True, help='directory for the pinned source archives')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--jobs', type=int, default=os.cpu_count())
    args = parser.parse_args()
    if args.workspace.exists() or args.output.exists():
        raise SystemExit('use a fresh workspace and output directory')
    workspace = args.workspace.resolve()
    built = build(workspace, args.archives.resolve(), args.jobs)
    shutil.copytree(built, args.output / 'usr', symlinks=True)
    for path in (args.output / 'usr' / LIBDIR).glob('libgnutls.so.30.*'):
        subprocess.run(['strip', '--strip-unneeded', str(path)], check=True)
    licenses = args.output / 'licenses'
    licenses.mkdir()
    for name in LICENSES:
        shutil.copy2(workspace / 'gnutls' / name, licenses / name)
    for name in ('LICENSE', 'LICENSE.bsd'):
        shutil.copy2(workspace / 'leancrypto' / name, licenses / ('leancrypto-' + name))
    (args.output / 'gnutls.json').write_text(json.dumps(PIN, indent=2) + '\n')
    print(args.output)


if __name__ == '__main__':
    main()
