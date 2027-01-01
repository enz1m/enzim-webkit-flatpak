#!/usr/bin/env python3
"""Prepare and export shared WebKit Flatpak Platform and SDK images."""
import argparse
import configparser
import hashlib
import json
import os
import platform as host_platform
from pathlib import Path
import re
import shutil
import stat
import subprocess
from urllib.parse import urlparse

import gnutls_runtime
import soup_runtime
import gstreamer_runtime

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = 'dev.enzim.WebKit.Platform'
SDK = 'dev.enzim.WebKit.Sdk'
RUNTIME_PREFIX = '/usr/local'
SDK_PREFIX = '/usr/local'
BASE_VERSION = '26.08'
BRANCH = BASE_VERSION + '-1'
CORE_LIBRARIES = ('libc.so', 'libstdc++', 'libgcc_s', 'libEGL', 'libGL', 'libgbm', 'libdrm', 'libvulkan')


def execute(command, **options):
    return subprocess.run([str(x) for x in command], check=True, **options)


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def copy_directory(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    execute(['cp', '-a', '--reflink=auto', source, destination])


def verify_native(directory, pin_path):
    manifest = json.loads((directory / 'source-runtime.json').read_text())
    pin = json.loads(pin_path.read_text())
    if manifest['source']['source_commit'] not in [pin['source_commit'], *pin.get('compatible_build_commits', [])]:
        raise ValueError('native package source does not match the requested pin')
    required = {'lib/libWPEWebKit-2.0.so.1', 'lib/libWPEInjectedBundle.so'}
    for name in ('playback', 'nvcodec'):
        key = 'gstreamer_' + name
        if pin.get(key) != manifest['source'].get(key):
            raise ValueError(name + ' plugin source does not match the requested pin')
        if pin.get(key):
            required.add(f'lib/gstreamer-1.0/libgst{name}.so')
    required.update('libexec/' + p for p in ('WPEWebProcess', 'WPENetworkProcess', 'WPEGPUProcess'))
    if not required <= manifest['files'].keys():
        raise ValueError('native package lacks required libraries or helper processes')
    for name, record in manifest['files'].items():
        path = directory / name
        if Path(name).is_absolute() or '..' in Path(name).parts or not path.resolve().is_relative_to(directory):
            raise ValueError('native manifest path escapes its package')
        if 'link' in record:
            target = str(path.resolve().relative_to(directory))
            if (not path.is_symlink() or os.readlink(path) != record['link']
                    or target not in manifest['files'] or not path.resolve().is_file()):
                raise ValueError('native package alias changed: ' + name)
        elif path.is_symlink() or digest(path) != record['sha256']:
            raise ValueError('native package file changed: ' + name)
    for name in ['lib', 'libexec', 'share', 'licenses']:
        for path in (directory / name).rglob('*'):
            if (path.is_file() or path.is_symlink()) and str(path.relative_to(directory)) not in manifest['files']:
                raise ValueError('unverified native package file: ' + str(path.relative_to(directory)))
    return manifest


def verify_network(manifest):
    """Refuse a native package whose libsoup is not the build that native/libsoup.json pins."""
    receipt = manifest.get('libsoup') or {}
    if receipt.get('pin') != soup_runtime.PIN:
        raise ValueError('native package has no libsoup built from the current pin; run tools/soup_runtime.py and package it again')
    library = manifest['files'].get('lib/libsoup-3.0.so.0', {}).get('sha256')
    if not library or library != receipt.get('library_sha256'):
        raise ValueError('the libsoup in the native package differs from its build receipt')
    return receipt


def inventory(directory, check_links=True):
    result = {}
    for path in sorted(directory.rglob('*')):
        if path.is_symlink():
            if check_links and not path.resolve().is_relative_to(directory):
                raise ValueError('package symlink escapes its directory: ' + str(path))
            result[str(path.relative_to(directory))] = {'link': os.readlink(path)}
        elif path.is_file():
            result[str(path.relative_to(directory))] = {
                'sha256': digest(path), 'mode': stat.S_IMODE(path.stat().st_mode)}
        elif not path.is_dir():
            raise ValueError('unsupported package file type: ' + str(path))
    return result


def sdk_run(command, *access, runtime='org.freedesktop.Sdk'):
    return execute(['flatpak', 'run', '--no-documents-portal', *('--filesystem=' + str(path) for path in access),
                    '--command=sh', runtime + '//' + BASE_VERSION,
                    '-c', command[0], 'sh', *command[1:]], capture_output=True, text=True, timeout=90)


def add_dependencies(platform, access, gstreamer, gnutls):
    # The runtime ships these libraries instead of the base's, so check against them.
    libraries = ':'.join([f'{platform}/lib', *(f'{built}/usr/{gstreamer_runtime.LIBDIR}' for built in (gstreamer, gnutls))])
    seeds = [platform / 'lib/libWPEWebKit-2.0.so.1', platform / 'lib/libWPEInjectedBundle.so',
             *sorted((platform / 'libexec').iterdir())]
    seeds.extend(sorted((platform / 'lib/gstreamer-1.0').glob('libgst*.so')))
    added = []
    for _ in range(12):
        result = sdk_run(['libraries=$1; shift; LD_LIBRARY_PATH="$libraries" ldd -r "$@" 2>&1', libraries, *map(str, seeds)], access, gstreamer, gnutls,
                         runtime='org.freedesktop.Platform')
        missing = set(re.findall(r'^\s*(\S+)\s+=> not found', result.stdout, re.M))
        if not missing:
            failures = [s for s in result.stdout.splitlines() if 'not found' in s or 'undefined symbol:' in s]
            if failures:
                raise ValueError('platform ABI mismatch: ' + '\n'.join(failures))
            return added
        for name in sorted(missing):
            if name.startswith(CORE_LIBRARIES):
                raise ValueError('incompatible base platform library: ' + name)
            source = Path('/usr/lib') / name
            if not source.is_file():
                raise ValueError('provide the missing native dependency: ' + name)
            shutil.copy2(source.resolve(), platform / 'lib' / name)
            package = subprocess.check_output(['pacman', '-Qqo', str(source.resolve())], text=True).strip()
            version = subprocess.check_output(['pacman', '-Q', package], text=True).strip()
            notice = Path('/usr/share/licenses') / package
            if notice.is_dir() and not (platform / 'licenses/dependencies' / package).exists():
                copy_directory(notice, platform / 'licenses/dependencies' / package)
            added.append({'library': name, 'package': version})
    raise ValueError('dependency closure did not converge')


# Extension points the base declares without a version follow the runtime's
# own branch, which has no such extensions; the drivers exist for the base's.
DRIVER_EXTENSIONS = ('org.freedesktop.Platform.VAAPI.Intel', 'org.freedesktop.Platform.VAAPI.nvidia',
                     'org.freedesktop.Platform.amd')


def pin_driver_extensions(metadata):
    for name in DRIVER_EXTENSIONS:
        section = 'Extension ' + name
        if metadata.has_section(section) and not {'version', 'versions'} & set(metadata[section]):
            metadata[section]['version'] = BASE_VERSION


def compose_base(output, kind, engine, headers, gstreamer, gnutls):
    parent = 'org.freedesktop.' + ('Platform' if kind == 'platform' else 'Sdk')
    identity = PLATFORM if kind == 'platform' else SDK
    location = Path(subprocess.check_output(['flatpak', 'info', '--show-location', parent + '//' + BASE_VERSION], text=True).strip())
    base_commit = subprocess.check_output(['flatpak', 'info', '--show-commit', parent + '//' + BASE_VERSION], text=True).strip()
    directory = output / kind
    directory.mkdir()
    (directory / 'files').mkdir()
    copy_directory(location / 'files', directory / 'usr')
    media = gstreamer_runtime.replace(directory / 'usr', gstreamer)
    local = directory / 'usr/local'
    if local.exists() and any(local.iterdir()):
        raise ValueError('base runtime already contains files in /usr/local')
    local.mkdir(exist_ok=True)
    execute(['cp', '-a', '--reflink=auto', str(engine) + '/.', local])
    (local / 'libexec/wpe-webkit-2.0').symlink_to('.')
    tls = gnutls_runtime.replace(directory / 'usr', gnutls)
    if kind == 'sdk':
        execute(['cp', '-a', '--reflink=auto', str(headers) + '/.', local])
    metadata = configparser.ConfigParser(interpolation=None)
    metadata.optionxform = str
    metadata.read(location / 'metadata')
    metadata['Runtime'] = {'name': identity, 'runtime': PLATFORM + '/x86_64/' + BRANCH,
                           'sdk': SDK + '/x86_64/' + BRANCH}
    metadata['Environment']['LD_LIBRARY_PATH'] = RUNTIME_PREFIX + '/lib'
    metadata['Environment']['GST_PLUGIN_PATH_1_0'] = RUNTIME_PREFIX + '/lib/gstreamer-1.0'
    metadata['Environment']['PKG_CONFIG_PATH'] = SDK_PREFIX + '/lib/pkgconfig:/app/lib/pkgconfig'
    if kind == 'sdk':
        metadata['Extension org.freedesktop.Sdk.Extension']['version'] = BASE_VERSION
    pin_driver_extensions(metadata)
    with (directory / 'metadata').open('w') as f:
        metadata.write(f)
    return {'ref': parent + '/x86_64/' + BASE_VERSION, 'commit': base_commit, 'gstreamer_files': media,
            'gnutls_files': tls}


def prepare(args):
    if host_platform.machine() != 'x86_64':
        raise ValueError('this producer currently supports x86_64 only')
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?', args.version):
        raise ValueError('version must be a semantic version without whitespace')
    source = args.native_runtime.resolve()
    output = args.output.resolve()
    manifest = verify_native(source, args.source_pin.resolve())
    libsoup = verify_network(manifest)
    gstreamer = args.gstreamer.resolve()
    gstreamer_runtime.verify(gstreamer)
    gnutls = args.gnutls.resolve()
    gnutls_runtime.verify(gnutls)
    if output.exists():
        raise ValueError('output already exists; select a fresh output directory')
    output.mkdir(parents=True)
    platform = output / 'engine'
    sdk = output / 'headers'
    platform.mkdir(parents=True)
    sdk.mkdir(parents=True)
    for name in ['lib', 'libexec', 'share', 'licenses']:
        if (source / name).is_dir():
            copy_directory(source / name, platform / name)
    dependencies = add_dependencies(platform, output, gstreamer, gnutls)
    sysroot = output / 'sysroot'
    execute(['cmake', '--install', args.webkit_build.resolve(), '--component', 'Development'],
            env=dict(os.environ, DESTDIR=str(sysroot)), stdout=subprocess.DEVNULL)
    installed = sysroot / 'usr/local'
    copy_directory(installed / 'include', sdk / 'include')
    copy_directory(Path('/usr/include/wpe-1.0'), sdk / 'include/wpe-1.0')
    pc = sdk / 'lib/pkgconfig'
    pc.mkdir(parents=True)
    paths = [*sorted((installed / 'lib/pkgconfig').glob('*.pc')), Path('/usr/lib/pkgconfig/wpe-1.0.pc')]
    for path in paths:
        text = path.read_text()
        text = re.sub(r'^prefix=.*$', 'prefix=' + SDK_PREFIX, text, flags=re.M)
        text = re.sub(r'^libdir=.*$', 'libdir=' + RUNTIME_PREFIX + '/lib', text, flags=re.M)
        text = re.sub(r'^includedir=.*$', 'includedir=${prefix}/include', text, flags=re.M)
        text = re.sub(r'^moduledir=.*$', 'moduledir=' + RUNTIME_PREFIX + '/lib/wpe-platform-2.0/modules', text, flags=re.M)
        (pc / path.name).write_text(text)
    alias = platform / 'lib/libwpe-1.0.so'
    if not alias.exists():
        alias.symlink_to('libwpe-1.0.so.1')
    (platform / 'bin').mkdir()
    launcher = platform / 'bin/enzim-webkit-run'
    compiler_source = output / 'enzim-webkit-run.c'
    shutil.copy2(ROOT / 'src/enzim-webkit-run.c', compiler_source)
    sdk_run(['exec cc -std=c11 -O2 -march=x86-64 -Wall -Wextra -Werror "$1" -o "$2" $(pkg-config --cflags --libs glib-2.0)', str(compiler_source), str(launcher)], output)
    flags = manifest.get('build_options', {}).get('CMAKE_CXX_FLAGS', '')
    match = re.search(r'(?:^|\s)-march=(\S+)', flags)
    cpu = match.group(1) if match else 'x86-64'
    if cpu not in ['x86-64', 'x86-64-v2', 'x86-64-v3']:
        raise ValueError('unsupported CPU target: ' + cpu)
    info = platform / 'share/enzim-webkit'
    info.mkdir(parents=True)
    (info / 'runtime.ini').write_text('[Runtime]\nAbi=1\nVersion=' + args.version + '\nCpu=' + cpu + '\n')
    with (info / 'runtime.ini').open('a') as descriptor:
        descriptor.write('SourceCommit=' + manifest['source']['source_commit'] + '\n')
    (info / 'sources.json').write_text(json.dumps({
        'native_source_commit': manifest['source']['source_commit'],
        'source_repository': args.source_repository, 'source_commit': args.source_commit,
        'private_dependencies': dependencies,
    }, indent=2) + '\n')
    (platform / 'NOTICE.md').write_text('WebKit and native dependencies retain their upstream licenses.\nSee licenses/ and the source references in runtime-manifest.json.\n')
    inventory(platform)
    inventory(sdk)
    bases = {kind: compose_base(output, kind, platform, sdk, gstreamer, gnutls) for kind in ['platform', 'sdk']}
    details = {'schema': 1, 'abi': 1, 'version': args.version, 'branch': BRANCH, 'architecture': 'x86_64',
               'base_runtime': 'org.freedesktop.Platform//' + BASE_VERSION, 'cpu': cpu,
               'native_source_commit': manifest['source']['source_commit'],
               'pgo': '-fprofile-use=' in flags or manifest.get('build_options', {}).get('USE_PGO_PROFILE') == 'ON', 'lto': manifest.get('build_options', {}).get('LTO_MODE'),
               'source_repository': args.source_repository, 'source_commit': args.source_commit,
               'private_dependencies': dependencies, 'gstreamer': gstreamer_runtime.PIN,
               'gnutls': gnutls_runtime.PIN, 'libsoup': libsoup, 'bases': bases,
               'metadata': {kind: digest(output / kind / 'metadata') for kind in ['platform', 'sdk']},
               'platform_files': inventory(output / 'platform/usr', check_links=False),
               'sdk_files': inventory(output / 'sdk/usr', check_links=False)}
    (output / 'runtime-manifest.json').write_text(json.dumps(details, indent=2) + '\n')
    shutil.rmtree(sysroot)
    shutil.rmtree(platform)
    shutil.rmtree(sdk)
    compiler_source.unlink()
    print(json.dumps({k: details[k] for k in ['version', 'branch', 'cpu', 'pgo', 'native_source_commit']}, indent=2))


def verify_payload(payload):
    manifest = json.loads((payload / 'runtime-manifest.json').read_text())
    if not (payload / 'platform/usr').is_dir() or not (payload / 'sdk/usr').is_dir():
        raise ValueError('missing runtime payload component')
    if manifest.get('schema') != 1 or manifest.get('abi') != 1 or manifest.get('branch') != BRANCH:
        raise ValueError('incompatible runtime manifest')
    for component in ['platform', 'sdk']:
        if digest(payload / component / 'metadata') != manifest['metadata'][component]:
            raise ValueError(component + ' metadata differs from its verified manifest')
        actual = inventory(payload / component / 'usr', check_links=False)
        if actual != manifest[component + '_files']:
            raise ValueError(component + ' payload differs from its verified manifest')
    return manifest


def validate_publication(manifest, key):
    source_url = manifest.get('source_repository') or ''
    if any(ord(c) < 32 for c in source_url):
        raise ValueError('source repository URL contains control characters')
    repository = urlparse(source_url)
    if not key or repository.scheme != 'https' or not repository.netloc or repository.username or repository.password:
        raise ValueError('publishing requires a signing key and an HTTPS corresponding-source repository')
    if not re.fullmatch(r'[0-9a-f]{40}', manifest.get('source_commit') or ''):
        raise ValueError('publishing requires the corresponding-source Git commit')


def export(args):
    payload = args.payload.resolve()
    manifest = verify_payload(payload)
    if not args.local_test:
        validate_publication(manifest, args.gpg_key)
    for component in ['platform', 'sdk']:
        command = ['flatpak', 'build-export', '--runtime']
        if args.gpg_key:
            command.append('--gpg-sign=' + args.gpg_key)
        execute([*command, args.repo.resolve(), payload / component, BRANCH], stdout=subprocess.DEVNULL)
    update = ['flatpak', 'build-update-repo']
    if args.gpg_key:
        update.append('--gpg-sign=' + args.gpg_key)
    execute([*update, args.repo.resolve()], stdout=subprocess.DEVNULL)
    print('Exported shared Platform and SDK to', args.repo)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest='command', required=True)
    prep = commands.add_parser('prepare')
    prep.add_argument('--native-runtime', type=Path, required=True)
    prep.add_argument('--source-pin', type=Path, required=True)
    prep.add_argument('--gstreamer', type=Path, required=True, help='output of gstreamer_runtime.py')
    prep.add_argument('--gnutls', type=Path, required=True, help='output of gnutls_runtime.py')
    prep.add_argument('--webkit-build', type=Path, required=True)
    prep.add_argument('--output', type=Path, required=True)
    prep.add_argument('--version', required=True)
    prep.add_argument('--source-repository')
    prep.add_argument('--source-commit')
    exp = commands.add_parser('export')
    exp.add_argument('--payload', type=Path, required=True)
    exp.add_argument('--repo', type=Path, required=True)
    exp.add_argument('--gpg-key')
    exp.add_argument('--local-test', action='store_true')
    verify = commands.add_parser('verify')
    verify.add_argument('--payload', type=Path, required=True)
    args = p.parse_args()
    try:
        if args.command == 'prepare':
            prepare(args)
        elif args.command == 'export':
            export(args)
        else:
            verify_payload(args.payload.resolve())
            print('Payload verified')
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        p.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
