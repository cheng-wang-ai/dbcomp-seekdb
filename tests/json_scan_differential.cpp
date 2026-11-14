// Link baseline json.cpp compiled with -Dmvdb=mvdb_reference and candidate
// json.o. Re-include the public header under that namespace for its ABI.
#include "json.h"
#undef MINIVECTORD_B_JSON_H
#define mvdb mvdb_reference
#include "json.h"
#undef mvdb
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
#include <tuple>
#include <sys/mman.h>
#include <unistd.h>

template<class Request> auto fields(const Request &r) {
    return std::tie(r.has_id, r.id_raw, r.has_op, r.op, r.has_sql, r.sql,
                    r.has_mode, r.search_mode);
}

int main() {
    size_t checks = 0;
    auto check = [&](std::string_view text) {
        mvdb::JsonRequest candidate;
        mvdb_reference::JsonRequest reference;
        std::string ce, re;
        const bool ca = mvdb::parse_json_request(text, candidate, ce);
        const bool ra = mvdb_reference::parse_json_request(text, reference, re);
        ++checks;
        if (ca != ra || ce != re || fields(candidate) != fields(reference)) {
            std::fprintf(stderr, "Mismatch case %zu length=%zu\n", checks, text.size());
            std::abort();
        }
    };
    for (size_t offset = 0; offset < 96; ++offset) {
        for (unsigned byte = 0; byte < 256; ++byte) {
            const std::string payload = std::string(offset, 'a') + char(byte) + std::string(99, 'b');
            check("{\"id\":1,\"op\":\"execute\",\"sql\":\"" + payload + "\"}");
            check("{\"id\":\"" + payload + "\",\"op\":\"shutdown\"}");
            check("{\"op\":\"execute\",\"sql\":\"x\",\"extra\":[\"" + payload + "\"]}");
        }
    }
    for (size_t offset = 0; offset < 64; ++offset) {
        for (const char *escape : {"\\\"", "\\\\", "\\/", "\\b", "\\f", "\\n", "\\r", "\\t",
                "\\u0000", "\\ud83d\\ude00", "\\ud800", "\\udc00", "\\ud800\\u0000",
                "\\u12", "\\x", "\\", "\\uXXXX"}) {
            const std::string prefix = "{\"op\":\"execute\",\"sql\":\"" + std::string(offset, 'a') + escape;
            check(prefix + "\"}");
            check(prefix);
        }
    }
    std::mt19937 rng(20261113);
    for (size_t trial = 0; trial < 100000; ++trial) {
        std::string text;
        const size_t length = rng() % 256;
        for (size_t i = 0; i < length; ++i) text += char(rng() % 256);
        if (trial % 2) text = "{\"op\":\"execute\",\"sql\":\"" + text + "\"}";
        check(text);
    }
    // Long runs enter wider dispatched scanners; place every stopping class
    // around vector boundaries after several complete blocks.
    for (size_t length : {size_t(1024), size_t(8192), size_t(262144)}) {
        for (size_t offset = 0; offset < 32; ++offset) {
            for (unsigned byte : {0u, 31u, 34u, 92u, 127u, 128u, 255u}) {
                const std::string payload = std::string(length + offset, 'a') +
                    char(byte) + std::string(99, 'b');
                check("{\"op\":\"execute\",\"sql\":\"" + payload + "\"}");
            }
        }
    }
    // The input ends at an inaccessible page, proving that every vector load
    // respects string_view's length even without readable padding.
    const size_t page = static_cast<size_t>(sysconf(_SC_PAGESIZE));
    void *mapping = mmap(nullptr, page * 2, PROT_READ | PROT_WRITE,
                         MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (mapping == MAP_FAILED || mprotect(static_cast<char *>(mapping) + page,
                                          page, PROT_NONE) != 0) return 2;
    for (size_t length = 0; length < page - 64; ++length) {
        std::string text = "{\"op\":\"execute\",\"sql\":\"" + std::string(length, 'x');
        for (int closed = 0; closed < 2; ++closed) {
            if (closed) text += "\"}";
            char *start = static_cast<char *>(mapping) + page - text.size();
            std::memcpy(start, text.data(), text.size());
            check(std::string_view(start, text.size()));
        }
    }
    if (munmap(mapping, page * 2) != 0) return 2;
    std::printf("PASS JSON differential cases=%zu including guard-page tails\n", checks);
}
