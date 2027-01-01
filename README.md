# Enzim WebKit Flatpak Platform

A shared, prebuilt WPE WebKit runtime and development SDK for Rust applications.
Applications compile their Rust code and a small credential guard. They reuse the
optimized WebKit engine installed by Flatpak; they do not build WebKit or train PGO.

| Package | Ref | Purpose |
|---|---|---|
| Platform | `dev.enzim.WebKit.Platform/x86_64/26.08-1` | Engine, process helpers, native dependencies and Freedesktop runtime |
| SDK | `dev.enzim.WebKit.Sdk/x86_64/26.08-1` | Matching Platform, headers, pkg-config files and development tools |

The first alpha targets Linux x86-64-v3 (including AVX2), Freedesktop 26.08 and
runtime ABI 1. The launcher checks the CPU before starting an engine-linked app.
Other CPU baselines and architectures need separate qualified builds.

Flatpak installs the Platform as an application dependency and shares it between
apps in the same installation. The SDK is only needed on development/build machines.
Updating the compatible Platform branch updates the engine for all apps on their
next launch. Running processes keep their existing deployment until restarted.
An ABI-breaking release gets a new branch; applications migrate explicitly.

## Application developers

Install the publisher's signed remote, Platform, SDK and the Freedesktop Rust SDK
extension. The remote URL and public signing key are deployment configuration;
this repository does not select an existing remote or contain private keys.

```sh
flatpak remote-add --user --if-not-exists enzim enzim.flatpakrepo
flatpak install --user enzim dev.enzim.WebKit.Sdk//26.08-1
flatpak install --user flathub org.freedesktop.Sdk.Extension.rust-stable//26.08
```

Use these manifest fields:

```json
{
  "runtime": "dev.enzim.WebKit.Platform",
  "runtime-version": "26.08-1",
  "sdk": "dev.enzim.WebKit.Sdk",
  "sdk-extensions": ["org.freedesktop.Sdk.Extension.rust-stable"]
}
```

At startup, before creating displays or workers, register the app's actual manifest
ID and its packaged guard directory using the SDK's Flatpak deployment API:

```rust,ignore
use enzui_webkit::ffi::deployment::configure_flatpak_application;
configure_flatpak_application("dev.example.MyApp", "/app/lib/wpe-extensions")?;
```

Use `WebSession` constructors normally after registration. The application ID is
also registered with GLib so WebKit can create correctly named accessibility and
Flatpak portal endpoints. Applications with a `GApplication` must use the same ID.
The SDK validates the actual renderer's helper executable, deployment identity,
separate mount/PID/network namespaces, seccomp and no-new-privileges. Renderer
sandboxing and the native credential-guard handshake remain required.

The runtime launcher normally waits for its Flatpak renderer compatibility
probe before executing the application. A launcher wrapper may opt in to
overlapping the probe with application startup by setting
`ENZIM_WEBKIT_DEFER_RENDERER_PROBE=1`. The application must then wait for the
specific child named by `ENZIM_WEBKIT_RENDERER_PROBE_PID` and require exit status
zero before initializing its first native display or creating any web session.
An invalid PID, lost child, signal, or nonzero exit must prevent web content from
loading. Older runtimes complete the probe synchronously and supply no child PID.

Build inside the matching SDK, enabling `enzui-webkit`'s `wpe` feature. Capture Cargo
JSON and install the exact app and guard artifacts from that build:

```sh
cargo build --offline --locked --release --bin my-app --message-format=json > cargo-messages.jsonl
python3 install-app.py --cargo-messages cargo-messages.jsonl --target my-app
```

The installer places the executable in `/app/libexec`, the guard in
`/app/lib/wpe-extensions`, and a launcher wrapper in `/app/bin`. It copies no engine
library. Normal Cargo caching applies to the Rust code and guard. Do not ignore a
failed Cargo command or reuse JSON from a different build.

[The application manifest example](examples/dev.enzim.WebKit.Example.json) is a
template: supply your application source and generate `cargo-sources.json` from
its lockfile with Flatpak's Cargo source generator. This vendors Cargo downloads
for an offline build. Set the module name, executable, app ID and permissions for
your application. Desktop apps also supply their own desktop file, icon and
AppStream metadata. Network permission is required for web access; add Wayland
and DRI for a GUI. Do not grant `--filesystem=host` or disable sandboxing.

Use a release of the companion `enzui-webkit` integration that includes
`configure_flatpak_application`. Its runtime/engine.json pins the same engine.

## Runtime publishers

See [publishing.md](docs/publishing.md) for preparing, verifying, testing and signing
images. The producer consumes an already optimized native package and build-tree
headers. [Native build recipes](docs/native-build.md) prepare those inputs from
the maintained WebKit fork and pinned dependencies. It does not run PGO training or rebuild WebKit. This separates the expensive
engine release pipeline from each application build.

The native engine is installed at `/usr/local` in the Platform. Its Release helper
paths remain intact, and its native library bytes are preserved. Freedesktop
provides libc, graphics and codecs; required private native dependencies are
included with a recorded package inventory. Platform and SDK derive from recorded
Freedesktop deployment commits. They retain the base's graphics/codec extension
points and use its 26.08 Rust SDK extension.

This is a custom Platform, so the publisher must rebuild and test it when either
WebKit, private dependencies or the Freedesktop base receive security updates.
Upstream base updates do not automatically change an already exported custom
Platform. Maintain one compatible branch for all applications that share its ABI.

## Tests

```sh
python3 -m unittest discover -s tests -v
python3 tools/make-media-fixture.py media.html
python3 tools/test-integration.py --help
```

Unit tests require Python 3.11+, a C compiler and GLib development files. Integration
tests additionally require Flatpak, OSTree, GPG, ffmpeg, the built Rust
`flatpak_probe` example, prepared baseline/upgrade payloads and a matching installed
SDK. They create an isolated installation and local signed repository, run two real
apps, test HTTPS and WebM decoding, verify engine sharing, update the engine without
changing app commits and exercise failure controls. A disposable test key is used;
production signing keys are not needed. See [validation.md](docs/validation.md).

Design references: [Flatpak runtimes and dependencies](https://docs.flatpak.org/en/latest/dependencies.html),
[matching SDKs](https://docs.flatpak.org/en/latest/building-introduction.html#software-development-kits-sdks),
[repository hosting and signing](https://docs.flatpak.org/en/latest/hosting-a-repository.html).

## Community

Questions, ideas or something to show? Join the [enzimOS forum](https://forum.enzim.dev).
