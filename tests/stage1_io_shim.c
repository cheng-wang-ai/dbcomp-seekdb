#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

typedef ssize_t (*pwrite_fn)(int, const void *, size_t, off_t);
typedef int (*sync_fn)(int);

static unsigned long long pwrite_calls = 0;
static unsigned long long fdatasync_calls = 0;
static unsigned long long fsync_calls = 0;

ssize_t pwrite(int fd, const void *buffer, size_t length, off_t offset) {
    static pwrite_fn real_pwrite = 0;
    if (real_pwrite == 0) {
        real_pwrite = (pwrite_fn)dlsym(RTLD_NEXT, "pwrite");
    }
    ++pwrite_calls;
    return real_pwrite(fd, buffer, length, offset);
}

int fdatasync(int fd) {
    static sync_fn real_fdatasync = 0;
    if (real_fdatasync == 0) {
        real_fdatasync = (sync_fn)dlsym(RTLD_NEXT, "fdatasync");
    }
    ++fdatasync_calls;
    return real_fdatasync(fd);
}

int fsync(int fd) {
    static sync_fn real_fsync = 0;
    if (real_fsync == 0) {
        real_fsync = (sync_fn)dlsym(RTLD_NEXT, "fsync");
    }
    ++fsync_calls;
    return real_fsync(fd);
}

__attribute__((destructor)) static void report_counts(void) {
    const char *path = getenv("MVDB_IO_COUNT_FILE");
    if (path == 0 || path[0] == '\0') return;
    FILE *out = fopen(path, "w");
    if (out == 0) return;
    fprintf(out,
            "{\"pwrite\":%llu,\"fdatasync\":%llu,\"fsync\":%llu}\n",
            pwrite_calls, fdatasync_calls, fsync_calls);
    fclose(out);
}
