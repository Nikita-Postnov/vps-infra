#define _GNU_SOURCE
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include <errno.h>

#define DIR "/home/browsec/.config/browsec-desktop"
#define CONFIG DIR "/browbox-config.json"
#define REAL "/opt/Browsec/resources/xray/.npcore-original/browbox"
#define OWNER 65534
#define GROUP 0
#define OLD_GROUP 65534

static int open_directory(const char *path) {
    char buf[4096], *save = NULL, *part;
    int flags = O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC;
    if (path[0] != '/' || strlen(path) >= sizeof(buf)) return -1;
    strcpy(buf, path);
    int fd = open("/", flags);
    if (fd < 0) return -1;
    for (part = strtok_r(buf, "/", &save); part; part = strtok_r(NULL, "/", &save)) {
        if (!strcmp(part, ".") || !strcmp(part, "..")) { close(fd); return -1; }
        int child = openat(fd, part, flags);
        close(fd);
        if (child < 0) return -1;
        fd = child;
    }
    return fd;
}

static int valid_file(const struct stat *s) {
    return S_ISREG(s->st_mode) && s->st_nlink == 1 && s->st_uid == OWNER &&
           (s->st_gid == GROUP || s->st_gid == OLD_GROUP) &&
           (s->st_mode & 07777) == 0660;
}

static int repair_cache(const char *directory) {
    const char *names[] = {"browbox-cache.db", "browbox-cache.db-wal",
                          "browbox-cache.db-shm", "browbox-cache.db-journal"};
    int fds[] = {-1, -1, -1, -1};
    struct stat s, current;
    int result = -1, dfd = open_directory(directory);
    if (dfd < 0) return -1;
    if (fstat(dfd, &s) || s.st_uid != OWNER || s.st_gid != GROUP ||
        (s.st_mode & 07777) != 02730) goto done;
    for (int i = 0; i < 4; i++) {
        fds[i] = openat(dfd, names[i], O_PATH | O_NOFOLLOW | O_CLOEXEC);
        if (fds[i] < 0) { if (errno == ENOENT) continue; goto done; }
        if (fstat(fds[i], &s) || !valid_file(&s)) goto done;
    }
    for (int i = 0; i < 4; i++) {
        char pinned[64];
        if (fds[i] < 0) continue;
        if (fstat(fds[i], &s) || !valid_file(&s)) goto done;
        if (fstatat(dfd, names[i], &current, AT_SYMLINK_NOFOLLOW) ||
            s.st_dev != current.st_dev || s.st_ino != current.st_ino) goto done;
        if (s.st_gid != GROUP) {
            int n = snprintf(pinned, sizeof(pinned), "/proc/self/fd/%d", fds[i]);
            if (n < 0 || (size_t)n >= sizeof(pinned) || chown(pinned, (uid_t)-1, GROUP)) goto done;
        }
        if (fstat(fds[i], &s) || !valid_file(&s) || s.st_gid != GROUP ||
            fstatat(dfd, names[i], &current, AT_SYMLINK_NOFOLLOW) ||
            s.st_dev != current.st_dev || s.st_ino != current.st_ino) goto done;
    }
    result = 0;
done:
    for (int i = 0; i < 4; i++) if (fds[i] >= 0) close(fds[i]);
    close(dfd);
    return result;
}

#ifdef NPCORE_CACHE_TEST
int main(int argc, char **argv) {
    if (geteuid() != 0 || argc != 2) return 2;
    if (repair_cache(argv[1])) { fputs("CACHE_GUARD_REJECTED\n", stderr); return 1; }
    puts("CACHE_GUARD_PASS");
    return 0;
}
#else
int main(int argc, char **argv) {
    if (geteuid() == 0) {
        int run = argc == 5 && !strcmp(argv[1], "run") &&
            !strcmp(argv[2], "--disable-color") && !strcmp(argv[3], "-c") &&
            !strcmp(argv[4], CONFIG);
        int info = argc == 2 && (!strcmp(argv[1], "version") || !strcmp(argv[1], "--help") || !strcmp(argv[1], "-h"));
        int check = argc == 5 && !strcmp(argv[1], "check") &&
            !strcmp(argv[2], "--disable-color") && !strcmp(argv[3], "-c") &&
            !strcmp(argv[4], CONFIG);
        if (!run && !info && !check) { fputs("NPCORE_CACHE_GUARD: unexpected privileged arguments\n", stderr); return 1; }
        if (run && repair_cache(DIR)) { fputs("NPCORE_CACHE_GUARD: cache verification failed\n", stderr); return 1; }
    }
    argv[0] = (char *)REAL;
    execv(REAL, argv);
    fputs("NPCORE_CACHE_GUARD: original executable failed to launch\n", stderr);
    return 1;
}
#endif
