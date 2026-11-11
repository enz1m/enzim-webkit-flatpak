#include ENZUI_SKIA_FONTCONFIG_SOURCE
#include "include/ports/SkFontScanner_FreeType.h"
#include <cassert>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <dlfcn.h>

#ifdef NDEBUG
#error "Fontconfig backend checks require active assertions"
#endif

static const FcPattern* mismatchedPattern;

extern "C" FcResult FcPatternGetString(const FcPattern* pattern, const char* object, int index, FcChar8** value)
{
    using Getter = FcResult (*)(const FcPattern*, const char*, int, FcChar8**);
    static auto original = reinterpret_cast<Getter>(dlsym(RTLD_NEXT, "FcPatternGetString"));
    assert(original);
    if (pattern == mismatchedPattern && !strcmp(object, FC_FAMILY)) {
        if (!index)
            return FcResultTypeMismatch;
        --index;
    }
    return original(pattern, object, index, value);
}

extern "C" FcResult FcPatternGetCharSet(const FcPattern* pattern, const char* object, int index, FcCharSet** value)
{
    using Getter = FcResult (*)(const FcPattern*, const char*, int, FcCharSet**);
    static auto original = reinterpret_cast<Getter>(dlsym(RTLD_NEXT, "FcPatternGetCharSet"));
    assert(original);
    if (pattern == mismatchedPattern && !strcmp(object, FC_CHARSET)) {
        if (!index)
            return FcResultTypeMismatch;
        --index;
    }
    return original(pattern, object, index, value);
}

class CoverageProbe : public SkFontMgr_fontconfig {
public:
    using SkFontMgr_fontconfig::FontContainsCharacter;
};

int main(int argc, char** argv)
{
    assert(argc == 2);
    auto started = std::chrono::steady_clock::now();
    if (!strcmp(argv[1], "family")) {
        auto* config = FcConfigCreate();
        assert(config && FcConfigBuildFonts(config));
        auto* fonts = FcConfigGetFonts(config, FcSetSystem);
        assert(fonts);
        auto* absent = FcPatternCreate();
        assert(FcPatternAddString(absent, FC_FILE, reinterpret_cast<const FcChar8*>("/private-fixture/missing.woff2")));
        assert(FcFontSetAdd(fonts, absent));
        auto* normal = FcPatternCreate();
        assert(FcPatternAddString(normal, FC_FAMILY, reinterpret_cast<const FcChar8*>("Alpha")));
        assert(FcPatternAddString(normal, FC_FAMILY, reinterpret_cast<const FcChar8*>("Beta")));
        assert(FcFontSetAdd(fonts, normal));
        mismatchedPattern = normal;
        auto manager = SkFontMgr_New_FontConfig(config, SkFontScanner_Make_FreeType());
        assert(manager && manager->countFamilies() == 2);
        SkString name;
        manager->getFamilyName(0, &name);
        assert(name.equals("Alpha"));
        manager->getFamilyName(1, &name);
        assert(name.equals("Beta"));
        mismatchedPattern = nullptr;
    } else {
        assert(!strcmp(argv[1], "charset"));
        auto* pattern = FcPatternCreate();
        assert(!CoverageProbe::FontContainsCharacter(pattern, 'A'));
        auto* first = FcCharSetCreate();
        assert(FcCharSetAddChar(first, 'B'));
        assert(FcPatternAddCharSet(pattern, FC_CHARSET, first));
        FcCharSetDestroy(first);
        auto* second = FcCharSetCreate();
        assert(FcCharSetAddChar(second, 'A'));
        assert(FcPatternAddCharSet(pattern, FC_CHARSET, second));
        FcCharSetDestroy(second);
        mismatchedPattern = pattern;
        assert(CoverageProbe::FontContainsCharacter(pattern, 'A'));
        assert(CoverageProbe::FontContainsCharacter(pattern, 'B'));
        assert(!CoverageProbe::FontContainsCharacter(pattern, 'Z'));
        mismatchedPattern = nullptr;
        FcPatternDestroy(pattern);
    }
    auto elapsed = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - started).count();
    std::printf("{\"case\":\"%s\",\"elapsed_ms\":%.6f}\n", argv[1], elapsed);
}
