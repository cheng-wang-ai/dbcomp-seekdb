#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>

typedef int (*fsync_fn)(int);
typedef int (*fdatasync_fn)(int);
typedef int (*ftruncate_fn)(int, off_t);
typedef ssize_t (*pwrite_fn)(int, const void *, size_t, off_t);

static int consume_regular_trigger(int fd, const char *trigger) {
    if (trigger == 0 || trigger[0] == '\0') return 0;
    if (access(trigger, F_OK) != 0) return 0;
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) return 0;
    unlink(trigger);
    return 1;
}

int fsync(int fd) {
    static fsync_fn real_fsync = 0;
    if (real_fsync == 0) {
        real_fsync = (fsync_fn)dlsym(RTLD_NEXT, "fsync");
    }
    if (consume_regular_trigger(fd, getenv("MVDB_FSYNC_TRIGGER"))) {
        errno = EIO;
        return -1;
    }
    return real_fsync(fd);
}

int fdatasync(int fd) {
    static fdatasync_fn real_fdatasync = 0;
    if (real_fdatasync == 0) {
        real_fdatasync = (fdatasync_fn)dlsym(RTLD_NEXT, "fdatasync");
    }
    const char *trigger = getenv("MVDB_FDATASYNC_TRIGGER");
    if (trigger == 0 || trigger[0] == '\0') {
        // Existing regression tests arm the historical fsync trigger.  The
        // production commit path now uses fdatasync, so the same trigger must
        // still fail the actual commit marker durability point.
        trigger = getenv("MVDB_FSYNC_TRIGGER");
    }
    if (consume_regular_trigger(fd, trigger)) {
        errno = EIO;
        return -1;
    }
    return real_fdatasync(fd);
}

int ftruncate(int fd, off_t length) {
    static ftruncate_fn real_ftruncate = 0;
    if (real_ftruncate == 0) {
        real_ftruncate = (ftruncate_fn)dlsym(RTLD_NEXT, "ftruncate");
    }
    const char *trigger = getenv("MVDB_FTRUNCATE_TRIGGER");
    if (trigger != 0 && access(trigger, F_OK) == 0) {
        errno = EIO;
        return -1;
    }
    return real_ftruncate(fd, length);
}

ssize_t pwrite(int fd, const void *buffer, size_t length, off_t offset) {
    static pwrite_fn real_pwrite = 0;
    if (real_pwrite == 0) {
        real_pwrite = (pwrite_fn)dlsym(RTLD_NEXT, "pwrite");
    }
    const char *trigger = getenv("MVDB_PWRITE_TRIGGER");
    if (trigger != 0 && access(trigger, F_OK) == 0) {
        struct stat st;
        if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode)) {
            unlink(trigger);
            size_t allowed = 0;
            const char *limit = getenv("MVDB_PWRITE_ALLOW_BYTES");
            if (limit != 0) {
                errno = 0;
                unsigned long long parsed = strtoull(limit, 0, 10);
                if (errno == 0 && parsed < length) {
                    allowed = (size_t)parsed;
                } else if (errno == 0) {
                    allowed = length;
                }
            }
            if (allowed > 0) {
                // Deliberately leave a partial record on disk, then report an
                // error to the caller's full-write loop.
                (void)real_pwrite(fd, buffer, allowed, offset);
            }
            errno = EIO;
            return -1;
        }
    }
    return real_pwrite(fd, buffer, length, offset);
}
