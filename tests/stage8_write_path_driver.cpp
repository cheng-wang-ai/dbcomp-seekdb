// Test-only direct driver for the real main.cpp send_line test seam.
//
// Built with main.cpp compiled as -Dmain=mvdb_stage8_product_main so this
// driver owns main().  It calls the actual send_line wrapper, not a copied
// implementation, and verifies empty-line no-write semantics plus a normal
// nonempty line through the test-only stdout shim.
//
// A mode argument selects the shim injection and the exact call/byte counters
// prove that partial and EINTR injection actually ran (rather than silently
// falling back to pass-through).
#include <cstdio>
#include <cstdlib>
#include <cstring>

extern "C" void mvdb_stage8_test_send_line(const char *data, size_t size);
extern "C" unsigned long long mvdb_stage8_test_write_calls();
extern "C" unsigned long long mvdb_stage8_test_write_bytes();
extern "C" void mvdb_stage8_test_write_reset();

int main(int argc, char **argv) {
    const char *mode = argc > 1 ? argv[1] : "pass";
    if (::setenv("MVDB_STAGE8_TEST_WRITE_MODE", mode, 1) != 0) {
        std::fprintf(stderr, "FAIL: cannot set test write mode\n");
        return 1;
    }
    mvdb_stage8_test_write_reset();
    mvdb_stage8_test_send_line("", 0);
    if (mvdb_stage8_test_write_calls() != 0 ||
        mvdb_stage8_test_write_bytes() != 0) {
        std::fprintf(stderr, "FAIL: empty line attempted a write\n");
        return 1;
    }

    static const char line[] = "0123456789\n";
    mvdb_stage8_test_send_line(line, sizeof(line) - 1);
    const unsigned long long calls = mvdb_stage8_test_write_calls();
    const unsigned long long bytes = mvdb_stage8_test_write_bytes();

    unsigned long long expected_calls = 0;
    if (std::strcmp(mode, "pass") == 0) {
        expected_calls = 1;
    } else if (std::strcmp(mode, "partial") == 0) {
        expected_calls = 4;
    } else if (std::strcmp(mode, "eintr") == 0) {
        expected_calls = 8;
    } else {
        std::fprintf(stderr, "FAIL: unknown unit mode %s\n", mode);
        return 1;
    }
    if (bytes != sizeof(line) - 1) {
        std::fprintf(stderr, "FAIL: mode=%s wrote %llu bytes, expected %zu\n",
                     mode, bytes, sizeof(line) - 1);
        return 1;
    }
    if (calls != expected_calls) {
        std::fprintf(stderr, "FAIL: mode=%s made %llu calls, expected %llu\n",
                     mode, calls, expected_calls);
        return 1;
    }
    std::printf("write_path_unit: PASS mode=%s calls=%llu bytes=%llu\n",
                mode, calls, bytes);
    return 0;
}
