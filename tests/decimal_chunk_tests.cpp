// Independent bytewise oracle, exact-double oracle, and bounded-read checks.
#include "util.cpp"
#include <sys/mman.h>
#include <unistd.h>
#include <random>

int main() {
    size_t checks = 0;
    auto check = [&](const char *p, size_t size) {
        uint32_t want = 0, got = 0;
        bool valid = size >= 8;
        if (valid) {
            for (size_t i = 0; i < 8; ++i) {
                const unsigned c = static_cast<unsigned char>(p[i]);
                if (c < '0' || c > '9') valid = false;
                want = want * 10 + (c - '0');
            }
        }
        const bool accepted = mvdb::decimal_eight_digits(p, p + size, got);
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
        if (valid != accepted || (valid && got != want)) std::abort();
#else
        if (accepted) std::abort();
#endif
        ++checks;
    };
    for (const char *pattern : {"00000000", "99999999", "12345678"}) {
        for (size_t lane = 0; lane < 8; ++lane) {
            for (unsigned byte = 0; byte < 256; ++byte) {
                std::string value(pattern);
                value[lane] = static_cast<char>(byte);
                check(value.data(), value.size());
            }
        }
    }
    std::mt19937 rng(20261114);
    for (size_t i = 0; i < 200000; ++i) {
        std::string value(8, '0');
        for (char &c : value) c = static_cast<char>('0' + rng() % 10);
        check(value.data(), value.size());
        // The Clinger result is compared before float32 conversion, so a
        // binary64 discrepancy cannot be hidden by rounding to float32.
        for (const char *prefix : {"0.", "-0.", "12.", "000."}) {
            std::string text = std::string(prefix) + value + "7e-3]";
            size_t pos = 0;
            double got = 0.0;
            if (!mvdb::clinger_delimited_double(text, pos, got)) std::abort();
            char *stop = nullptr;
            const double want = std::strtod(text.c_str(), &stop);
            if (pos != static_cast<size_t>(stop - text.data()) ||
                std::memcmp(&got, &want, sizeof(got))) std::abort();
            ++checks;
        }
    }
    const size_t page = static_cast<size_t>(sysconf(_SC_PAGESIZE));
    auto *mapping = static_cast<char *>(mmap(nullptr, page * 2,
        PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0));
    if (mapping == MAP_FAILED ||
        mprotect(mapping + page, page, PROT_NONE) != 0) return 2;
    for (size_t size = 0; size <= 32; ++size) {
        char *start = mapping + page - size;
        std::memset(start, '9', size);
        check(start, size);
    }
    munmap(mapping, page * 2);
    std::printf("PASS decimal chunk checks=%zu\n", checks);
}
