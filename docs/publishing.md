# Preparing and publishing an engine release

## Inputs and provenance

Use a qualified optimized native package containing `source-runtime.json`, its
matching source-pin JSON, and the matching WebKit build tree's Development headers.
Native file hashes, aliases and the requested source commit are verified before
packaging. Use this project's `native/wpe-source.json`, aligned with the Rust
integration's small `runtime/engine.json`. Browsers and SDK consumers share the
same fork commit and ABI. Compatible original optimized builds are explicitly
listed in the pin; older engine variants are not implicitly accepted.

The current producer runs on x86_64 Linux with installed Freedesktop Platform/SDK
26.08, Flatpak, OSTree, CMake, Python 3.11+, a C compiler, pacman, matching libwpe
headers and the native package's missing private dependencies under `/usr/lib`.
It records their package versions and includes available license notices.
This producer environment is separate from application developers' machines.
Use the engine's qualified release toolchain to build the optimized native input;
this repository packages that input without changing the main engine library.
The manifest records whether PGO was used; training profiles are not required by
applications or end users.

Supply the public corresponding-source repository and exact commit. Verify that
its source tree corresponds to the engine binary, including all fork changes and
private dependency patches. A curated fork can have a different commit ID from
the original build tree; record both IDs. A valid URL alone does not establish
source equivalence. Preserve license notices and provide the complete
corresponding source and build materials required by each dependency's license.
The prepared images include a source/dependency inventory at
`/usr/local/share/enzim-webkit/sources.json`. Freedesktop base refs and commits
are recorded in the external `runtime-manifest.json` release receipt.

```sh
python3 tools/runtime.py prepare \
  --native-runtime /path/to/qualified-native-package \
  --source-pin /path/to/matching-source-pin.json \
  --gstreamer artifacts/gstreamer --gnutls artifacts/gnutls \
  --webkit-build /path/to/matching-webkit-build \
  --version 0.1.0-alpha.2 \
  --source-repository https://github.com/OWNER/WEBKIT-FORK \
  --source-commit FULL_CORRESPONDING_SOURCE_COMMIT \
  --output artifacts/0.1.0-alpha.2
python3 tools/runtime.py verify --payload artifacts/0.1.0-alpha.2
```

Preparation may need several GB of scratch space. It preserves base metadata and
checks dynamic dependency closure, including relocations, inside the Freedesktop
Platform. A libc/graphics ABI mismatch is rejected rather than copying host core
libraries. Development headers are installed with `DESTDIR`; no host installation
is changed. The receipt covers file contents, modes, symlink targets and runtime
metadata. Retain it alongside the release, not inside the Git source repository.

## Security releases of private dependencies

The runtime ships its own GnuTLS and leancrypto, so their fixes do not arrive
with the base. The release coordinator checks both for security releases:

- before every runtime build, and
- at least once a week between builds, together with the weekly check of the
  server's packages.

[Updating GnuTLS](native-build.md#updating-gnutls) lists the feeds and the steps.
A serious fix is published within 48 hours as a runtime of its own, without
waiting for an engine release. Applications need no rebuild.

## Checks on the finished runtime

Install the prepared runtime and an application that offers ML-KEM from a local
repository, and check before publishing:

- The network process has exactly one GnuTLS loaded, the runtime's own. With a
  page open, `sort -u` over the `libgnutls` paths in `/proc/PID/maps` of
  `WPENetworkProcess` shows one file. With a second copy, repeated connections
  could stop working.
- `sha256sum /usr/local/lib/libsoup-3.0.so.0` inside the application equals
  `libsoup.library_sha256` in `runtime-manifest.json`.
- Inside the application, a page opens from a server that ignores first messages
  larger than one packet: after about 5 seconds the first time, at once the
  second time.

## Local qualification

Build the companion SDK's `flatpak_probe` example inside the matching shared SDK:

```sh
cargo build --locked --offline -p enzui-webkit --example flatpak_probe \
  --features wpe --message-format=json > cargo-messages.jsonl
```

Generate the small media fixture and run the integration tool against two prepared
payloads with different engine binaries. Use a temporary `GNUPGHOME` and a disposable
signing key; keep keys and raw logs outside Git. `--sdk-installation` can select an
existing separate user installation containing the SDK; omit it for the default
installation. The test installation itself is always created under `--work`.

```sh
export GNUPGHOME=/path/to/private/test-gnupg
mkdir -m 700 -p "$GNUPGHOME"
gpg --batch --pinentry-mode loopback --passphrase '' \
  --quick-generate-key 'Flatpak Test <test@example.invalid>' ed25519 sign 1d
python3 tools/make-media-fixture.py artifacts/media.html
python3 tools/test-integration.py \
  --baseline artifacts/previous --upgrade artifacts/next \
  --cargo-messages cargo-messages.jsonl --media-fixture artifacts/media.html \
  --gpg-key test@example.invalid --work artifacts/integration
```

Unsigned local iteration is available with `runtime.py export --local-test`.
Production export refuses missing signing keys or public HTTPS source references.
The integration test uses `--local-test` with a disposable key: it still verifies
actual Flatpak signatures but does not require already published source URLs.

## Signed repository

Use the publisher's real release signing key only in the release environment:

```sh
python3 tools/runtime.py export --payload artifacts/0.1.0-alpha.2 \
  --repo artifacts/repo --gpg-key RELEASE_KEY_FINGERPRINT
python3 tools/write-remote.py --url https://YOUR-HOST/repo/ \
  --gpg-key RELEASE_KEY_FINGERPRINT --output artifacts/enzim.flatpakrepo
```

Export signs both runtime commits and repository metadata. Publish the resulting
OSTree repository and descriptor through your repository service. Configure HTTP
keep-alive. Generate static deltas with `flatpak build-update-repo
--gpg-sign=KEY --generate-static-deltas artifacts/repo` when desired. Existing
application repositories can contain these refs alongside applications; merge
through your repository manager rather than overwriting its existing objects or
summary. The same remote can therefore supply applications and their shared
Platform. Host the corresponding source release and provenance receipt as well.

For compatible fixes, publish a new signed commit on `26.08-1`, test representative
apps and retain the previous commits for rollback. Change the branch for an ABI or
base-runtime change. Test the SDK and Platform together, but users only need the
Platform. Release-specific source URLs, signing identity, remote name/URL and
hosting integration remain publisher configuration.
