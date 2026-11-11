# Native maintainer fixtures

These fixtures validate engine/dependency behavior outside Cargo:

- `document_readiness.c`: WPE load/readiness policy behavior, linked against the
  selected WebKit development headers and runtime.
- `fontconfig_enumeration.cpp`: Fontconfig enumeration behavior and match results.
- `text_measurement_cache.cpp`: WebCore text-measurement cache behavior, requiring
  the selected WebKit build's internal headers, `config.h` and C++ toolchain.
- `fixtures/gstreamer-retained-request-pads.c`: request-pad lifetime across
  READY/NULL transitions, compiled against GStreamer and run with the selected
  private playback plugin.

Use the matching native build environment and private test data. These sources
are not application dependencies or standalone evidence that every native build
passes. Runtime package qualification also exercises real Rust applications;
see the integration test and release validation guide.
