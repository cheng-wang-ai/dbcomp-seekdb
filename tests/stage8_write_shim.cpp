// Test-only stdout write shim for the R90 output-path regression.
//
// Linked only into a specially built product executable whose src/main.cpp was
// compiled with -DMVDB_STAGE8_TEST_WRITE.  It replaces only the stdout write
// syscall; production builds never see this translation unit or macro.
//
// The shim injects deterministic partial/EINTR/zero/error/EPIPE behavior while
// still delegating real bytes to a real pipe.  It never changes SIGPIPE policy.
#include <algorithm>
#include <cerrno>
#include <cstdlib>
#include <cstring>
#include <sys/types.h>
#include <unistd.h>

namespace {

enum Mode {
    kPass = 0,
    kPartial,
    kEintr,
    kZero,
    kError,
    kEpipe,
};

Mode configured_mode() {
    static Mode mode = [] {
        const char *raw = std::getenv("MVDB_STAGE8_TEST_WRITE_MODE");
        if (raw == nullptr) return kPass;
        if (std::strcmp(raw, "partial") == 0) return kPartial;
        if (std::strcmp(raw, "eintr") == 0) return kEintr;
        if (std::strcmp(raw, "zero") == 0) return kZero;
        if (std::strcmp(raw, "error") == 0) return kError;
        if (std::strcmp(raw, "epipe") == 0) return kEpipe;
        return kPass;
    }();
    return mode;
}

unsigned long long g_calls = 0;
unsigned long long g_bytes = 0;

}  // namespace

extern "C" ssize_t mvdb_stage8_test_write(int fd, const void *data,
                                          size_t size) {
    ++g_calls;
    if (size == 0) return 0;
    if (fd != STDOUT_FILENO) return ::write(fd, data, size);

    const Mode mode = configured_mode();
    if (mode == kZero) {
        return 0;
    }
    if (mode == kError) {
        errno = EIO;
        return -1;
    }
    if (mode == kEpipe) {
        errno = EPIPE;
        return -1;
    }
    if (mode == kEintr && g_calls <= 4) {
        errno = EINTR;
        return -1;
    }
    const size_t request =
        mode == kPartial || mode == kEintr ? std::min<size_t>(size, 3) : size;
    const ssize_t wrote = ::write(fd, data, request);
    if (wrote > 0) g_bytes += static_cast<unsigned long long>(wrote);
    return wrote;
}

extern "C" unsigned long long mvdb_stage8_test_write_calls() {
    return g_calls;
}

extern "C" unsigned long long mvdb_stage8_test_write_bytes() {
    return g_bytes;
}

extern "C" void mvdb_stage8_test_write_reset() {
    g_calls = 0;
    g_bytes = 0;
}
