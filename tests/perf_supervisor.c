#define _GNU_SOURCE
/* Local measurement helper, never part of the submitted database image.
 * Gate database startup so the driver can snapshot the new cgroup. Keep PID 1
 * alive after child exit and syncfs, until the final counters have been read.
 */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

static volatile sig_atomic_t child_pid;
static void crash_child(int sig) {
    (void)sig;
    if (child_pid > 0) kill((pid_t)child_pid, SIGKILL);
}
static int line_is(const char *expected) {
    char line[64];
    return fgets(line, sizeof(line), stdin) && strcmp(line, expected) == 0;
}
int main(int argc, char **argv) {
    if (argc < 2) return 64;
    struct sigaction action;
    memset(&action, 0, sizeof(action));
    action.sa_handler = crash_child;
    sigemptyset(&action.sa_mask);
    if (sigaction(SIGUSR1, &action, NULL)) return 65;
    fprintf(stderr, "MVDB_BENCH_SUPERVISOR_READY\n");
    fflush(stderr);
    /* Unbuffered stdin is necessary: fgets must not prefetch a DB request. */
    setvbuf(stdin, NULL, _IONBF, 0);
    if (!line_is("MVDB_BENCH_START\n")) return 66;
    pid_t pid = fork();
    if (pid < 0) return 67;
    if (!pid) {
        execvp(argv[1], argv + 1);
        perror("benchmark execvp");
        _exit(127);
    }
    child_pid = pid;
    close(STDOUT_FILENO);
    int status;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) return 68;
    }
    child_pid = 0;
    int code = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
    int fd = open("/data", O_RDONLY | O_DIRECTORY);
    int sync_error = fd < 0 ? errno : 0;
    if (fd >= 0) {
        if (syncfs(fd)) sync_error = errno;
        close(fd);
    }
    fprintf(stderr, "MVDB_BENCH_COMPLETE code=%d sync_errno=%d\n", code, sync_error);
    fflush(stderr);
    /* The driver reads final cgroup counters before releasing this process. */
    if (!line_is("MVDB_BENCH_RELEASE\n")) return 69;
    return sync_error ? 70 : 0;
}
