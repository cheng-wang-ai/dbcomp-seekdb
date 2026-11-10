#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>

typedef int (*fsync_fn)(int);
typedef int (*ftruncate_fn)(int, off_t);

int fsync(int fd) {
    static fsync_fn real_fsync = 0;
    if (real_fsync == 0) {
        real_fsync = (fsync_fn)dlsym(RTLD_NEXT, "fsync");
    }
    const char *trigger = getenv("MVDB_FSYNC_TRIGGER");
    if (trigger != 0 && access(trigger, F_OK) == 0) {
        struct stat st;
        if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode)) {
            unlink(trigger);
            errno = EIO;
            return -1;
        }
    }
    return real_fsync(fd);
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
