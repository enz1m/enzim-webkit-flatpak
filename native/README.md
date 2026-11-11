# Native release definitions

`wpe-source.json` selects the maintained WebKit fork by commit and ABI. WebKit
changes live in that fork; this directory contains no WebKit patches or Git bundles.

The other JSON files pin private native dependencies. `patches/` contains only
the selected libsoup and GStreamer dependency patches and their license texts,
plus the unmodified Flite notice. Upstream source archives are fetched into build
storage and verified by hash, rather than committed here.

See [native build recipes](../docs/native-build.md) and
[publishing](../docs/publishing.md) for the release workflow. Application developers
consume the resulting prebuilt runtime and SDK.
