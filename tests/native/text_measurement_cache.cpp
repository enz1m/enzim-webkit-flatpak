#include "config.h"
#include <WebCore/TextMeasurementCache.h>
#include <wtf/MainThread.h>
#include <array>
#include <bit>
#include <cstdio>
#include <memory>
#include <new>
#include <string_view>
#include <span>

using namespace WebCore;

int main(int argc, char** argv)
{
    // The C++ runtime supplies argc valid argv pointers.
    WTF_ALLOW_UNSAFE_BUFFER_USAGE_BEGIN
    auto arguments = std::span(argv, static_cast<size_t>(argc));
    WTF_ALLOW_UNSAFE_BUFFER_USAGE_END
    if (arguments.size() != 2 || std::string_view(arguments[1]) != "initialization") {
        std::fprintf(stderr, "select initialization\n");
        return 64;
    }
    WTF::initializeMainThread();
    using Cache = TextMeasurementCache<int, 0, 0, 0, 32, 8, 16>;
    alignas(Cache) std::array<std::byte, sizeof(Cache)> storage;
    // Nonzero aligned storage exposes state that a constructor leaves uninitialized.
    storage.fill(std::byte { 1 });
    auto* cache = ::new (static_cast<void*>(&storage)) Cache;
    const auto context = std::bit_cast<TextShapingContext>(std::array<bool, 3> { true, false, true });
    TextRun latin { String { "Latin"_s } };
    auto* entry = cache->add(latin, 7, context);
    if (!entry || *entry != 7) {
        std::fprintf(stderr, "new Latin text-spacing cache unexpectedly refused its first entry\n");
        std::destroy_at(cache);
        return 1;
    }
    TextRun cjk { String::fromUTF8("漢") };
    if (cache->add(cjk, 9, context) || !cache->isEmpty()) {
        std::fprintf(stderr, "ideographic text-spacing did not invalidate the cache\n");
        std::destroy_at(cache);
        return 2;
    }
    if (cache->add(latin, 11, context)) {
        std::fprintf(stderr, "ideographic text-spacing cache was incorrectly reused\n");
        std::destroy_at(cache);
        return 3;
    }
    std::destroy_at(cache);
    std::puts("cache initialization, Latin admission and ideographic invalidation passed");
}
