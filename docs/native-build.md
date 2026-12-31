# Native engine inputs

WebKit changes are committed directly in the `enzim-webkit` fork. This project
contains dependency recipes and release packaging, not a second copy of WebKit
patches, Git bundles or upstream source archives.

`native/wpe-source.json` pins the fork commit and runtime ABI. It matches
`runtime/engine.json` in the Rust integration. The compatible-build list identifies
the previously qualified optimized build with source trees identical to the fork
apart from repository documentation. Fresh builds should use the fork commit.

## WebKit checkout and build

Clone `https://github.com/enz1m/enzim-webkit.git` and check out the exact
`source_commit` in `native/wpe-source.json`, rather than an unpinned branch tip.
Use WebKit's upstream WPE build instructions and its native development dependencies.

The runtime packer checks the clean source identity, built-in bubblewrap support,
compiled helper paths, inspector resources and relocatable library search paths.
It requires `LIBEXEC_INSTALL_DIR=/usr/local/libexec/wpe-webkit-2.0`,
`CMAKE_BUILD_WITH_INSTALL_RPATH=ON` and `CMAKE_INSTALL_RPATH=$ORIGIN`. Keep shell
quoting around the literal `$ORIGIN`. Configure WPE with its headless backend,
Skia/GStreamer support and the features required by the integration. Select CPU,
LTO and PGO settings in the qualified engine build pipeline. PGO training is an
engine-maintainer job; apps consume its resulting libraries.

## Private dependencies

- `native/libsoup.json` pins libsoup 3.8.2, the CONNECT hardening patch and the
  [smaller first message](#unanswered-first-messages).
  `tools/soup_runtime.py` downloads, verifies and builds this dependency in a
  chosen workspace. It retains source, patch, license and build provenance.
- `native/gstreamer.json` pins the GStreamer release that replaces the older one
  in the base runtime. Run `tools/gstreamer_runtime.py` on a host with
  `org.freedesktop.Sdk//26.08` installed. It builds every module with the base's
  options inside that SDK. Pass its output to `tools/runtime.py prepare
  --gstreamer`. Remove this step when the base ships the same or a newer release:

```sh
python3 tools/gstreamer_runtime.py --archives artifacts/archives \
  --workspace artifacts/gstreamer-build --output artifacts/gstreamer
```

- `native/gnutls.json` pins GnuTLS and leancrypto. The base's GnuTLS lacks the
  hybrid ML-KEM key exchange, so the runtime ships this build in its place.
  leancrypto is linked in statically, with only what GnuTLS calls. An application
  has to ask for the key exchange; without that, connections stay as they were.
  Run `tools/gnutls_runtime.py` and pass its output to `tools/runtime.py prepare
  --gnutls`. See [Updating GnuTLS](#updating-gnutls):

```sh
python3 tools/gnutls_runtime.py --archives artifacts/archives \
  --workspace artifacts/gnutls-build --output artifacts/gnutls
```

- `native/flite.json` identifies unmodified Flite 2.2 and its source/license.
  Supply its built libraries when collecting native runtime dependencies.
- `native/gstreamer-playback.json` identifies GStreamer 1.28.10 and the retained
  request-pad patch. Download the archive from its `archive_url` outside Git and
  supply it explicitly:

```sh
python3 tools/build_playback_plugin.py --archive /path/to/gst-plugins-base-1.28.10.tar.xz \
  --workspace artifacts/playback-build --output artifacts/playback/libgstplayback.so
```

The builder verifies the archive and patch hashes, uses one Ninja job, strips
build search paths and writes a matching receipt. It requires Meson and the
GStreamer build dependencies. It does not install into system directories.
The matching regression fixture is
`tests/native/fixtures/gstreamer-retained-request-pads.c`.

The `gstreamer_nvcodec` entry in `native/wpe-source.json` pins the nvcodec
plugin to the Platform GStreamer version. Build against the matching SDK with
GBM, EGL, libdrm and Clang with the NVPTX backend, such as the
`org.freedesktop.Sdk.Extension.llvm22//26.08` extension's `clang++` on `PATH`.
The WebKit SDK itself has no Clang. Clang emits PTX directly from the patched
source. The NVIDIA GL extension supplies the driver at runtime.
The build needs no CUDA toolkit or proprietary binaries.

```sh
python3 tools/build_playback_plugin.py --plugin nvcodec \
  --archive /path/to/gst-plugins-bad-1.28.10.tar.xz \
  --workspace artifacts/nvcodec-build --output artifacts/nvcodec/libgstnvcodec.so
```

Check the plugin location with `gst-inspect-1.0 nvh264dec` inside the app.
Use `GST_DEBUG=nvdecoder:5` to verify the selected memory type. NVDEC can write
NV12 or P010 SDR frames to a tiled RGBA DMA-BUF in one CUDA pass when the
sink advertises its modifier. Set `GST_NVDEC_DISABLE_DMABUF=1` to compare with
the original negotiation. Check actual video pixels as well as playback counters.

## Collect a runtime

After building the pinned WebKit checkout and private dependencies, pass each
directory with their libraries. For libsoup that is `native-network/lib` in the
workspace of `tools/soup_runtime.py`. Its receipt one level up goes into the
package, and `tools/runtime.py prepare` refuses a libsoup that is not the build
pinned in `native/libsoup.json`:

```sh
python3 tools/source_runtime.py --directory artifacts/native-runtime prepare \
  --checkout /path/to/enzim-webkit --build /path/to/webkit-build \
  --dependency-directory /path/to/private-libraries \
  --gstreamer-playback-plugin artifacts/playback/libgstplayback.so \
  --gstreamer-nvcodec-plugin artifacts/nvcodec/libgstnvcodec.so
```

Pass each required private library directory explicitly. The packer copies
WebKit license texts from the actual source checkout and dependency notices and
patches from this project. It records the actual checkout commit, compiler flags,
resources, library aliases and file hashes in `source-runtime.json`.

This directory is the input to `tools/runtime.py prepare`, which constructs the
shared Flatpak Platform and development SDK. See [publishing](publishing.md).
Signed binary releases must make their corresponding engine/dependency source
and notices available; deleting duplicate WebKit patches from the Rust repo does
not remove those release requirements.

The retained native fixtures cover readiness, Fontconfig enumeration, text
measurement caching and GStreamer pad lifetime. They are native-maintainer checks,
not Cargo application tests. Optional experimental engine candidates and local
benchmark captures are not release inputs.

## Unanswered first messages

A TLS client hello with an ML-KEM key share does not fit in one packet, and some
servers and networks reset, close or ignore a connection that starts that way.
`libsoup-smaller-hello.patch` then opens a new connection once, without ML-KEM:

- It covers asynchronous connections through a proxy tunnel, which is how the
  WebKit integration loads every HTTPS and WSS page. Synchronous and direct
  connections are not repeated.
- It acts only when the kernel's byte counts show that the hello was larger than
  a packet and nothing came back. Silence counts after 5 seconds. One received
  byte is tolerated, because the kernel counts a close as one. A server that
  answered, with an alert or a certificate that is refused, is never tried again.
- The request is written after the handshake, so it is sent once.
- Each address of a redirect starts with the normal hello again.
- Only a host that answered the smaller hello is remembered, until the process
  ends or the smaller hello fails there. A stopped or failed attempt leaves
  nothing behind.
- When three different hosts in a row answered only the smaller hello, all hosts
  get it for 10 minutes. Ports of one host count once, and a normal handshake in
  between starts the count again. A change of network ends neither the count nor
  the 10 minutes, because libsoup does not follow network changes.

GLib has no per-connection choice of key exchange, so
`gnutls-omit-hybrid-groups.patch` adds `_gnutls_omit_hybrid_groups()`, which
leaves hybrid groups out of sessions the calling thread creates. TLS versions,
ciphers and certificate checks stay the same. With a GnuTLS without that
function, or an application that does not offer ML-KEM, nothing is repeated.

Someone who controls the network can force the smaller hello, which is what
every connection used before ML-KEM.

## Updating GnuTLS

The runtime does not receive the base's GnuTLS fixes while it ships its own
build. Compare the pin with the newest releases before each runtime release, and
subscribe to both feeds for the time between:

- GnuTLS: [release tags](https://gitlab.com/gnutls/gnutls/-/tags?format=atom),
  [security advisories](https://www.gnutls.org/security-new.html) and the
  [announcement list](https://lists.gnutls.org/mailman/listinfo/gnutls-help).
- leancrypto: [releases](https://github.com/smuellerDD/leancrypto/releases.atom).

For a new release:

1. Read its notes. Stay on the `libgnutls.so.30` ABI and on release versions.
2. Download the archive and its signature, and verify the signature with the
   [maintainers' keyring](https://www.gnutls.org/gnutls-release-keyring.gpg).
3. Change `version`, `url` and `sha256` in `native/gnutls.json`. If the patch no
   longer applies, an urgent fix can ship without it: set `patch_file` to `null`.
   Only the repeated connections stop. The libsoup patch can stay, because it
   does nothing without the function.
4. Run `tools/gnutls_runtime.py`, then prepare, verify and publish a runtime.
   Applications need no rebuild.

`tools/runtime.py prepare` refuses a base with a newer GnuTLS than the pin. When
that happens, or at any base update, check whether the base supports the group:

```sh
flatpak run --command=gnutls-cli org.freedesktop.Sdk//26.08 --list | grep MLKEM
```

If it does, only the patch still needs this build. Without the patch, remove
`native/gnutls.json`, `tools/gnutls_runtime.py` and the `--gnutls` argument.
Applications keep working unchanged.
