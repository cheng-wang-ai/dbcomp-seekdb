// Stage8 test-only getline shim.
//
// This translation unit is linked only into the specially built EINTR test
// executable whose main.cpp was compiled with -DMVDB_STAGE8_TEST_GETLINE.
// It injects a finite number of interrupted reads and then delegates to the
// real C library getline, so the production retry branch in main is exercised
// without signals, LD_PRELOAD or runtime options.
#include <cerrno>
#include <cstdio>
#include <sys/types.h>

extern "C" ssize_t mvdb_stage8_test_getline(char **lineptr, size_t *capacity,
                                             FILE *stream) {
    static unsigned long calls = 0;
    ++calls;
    // Interrupt before the first request and again before the third request.
    // A genuine EOF is delegated and therefore still terminates main's loop.
    if (calls == 1 || calls == 4) {
        errno = EINTR;
        return -1;
    }
    return ::getline(lineptr, capacity, stream);
}
