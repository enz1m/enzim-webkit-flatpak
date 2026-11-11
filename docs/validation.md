# Alpha packaging validation

Validated on 9 November 2026 on Linux x86-64-v3 with Flatpak 1.18.0,
Freedesktop Platform/SDK 26.08 and the Rust SDK extension's compiler 1.98.0.
The native packages use O3, ThinLTO and PGO. Both main WebKit library hashes
were unchanged by packaging.

| Phase | Native source | Version | Shared engine inode in both apps |
|---|---|---|---|
| Baseline | `5506988bf362d559080de762ff7fd418bf151e51` | `0.1.0-alpha.1` | `664772514` |
| Upgrade | `8a7f5b63514e193eefa0cc30a7784beb875c8cf6` | `0.1.0-alpha.2` | `664845707` |

The library SHA-256 values were respectively
`467b482314e3cad9fb7af69cdae17245796b3edb227d8c6f357331a473053db7` and
`7a3667d0bf747c5cee53fa5459eaf9b3592e671789b09358b335852b823a50f7`.

Two independently installed apps each rendered a 640×480 page with the expected
RGBA marker `[24,180,80,255]`, evaluated JavaScript, loaded a certificate-validated
HTTPS page and decoded a generated VP8/WebM video with a 64px frame. One app used
ordinary session construction and the other deferred profiled construction.
They used separate application data directories. Their identical engine inode in
each phase proved shared file deployment; the inode changed during the update.

The signed Platform dependency was installed automatically when installing the
apps. The compatible engine update changed neither application commit. A third
consumer compiled against the final exported SDK and passed deferred startup,
HTTPS, video, JavaScript and rendering. Rolling the signed Platform back to the
previous commit and restoring the updated commit both passed.

All six integration failure controls refused startup: mismatched app identity,
unregistered Flatpak host, missing credential guard, incompatible ABI, disabled
sandbox and unavailable session portal. Application identity validation also
rejected invalid IDs, changes to an existing ID and registration after native
initialization. Renderer attestation verified helper inode, exact application and
runtime deployments, distinct mount/PID/network namespaces, seccomp and
no-new-privileges. The tests use a disposable signing key and isolated installation.

Package verification tests cover native source pins, added/unverified files,
changed/deleted files, modes, metadata, escaping aliases, missing/ambiguous Cargo
artifacts, failed/incomplete Cargo builds and source/signing publication gates.
The launcher tests reject unsupported CPU descriptors, wrong ABI and non-Flatpak
execution. The generated remote descriptor's embedded public key was checked.

| Check | Result |
|---|---|
| Packaging/launcher unit tests | 12 passed |
| Engine library tests, WPE enabled | 122 passed |
| Focused sandbox tests, WPE enabled | 20 passed |
| Focused sandbox tests, no WPE | 20 passed |
| Engine strict Clippy, all targets/all features | Passed |
| Engine strict Clippy, mock library | Passed |
| Rust formatting and Git whitespace checks | Passed |

The optional broader mock all-targets strict Clippy command reports ten existing
dead-code diagnostics in `deadline_source.rs`. They were also reproduced on the
unchanged SDK base commit `60403f2`; that file is unchanged by this work.

This qualification covers headless rendering, HTTPS and VP8 video on this host.
Desktop UI, hardware video and additional CPU/architecture targets require their
own release validation. It does not establish new page-speed or seven-tab RAM
numbers. Sharing the engine file permits shared file-backed pages; applications
retain separate web/network processes and data. A custom Platform must receive
WebKit, native dependency and Freedesktop base security updates from its publisher.

Publisher configuration is still required before public distribution: repository
URL, release signing identity and the public corresponding-source references.
No production remote was modified. Raw captures, keys, repositories, build trees
and binary payloads are excluded from Git. The integration tool writes a complete
machine-readable result into its work directory.

## Source publication cleanup, 11 November 2026

The Rust integration now contains only the compact `runtime/engine.json` engine
identity. WebKit patches and Git bundles have been removed; the source fork has
the selected changes as commits. Dependency recipes, two selected dependency
patches, notices and native maintainer fixtures are in this packaging project.
The complete engine source trees were checked identical to the qualified PGO
build, with only fork documentation differing.

After the migration, the runtime consumer passed nine Python regression tests;
packaging tests passed; engine library tests passed both with WPE (122 tests)
and without it (85 tests). Strict engine Clippy passes with all targets in both
configurations. The earlier mock dead-code diagnostics are resolved by gating
the native-only deadline module on its actual feature. The Rust workspace also
passes its mock all-targets check and formatting.

Native package collection was exercised using frozen artifacts and compiler
settings from the already verified optimized package. The new package contains
only dependency patches, points source users to the maintained fork, verifies
and launches through the cleaned Rust consumer, and is accepted by the Flatpak
producer. Its main engine SHA-256 is unchanged. This is packaging qualification;
it does not claim a new WebKit compilation or fresh PGO training. The live build
tree was not modified.
