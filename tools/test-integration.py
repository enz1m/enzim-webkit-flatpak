#!/usr/bin/env python3
"""Test two real applications and a signed engine update in an isolated installation.

Requires both prepared payloads, a successful flatpak_probe Cargo JSON build,
a local test signing key in GNUPGHOME, and the matching SDK installed for staging.
"""
import argparse
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import runtime

spec = importlib.util.spec_from_file_location('installer', ROOT / 'tools/install-app.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


def run(command, env, **kwargs):
    return subprocess.run([str(item) for item in command], env=env, check=True,
                          capture_output=True, text=True, timeout=180, **kwargs)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--baseline', type=Path, required=True)
    p.add_argument('--upgrade', type=Path, required=True)
    p.add_argument('--cargo-messages', type=Path, required=True)
    p.add_argument('--media-fixture', type=Path, required=True)
    p.add_argument('--work', type=Path, required=True)
    p.add_argument('--gpg-key', required=True)
    p.add_argument('--sdk-installation', type=Path)
    p.add_argument('--min-free-space-percent', type=int, default=3)
    args = p.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    installation, repo = work / 'installation', work / 'repo'
    env = dict(os.environ, FLATPAK_USER_DIR=str(installation))
    build_env = dict(os.environ)
    if args.sdk_installation:
        build_env['FLATPAK_USER_DIR'] = str(args.sdk_installation.resolve())
    messages = args.cargo_messages.read_text()
    results = {'branch': runtime.BRANCH, 'phases': [], 'negative_controls': {}}
    public_key = work / 'test-key.gpg'
    public_key.write_bytes(subprocess.check_output(['gpg', '--batch', '--export', '--', args.gpg_key]))

    def configure_space(directory):
        run(['ostree', '--repo=' + str(directory), 'config', 'set',
             'core.min-free-space-percent', args.min_free_space_percent], env)

    run(['ostree', 'init', '--mode=archive', '--repo=' + str(repo)], env)
    configure_space(repo)
    # Bootstrap the isolated installation without altering any configured remote.
    run(['flatpak', '--user', 'remote-add', '--gpg-import=' + str(public_key), 'enzim-test', str(repo)], env)
    configure_space(installation / 'repo')
    apps = []
    for suffix in ['A', 'B', 'MissingGuard']:
        identity = 'dev.enzim.WebKit.Demo' + suffix
        stage = work / identity
        run(['flatpak', 'build-init', stage, identity, runtime.SDK, runtime.PLATFORM, runtime.BRANCH], build_env)
        installer.install(messages, 'flatpak_probe', stage / 'files')
        share = stage / 'files/share/enzim-webkit-test'
        share.mkdir(parents=True)
        (share / 'media.html').write_bytes(args.media_fixture.read_bytes())
        if suffix == 'MissingGuard':
            (stage / 'files/lib/wpe-extensions' / installer.GUARD).unlink()
        assert not list((stage / 'files').rglob('libWPEWebKit*')), 'engine was bundled per app'
        run(['flatpak', 'build-finish', '--command=flatpak_probe', '--share=network', '--device=dri', stage], build_env)
        run(['flatpak', 'build-export', '--gpg-sign=' + args.gpg_key, repo, stage, 'test'], env)
        apps.append(identity)

    def invoke(identity, arguments=(), options=(), expected_error=None):
        command = ['dbus-run-session', '--', 'flatpak', 'run', '--no-documents-portal', *options,
                   identity + '//test', *arguments]
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=90)
        label = identity.rsplit('.', 1)[-1] + '-' + str(len(list(work.glob('run-*.log'))))
        (work / ('run-' + label + '.log')).write_text(result.stdout + result.stderr)
        if expected_error:
            if result.returncode == 0 or expected_error not in result.stdout + result.stderr:
                raise RuntimeError('negative control did not refuse as expected: ' + label)
            return True
        if result.returncode:
            raise RuntimeError('application failed: ' + label + '; see its run log')
        line = next(line for line in result.stdout.splitlines() if line.startswith('FLATPAK_RESULT '))
        return json.loads(line.removeprefix('FLATPAK_RESULT '))

    for phase, payload in [('baseline', args.baseline), ('upgrade', args.upgrade)]:
        args_export = argparse.Namespace(payload=payload, repo=repo, gpg_key=args.gpg_key, local_test=True)
        # Keep export progress out of the JSON result.
        with contextlib.redirect_stdout(sys.stderr): runtime.export(args_export)
        if phase == 'baseline':
            run(['flatpak', '--user', 'install', '-y', '--noninteractive', 'enzim-test', *[app + '//test' for app in apps]], env)
        else:
            run(['flatpak', '--user', 'update', '-y', '--noninteractive', runtime.PLATFORM + '//' + runtime.BRANCH], env)
        runs = [invoke(app, ['--https', '--media-fixture', '/app/share/enzim-webkit-test/media.html'] + (['--deferred'] if index else []))
                for index, app in enumerate(apps[:2])]
        assert runs[0]['data_home'] != runs[1]['data_home'], 'application storage is shared'
        assert runs[0]['engine_device'] == runs[1]['engine_device'] and runs[0]['engine_inode'] == runs[1]['engine_inode']
        receipt = json.loads((payload / 'runtime-manifest.json').read_text())
        assert all(result['version'] == receipt['version'] for result in runs)
        assert all(result['https'] and result['webm'] and result['javascript'] for result in runs)
        commits = {app: run(['flatpak', '--user', 'info', '--show-commit', app + '//test'], env).stdout.strip() for app in apps[:2]}
        results['phases'].append({'phase': phase, 'engine_source': receipt['native_source_commit'], 'apps': runs, 'app_commits': commits})
        print('Passed ' + phase + ': two apps, one engine; HTML, JavaScript, HTTPS, WebM and renderer isolation', file=sys.stderr)

    before, after = results['phases']
    assert before['app_commits'] == after['app_commits'], 'engine update rebuilt or replaced applications'
    assert before['engine_source'] != after['engine_source'], 'test must update actual engine source'
    assert before['apps'][0]['engine_inode'] != after['apps'][0]['engine_inode'], 'test must replace engine binary'
    controls = results['negative_controls']
    controls['wrong_application_identity'] = invoke(apps[0], ['--wrong-identity'], expected_error='does not match the Flatpak application')
    controls['unregistered_flatpak'] = invoke(apps[0], ['--without-flatpak-registration'], expected_error='BubblewrapNotUsedInContainer')
    controls['missing_guard'] = invoke(apps[2], expected_error='credential guard module unavailable')
    controls['wrong_abi'] = invoke(apps[0], ['--abi=999', '--', '/usr/bin/true'],
                                  ['--command=/usr/local/bin/enzim-webkit-run'], expected_error='ABI versions do not match')
    controls['disabled_sandbox'] = invoke(apps[0], options=['--env=WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1'], expected_error='sandbox disabling is not supported')
    controls['unavailable_portal'] = invoke(apps[0], options=['--no-session-bus'], expected_error='Flatpak renderer isolation is unavailable')
    results['signed_installation'] = True
    results['application_commits_unchanged'] = True
    (work / 'results.json').write_text(json.dumps(results, indent=2) + '\n')
    print(json.dumps(results, indent=2))


if __name__ == '__main__': main()
