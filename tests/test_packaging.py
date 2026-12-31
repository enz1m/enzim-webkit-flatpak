import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'tools' / filename)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


runtime = module('runtime', 'runtime.py')
gstreamer_runtime = runtime.gstreamer_runtime
gnutls_runtime = runtime.gnutls_runtime
source_runtime = module('source_runtime', 'source_runtime.py')
installer = module('installer', 'install-app.py')


class PackagingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_nvcodec_requires_matching_source_and_binary(self):
        pin = json.loads((ROOT / 'native/wpe-source.json').read_text())
        source = pin['gstreamer_nvcodec']
        plugin = self.root / 'libgstnvcodec.so'
        plugin.write_bytes(b'plugin')
        args = SimpleNamespace(gstreamer_nvcodec_plugin=plugin)
        recipe = {'gstreamer_nvcodec': source}
        receipt = {'source': source, 'sha256': runtime.digest(plugin)}
        plugin.with_suffix('.json').write_text(json.dumps(receipt))
        self.assertEqual(source_runtime.verified_plugins(recipe, args), {'nvcodec': plugin})
        with self.assertRaisesRegex(ValueError, 'reviewed source pin'):
            source_runtime.verified_plugins(recipe, SimpleNamespace())
        with self.assertRaisesRegex(ValueError, 'build receipt'):
            source_runtime.verified_plugins({'gstreamer_nvcodec': pin['gstreamer_playback']}, args)
        plugin.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'build receipt'):
            source_runtime.verified_plugins(recipe, args)

    def test_nvcodec_cannot_be_omitted_from_a_pinned_runtime(self):
        pin = ROOT / 'native/wpe-source.json'
        source = json.loads(pin.read_text())
        required = ['lib/libWPEWebKit-2.0.so.1', 'lib/libWPEInjectedBundle.so',
                    'libexec/WPEWebProcess', 'libexec/WPENetworkProcess', 'libexec/WPEGPUProcess',
                    'lib/gstreamer-1.0/libgstplayback.so']
        manifest = {'source': source, 'files': dict.fromkeys(required, {})}
        (self.root / 'source-runtime.json').write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'lacks required'):
            runtime.verify_native(self.root, pin)
        del source['gstreamer_nvcodec']
        (self.root / 'source-runtime.json').write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'nvcodec plugin source'):
            runtime.verify_native(self.root, pin)

    def test_documented_runtime_refs_match_producer(self):
        config = json.loads((ROOT / 'manifests/platform.json').read_text())
        self.assertEqual(config['platform'], runtime.PLATFORM)
        self.assertEqual(config['sdk'], runtime.SDK)
        self.assertEqual(config['branch'], runtime.BRANCH)
        self.assertEqual(config['abi'], 1)
        self.assertEqual(config['prefix'], runtime.RUNTIME_PREFIX)

    def payload(self):
        manifest = {'schema': 1, 'abi': 1, 'branch': runtime.BRANCH, 'metadata': {}}
        for kind in ['platform', 'sdk']:
            component = self.root / kind
            (component / 'usr/lib').mkdir(parents=True)
            (component / 'usr/lib/engine').write_bytes(b'engine')
            (component / 'metadata').write_text(kind)
            manifest['metadata'][kind] = runtime.digest(component / 'metadata')
            manifest[kind + '_files'] = runtime.inventory(component / 'usr')
        (self.root / 'runtime-manifest.json').write_text(json.dumps(manifest))
        return manifest

    def test_driver_extensions_follow_the_base_branch(self):
        import configparser
        metadata = configparser.ConfigParser(interpolation=None)
        metadata.optionxform = str
        metadata.read_string('[Extension org.freedesktop.Platform.VAAPI.Intel]\ndirectory = a\n'
                             '[Extension org.freedesktop.Platform.amd]\ndirectory = b\n'
                             '[Extension org.freedesktop.Platform.GL]\nversions = 26.08;1.4\n')
        runtime.pin_driver_extensions(metadata)
        self.assertEqual(metadata['Extension org.freedesktop.Platform.VAAPI.Intel']['version'], runtime.BASE_VERSION)
        self.assertEqual(metadata['Extension org.freedesktop.Platform.amd']['version'], runtime.BASE_VERSION)
        self.assertNotIn('version', metadata['Extension org.freedesktop.Platform.GL'])
        self.assertFalse(metadata.has_section('Extension org.freedesktop.Platform.VAAPI.nvidia'))

    def test_gnutls_replaces_only_an_older_base_copy(self):
        def tree(root, version, symlink):
            libraries = root / 'lib/x86_64-linux-gnu'
            libraries.mkdir(parents=True)
            (libraries / symlink).write_bytes(b'\0' + version.encode() + b'\0')
            (libraries / 'libgnutls.so.30').symlink_to(symlink)

        pin = gnutls_runtime.PIN['version']
        built = self.root / 'built'
        tree(built / 'usr', pin, 'libgnutls.so.30.41.2')
        (built / 'licenses').mkdir()
        (built / 'licenses/COPYING').write_text('license')
        (built / 'usr/include').mkdir()
        (built / 'usr/include/gnutls.h').write_text('header')
        older, newer = self.root / 'older', self.root / 'newer'
        tree(older, '3.8.1', 'libgnutls.so.30.41.1')
        tree(newer, '3.99.0', 'libgnutls.so.30.42.0')
        gnutls_runtime.replace(older, built)
        libraries = older / gnutls_runtime.LIBDIR
        self.assertEqual({p.name for p in libraries.iterdir()}, {'libgnutls.so.30', 'libgnutls.so.30.41.2'})
        self.assertIn(pin.encode(), (libraries / 'libgnutls.so.30').read_bytes())
        self.assertFalse((older / 'include').exists())
        self.assertTrue((older / 'local/licenses/gnutls/COPYING').is_file())
        with self.assertRaisesRegex(ValueError, 'newer GnuTLS'):
            gnutls_runtime.replace(newer, built)

    def test_native_package_needs_the_pinned_libsoup(self):
        receipt = {'pin': runtime.soup_runtime.PIN, 'library_sha256': 'a' * 64}
        files = {'lib/libsoup-3.0.so.0': {'sha256': 'a' * 64}}
        self.assertEqual(runtime.verify_network({'files': files, 'libsoup': receipt}), receipt)
        older = dict(receipt, pin=dict(receipt['pin'], patches=receipt['pin']['patches'][:1]))
        for manifest in ({'files': files}, {'files': files, 'libsoup': older}):
            with self.assertRaisesRegex(ValueError, 'current pin'):
                runtime.verify_network(manifest)
        with self.assertRaisesRegex(ValueError, 'differs from its build receipt'):
            runtime.verify_network({'files': {'lib/libsoup-3.0.so.0': {'sha256': 'b' * 64}}, 'libsoup': receipt})

    def test_newer_gstreamer_replaces_only_what_the_base_ships(self):
        with tempfile.TemporaryDirectory() as temporary:
            usr, built = Path(temporary) / 'base', Path(temporary) / 'built'
            libraries = 'lib/x86_64-linux-gnu'
            for root, version in ((usr, 2806), (built / 'usr', 2810)):
                (root / libraries / 'gstreamer-1.0').mkdir(parents=True)
                (root / libraries / f'libgstbase-1.0.so.0.{version}.0').write_text(str(version))
                (root / libraries / 'libgstbase-1.0.so.0').symlink_to(f'libgstbase-1.0.so.0.{version}.0')
                (root / libraries / 'gstreamer-1.0/libgstisomp4.so').write_text(str(version))
            (usr / libraries / 'gstreamer-1.0/libgstpipewire.so').write_text('other project')
            (built / 'usr' / libraries / 'gstreamer-1.0/libgstnew.so').write_text('new')
            gstreamer_runtime.replace(usr, built)
            self.assertEqual({str(p.relative_to(usr / libraries)): p.read_text()
                              for p in (usr / libraries).rglob('*') if p.is_file()},
                             {'libgstbase-1.0.so.0': '2810', 'libgstbase-1.0.so.0.2810.0': '2810',
                              'gstreamer-1.0/libgstisomp4.so': '2810',
                              'gstreamer-1.0/libgstpipewire.so': 'other project'})
            (usr / libraries / 'gstreamer-1.0/libgstold.so').write_text('2806')
            with self.assertRaisesRegex(ValueError, 'lacks a plugin'):
                gstreamer_runtime.replace(usr, built)

    def test_verified_payload(self):
        expected = self.payload()
        self.assertEqual(runtime.verify_payload(self.root), expected)

    def test_payload_rejects_modified_added_deleted_and_mode_changed_files(self):
        self.payload()
        engine = self.root / 'platform/usr/lib/engine'
        for mutation in ['modified', 'added', 'deleted', 'mode']:
            with self.subTest(mutation=mutation):
                original = engine.read_bytes()
                mode = engine.stat().st_mode
                extra = engine.with_name('extra')
                if mutation == 'modified': engine.write_bytes(b'tampered')
                if mutation == 'added': extra.write_bytes(b'extra')
                if mutation == 'deleted': engine.unlink()
                if mutation == 'mode': engine.chmod(0o755)
                with self.assertRaises(ValueError): runtime.verify_payload(self.root)
                engine.write_bytes(original)
                engine.chmod(mode)
                extra.unlink(missing_ok=True)

    def test_payload_rejects_metadata_and_abi_changes(self):
        manifest = self.payload()
        (self.root / 'sdk/metadata').write_text('different runtime')
        with self.assertRaisesRegex(ValueError, 'metadata'): runtime.verify_payload(self.root)
        (self.root / 'sdk/metadata').write_text('sdk')
        manifest['abi'] = 999
        (self.root / 'runtime-manifest.json').write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'incompatible'): runtime.verify_payload(self.root)

    def test_local_component_symlinks_must_stay_inside_package(self):
        (self.root / 'escape').symlink_to('/etc/passwd')
        with self.assertRaisesRegex(ValueError, 'escapes'): runtime.inventory(self.root)

    def test_publication_requires_signing_and_https_corresponding_source(self):
        source = {'source_repository': 'https://example.org/project.git', 'source_commit': 'a' * 40}
        runtime.validate_publication(source, 'KEY')
        for changes, key in [({}, None), ({'source_commit': None}, 'KEY'),
                             ({'source_commit': 'main'}, 'KEY'),
                             ({'source_repository': 'http://example.org/repo'}, 'KEY'),
                             ({'source_repository': 'https://user:secret@example.org/repo'}, 'KEY')]:
            with self.subTest(changes=changes, key=key):
                with self.assertRaises(ValueError): runtime.validate_publication(source | changes, key)

    def cargo_messages(self):
        binary = self.root / 'executable'
        binary.write_bytes(b'app'); binary.chmod(0o755)
        guard = self.root / installer.GUARD
        guard.write_bytes(b'guard')
        return '\n'.join(json.dumps(item) for item in [
            {'reason': 'compiler-artifact', 'target': {'name': 'demo'}, 'executable': str(binary)},
            {'reason': 'build-script-executed', 'package_id': 'path+file:///project/crates/enzui-webkit#0.1.0',
             'env': [['ENZUI_WPE_EXTENSION_DIR', str(self.root)]]},
            {'reason': 'build-finished', 'success': True}])

    def test_installer_uses_exact_cargo_artifacts(self):
        messages = self.cargo_messages()
        prefix = self.root / 'app'
        installer.install(messages, 'demo', prefix)
        self.assertEqual((prefix / 'lib/wpe-extensions' / installer.GUARD).read_bytes(), b'guard')
        self.assertIn('/usr/local/bin/enzim-webkit-run --abi=1', (prefix / 'bin/demo').read_text())
        self.assertEqual((prefix / 'libexec/demo').read_bytes(), b'app')
        self.assertFalse((prefix / 'lib/libWPEWebKit-2.0.so.1').exists())

    def test_installer_refuses_missing_or_ambiguous_artifacts(self):
        messages = self.cargo_messages()
        with self.assertRaises(ValueError): installer.artifacts(messages, 'wrong-target')
        other = {'reason': 'build-script-executed', 'package_id': 'git+https://example.org/repo#enzui-webkit@0.1.0',
                 'env': [['ENZUI_WPE_EXTENSION_DIR', '/different-build']]}
        with self.assertRaises(ValueError): installer.artifacts(messages + '\n' + json.dumps(other), 'demo')
        with self.assertRaisesRegex(ValueError, 'failed'):
            installer.artifacts(messages + '\n' + json.dumps({'reason': 'build-finished', 'success': False}), 'demo')
        with self.assertRaisesRegex(ValueError, 'completed'):
            installer.artifacts('\n'.join(messages.splitlines()[:-1]), 'demo')
        (self.root / installer.GUARD).unlink()
        with self.assertRaises(ValueError): installer.artifacts(messages, 'demo')
        with self.assertRaises(ValueError): installer.install('', '../escape', self.root)

    def test_release_pin_rejects_superseded_engines(self):
        pin = ROOT / 'native/wpe-source.json'
        manifest = self.root / 'source-runtime.json'
        for commit in ('d8e67db4a0c8e0e09146871d0b06d0aa91625a0f',
                       'c4fec31cce55292933650882fcfe1aa11cc619e3',
                       '7d11c58b66de56876709f6250b379fa0928662e7',
                       'c9d60593ffc7b232f6ab4850482fa7415697b625',
                       '682a497b7d2c1b7bb7fad6c5a5811d7940655ae2',
                       'ff7057de44ecd6b5105a703f1a8b06d6ff753436',
                       '9952755bad8af0bde711d78be5c37e9150b05737',
                       '32e66c356b9295da450a8c84e623caeb8c16df8c'):
            with self.subTest(commit=commit):
                manifest.write_text(json.dumps({'source': {'source_commit': commit}}))
                with self.assertRaisesRegex(ValueError, 'source does not match'):
                    runtime.verify_native(self.root, pin)

    def test_native_pin_and_unverified_files_are_rejected(self):
        names = ['lib/libWPEWebKit-2.0.so.1', 'lib/libWPEInjectedBundle.so',
                 'libexec/WPEWebProcess', 'libexec/WPENetworkProcess', 'libexec/WPEGPUProcess']
        files = {}
        for name in names:
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'native')
            files[name] = {'sha256': runtime.digest(path)}
        (self.root / 'source-runtime.json').write_text(json.dumps({'source': {'source_commit': 'a'*40}, 'files': files}))
        pin = self.root / 'pin.json'
        pin.write_text(json.dumps({'source_commit': 'a'*40}))
        runtime.verify_native(self.root, pin)
        (self.root / 'lib/unverified.so').write_bytes(b'extra')
        with self.assertRaisesRegex(ValueError, 'unverified'): runtime.verify_native(self.root, pin)
        (self.root / 'lib/unverified.so').unlink()
        pin.write_text(json.dumps({'source_commit': 'b'*40}))
        with self.assertRaisesRegex(ValueError, 'source'): runtime.verify_native(self.root, pin)


class LauncherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temporary.name)
        (cls.root / 'bin').mkdir()
        (cls.root / 'share/enzim-webkit').mkdir(parents=True)
        flags = subprocess.check_output(['pkg-config', '--cflags', '--libs', 'glib-2.0'], text=True).split()
        cls.binary = cls.root / 'bin/enzim-webkit-run'
        subprocess.run(['cc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', str(ROOT / 'src/enzim-webkit-run.c'), '-o', str(cls.binary), *flags], check=True)

    @classmethod
    def tearDownClass(cls): cls.temporary.cleanup()

    def run_launcher(self, cpu='x86-64', abi='1'):
        (self.root / 'share/enzim-webkit/runtime.ini').write_text('[Runtime]\nAbi=1\nVersion=test\nCpu=' + cpu + '\n')
        return subprocess.run([self.binary, '--abi=' + abi, '--', '/usr/bin/true'], capture_output=True, text=True)

    def test_incompatible_abi_fails_before_application_launch(self):
        result = self.run_launcher(abi='999')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('ABI', result.stderr)

    def test_unknown_cpu_fails_before_application_launch(self):
        result = self.run_launcher(cpu='unsupported')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('CPU', result.stderr)

    def test_non_flatpak_launch_is_refused(self):
        if Path('/.flatpak-info').exists(): self.skipTest('requires host execution')
        result = self.run_launcher()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('requires a Flatpak', result.stderr)

    def test_probe_cache_key_stability_invalidation_and_validation(self):
        flags = subprocess.check_output(['pkg-config', '--cflags', '--libs', 'glib-2.0'], text=True).split()
        harness = self.root / 'probe_cache_test.c'
        harness.write_text(
            '#define main launcher_main\n'
            f'#include "{ROOT / "src/enzim-webkit-run.c"}"\n'
            '#undef main\n'
            '#include <assert.h>\n'
            'int main(int argc, char **argv) {\n'
            '    assert(argc == 2);\n'
            '    char *p = g_build_filename(argv[1], "enzim-webkit", "stamp.ok", NULL);\n'
            '    assert(!probe_cache_valid(p));\n'
            '    probe_cache_record(p);\n'
            '    assert(probe_cache_valid(p));\n'
            '    char *link_p = g_build_filename(argv[1], "enzim-webkit", "link.ok", NULL);\n'
            '    assert(symlink(p, link_p) == 0);\n'
            '    assert(!probe_cache_valid(link_p));\n'
            '    assert(chmod(p, 0620) == 0);\n'
            '    assert(!probe_cache_valid(p));\n'
            '    assert(chmod(p, 0600) == 0);\n'
            '    assert(probe_cache_valid(p));\n'
            '    assert(g_file_set_contents(p, "no\\n", 3, NULL));\n'
            '    assert(chmod(p, 0600) == 0);\n'
            '    assert(!probe_cache_valid(p));\n'
            '    g_setenv("XDG_CACHE_HOME", argv[1], TRUE);\n'
            '    char *boot1 = g_build_filename(argv[1], "boot1", NULL);\n'
            '    char *boot2 = g_build_filename(argv[1], "boot2", NULL);\n'
            '    char *info1 = g_build_filename(argv[1], "info1", NULL);\n'
            '    char *info1_copy = g_build_filename(argv[1], "info1_copy", NULL);\n'
            '    char *info_app = g_build_filename(argv[1], "info_app", NULL);\n'
            '    char *info_rt = g_build_filename(argv[1], "info_rt", NULL);\n'
            '    char *info_ext = g_build_filename(argv[1], "info_ext", NULL);\n'
            '    char *spawn1 = g_build_filename(argv[1], "spawn1", NULL);\n'
            '    char *spawn2 = g_build_filename(argv[1], "spawn2", NULL);\n'
            '    const char *base_info = "[Instance]\\napp-commit=aaa\\nruntime-commit=bbb\\nruntime-extensions=ext1\\napp-extensions=aext1\\n";\n'
            '    assert(g_file_set_contents(boot1, "boot-uuid-1\\n", -1, NULL));\n'
            '    assert(g_file_set_contents(boot2, "boot-uuid-2\\n", -1, NULL));\n'
            '    assert(g_file_set_contents(info1, base_info, -1, NULL));\n'
            '    assert(g_file_set_contents(info1_copy, base_info, -1, NULL));\n'
            '    assert(g_file_set_contents(info_app, "[Instance]\\napp-commit=ccc\\nruntime-commit=bbb\\nruntime-extensions=ext1\\napp-extensions=aext1\\n", -1, NULL));\n'
            '    assert(g_file_set_contents(info_rt, "[Instance]\\napp-commit=aaa\\nruntime-commit=ddd\\nruntime-extensions=ext1\\napp-extensions=aext1\\n", -1, NULL));\n'
            '    assert(g_file_set_contents(info_ext, "[Instance]\\napp-commit=aaa\\nruntime-commit=bbb\\nruntime-extensions=ext2\\napp-extensions=aext1\\n", -1, NULL));\n'
            '    assert(g_file_set_contents(spawn1, "elf-v1", -1, NULL));\n'
            '    assert(g_file_set_contents(spawn2, "elf-v2", -1, NULL));\n'
            '    char *k1 = probe_cache_path_from("1", "0.1.12", boot1, info1, spawn1);\n'
            '    char *k1_copy = probe_cache_path_from("1", "0.1.12", boot1, info1_copy, spawn1);\n'
            '    char *k_app = probe_cache_path_from("1", "0.1.12", boot1, info_app, spawn1);\n'
            '    char *k_rt = probe_cache_path_from("1", "0.1.12", boot1, info_rt, spawn1);\n'
            '    char *k_ext = probe_cache_path_from("1", "0.1.12", boot1, info_ext, spawn1);\n'
            '    char *k_boot = probe_cache_path_from("1", "0.1.12", boot2, info1, spawn1);\n'
            '    char *k_spawn = probe_cache_path_from("1", "0.1.12", boot1, info1, spawn2);\n'
            '    char *k_ver = probe_cache_path_from("1", "0.1.13", boot1, info1, spawn1);\n'
            '    assert(k1 && k1_copy && strcmp(k1, k1_copy) == 0);\n'
            '    assert(k_app && strcmp(k1, k_app) != 0);\n'
            '    assert(k_rt && strcmp(k1, k_rt) != 0);\n'
            '    assert(k_ext && strcmp(k1, k_ext) != 0);\n'
            '    assert(k_boot && strcmp(k1, k_boot) != 0);\n'
            '    assert(k_spawn && strcmp(k1, k_spawn) != 0);\n'
            '    assert(k_ver && strcmp(k1, k_ver) != 0);\n'
            '    g_free(k1); g_free(k1_copy); g_free(k_app); g_free(k_rt); g_free(k_ext); g_free(k_boot); g_free(k_spawn); g_free(k_ver);\n'
            '    g_free(boot1); g_free(boot2); g_free(info1); g_free(info1_copy); g_free(info_app); g_free(info_rt); g_free(info_ext); g_free(spawn1); g_free(spawn2);\n'
            '    g_free(link_p);\n'
            '    g_free(p);\n'
            '    return 0;\n'
            '}\n'
        )
        exe = self.root / 'probe_cache_test'
        subprocess.run(['cc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', str(harness), '-o', str(exe), *flags], check=True)
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([str(exe), tmp], check=True)


if __name__ == '__main__': unittest.main()
