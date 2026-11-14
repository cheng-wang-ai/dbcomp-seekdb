#include "util.h"
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <random>
#include <string>
#include <vector>

namespace {
std::string encode(uint32_t cp) {
    std::string s;
    if (cp < 0x80) s += char(cp);
    else if (cp < 0x800) {
        s += char(0xc0 | (cp >> 6)); s += char(0x80 | (cp & 63));
    } else if (cp < 0x10000) {
        s += char(0xe0 | (cp >> 12)); s += char(0x80 | ((cp >> 6) & 63));
        s += char(0x80 | (cp & 63));
    } else {
        s += char(0xf0 | (cp >> 18)); s += char(0x80 | ((cp >> 12) & 63));
        s += char(0x80 | ((cp >> 6) & 63)); s += char(0x80 | (cp & 63));
    }
    return s;
}
size_t checks = 0;
void check(const std::string &a, const std::string &b, int expected) {
    ++checks;
    if (mvdb::compare_utf8(a, b) != expected ||
        mvdb::compare_utf8(b, a) != -expected) std::abort();
}
}

int main() {
    // Every adjacent Unicode scalar, including all encoding-length boundaries
    // and the surrogate gap. Prefixes exercise embedded NUL and common bytes.
    std::string previous;
    for (uint32_t cp = 0; cp <= 0x10ffff; ++cp) {
        if (cp >= 0xd800 && cp <= 0xdfff) continue;
        const std::string current = encode(cp);
        check(current, current, 0);
        check(previous, current, -1);
        check(std::string("x\0", 2) + previous,
              std::string("x\0", 2) + current, -1);
        check(current, current + '\0', -1);
        previous = current;
    }
    std::mt19937 random(20261113);
    for (int trial = 0; trial < 20000; ++trial) {
        std::u32string a, b;
        std::string ea, eb;
        for (auto pair : {std::make_pair(&a, &ea), std::make_pair(&b, &eb)}) {
            const size_t length = random() % 32;
            for (size_t i = 0; i < length; ++i) {
                uint32_t cp = random() % 0x110000;
                if (cp >= 0xd800 && cp <= 0xdfff) cp = 0;
                pair.first->push_back(cp); *pair.second += encode(cp);
            }
        }
        check(ea, eb, a < b ? -1 : a > b ? 1 : 0);
    }
    // Invalid input historically uses unsigned bytes; exercise malformed and
    // truncated sequences against all single bytes, including high-bit bytes.
    const std::vector<std::string> malformed = {
        "\xc0\x80", "\xed\xa0\x80", "\xf4\x90\x80\x80", "\xff", "\xe2\x82"};
    for (const auto &a : malformed) {
        for (unsigned byte = 0; byte < 256; ++byte) {
            const std::string b(1, char(byte));
            const unsigned first = static_cast<unsigned char>(a[0]);
            check(a, b, first < byte ? -1 : first > byte || a.size() > 1 ? 1 : 0);
        }
    }
    std::printf("PASS utf8_order checks=%zu (each checked in both directions)\n", checks);
}
