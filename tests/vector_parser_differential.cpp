// Link a baseline util.cpp compiled with -Dmvdb=mvdb_reference, plus the
// candidate util.o. Compare acceptance, diagnostics, and all output f32 bits,
// including the partial output retained when parsing fails.
#include "util.h"
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
#include <string>
#include <vector>

namespace mvdb_reference {
bool parse_vector_literal(std::string_view, std::vector<float> &,
                          std::string &, size_t);
}

int main() {
    size_t checks = 0;
    auto check = [&](const std::string &text) {
        std::vector<float> old_values{42}, new_values{42};
        std::string old_error = "stale", new_error = "stale";
        const bool old_ok = mvdb_reference::parse_vector_literal(
            text, old_values, old_error, 32);
        const bool new_ok = mvdb::parse_vector_literal(
            text, new_values, new_error, 32);
        ++checks;
        if (old_ok != new_ok || old_error != new_error ||
            old_values.size() != new_values.size() ||
            (!old_values.empty() && std::memcmp(old_values.data(),
                new_values.data(), old_values.size() * sizeof(float)) != 0)) {
            std::fprintf(stderr, "Mismatch case %zu bytes=%zu old=%s new=%s\n",
                         checks, text.size(), old_error.c_str(), new_error.c_str());
            std::abort();
        }
    };
    const std::vector<std::string> tokens = {
        "", "0", "-0", "+0", "0.0", "-0.0", "1", "-1", "1.", ".1",
        "-.1", "+.1", "001.2", "1e0", "1e+0", "1e-0", "1e", "1e+",
        "1x", "0x1p3", "-0x1p3", "nan", "NaN", "-inf", "+Infinity",
        "1e9999", "1e-9999", "2.2250738585072014e-308", "2.225073858507201e-308",
        "1e-45", "7e-46", "3.4028234663852886e38", "3.4028235e38",
        "1.000000059604644775390625", "1.0000000596046448",
        std::string("1\0", 2), std::string(1024, '1'), std::string(1024, '0')};
    for (const auto &token : tokens) {
        for (const auto &prefix : {"[", " [", "[1,", "[  ", "[\t"}) {
            for (const auto &suffix : {"]", ",2]", ",]", "", " ]", "\t]", "]x", "]]", "e3]"}) {
                check(prefix + token + suffix);
            }
        }
    }
    std::mt19937 random(20261113);
    const std::string alphabet = "0123456789eE+-. \t\r\n,]xnp";
    for (size_t trial = 0; trial < 200000; ++trial) {
        std::string text = "[";
        const size_t count = random() % 80;
        for (size_t i = 0; i < count; ++i) text += alphabet[random() % alphabet.size()];
        if (trial % 2) text += ']';
        check(text);
    }
    for (size_t trial = 0; trial < 20000; ++trial) {
        std::string text = "[";
        const size_t count = 1 + random() % 64;
        for (size_t i = 0; i < count; ++i) {
            if (i) text += ',';
            text += std::to_string(static_cast<int32_t>(random()));
            if (trial % 3) text += '.' + std::to_string(random());
            if (trial % 5) text += "e-" + std::to_string(random() % 60);
        }
        text += ']';
        check(text);
    }
    std::printf("PASS vector parser differential cases=%zu\n", checks);
}
