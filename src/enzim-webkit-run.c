#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <glib.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

static _Noreturn void fail(const char *message)
{
    g_printerr("enzim-webkit: %s\n", message);
    exit(64);
}

static char *required(GKeyFile *file, const char *key)
{
    GError *error = NULL;
    char *value = g_key_file_get_string(file, "Runtime", key, &error);
    if (!value || !*value)
        fail(error ? error->message : "incomplete runtime descriptor");
    return value;
}

static void prepend(const char *name, const char *directory)
{
    const char *previous = g_getenv(name);
    char *value = previous && *previous ? g_strconcat(directory, ":", previous, NULL) : g_strdup(directory);
    g_setenv(name, value, TRUE);
    g_free(value);
}

static void check_cpu(const char *cpu)
{
#if defined(__x86_64__)
    __builtin_cpu_init();
    if (!strcmp(cpu, "x86-64"))
        return;
    if (!strcmp(cpu, "x86-64-v2") && __builtin_cpu_supports("x86-64-v2"))
        return;
    if (!strcmp(cpu, "x86-64-v3") && __builtin_cpu_supports("x86-64-v3"))
        return;
#endif
    fail("this engine requires a CPU instruction set unavailable on this system");
}

static char *probe_cache_path_from(const char *abi, const char *version,
                                   const char *boot_id_path,
                                   const char *flatpak_info_path,
                                   const char *flatpak_spawn_path)
{
    const char *no_cache = g_getenv("ENZIM_WEBKIT_NO_PROBE_CACHE");
    if (no_cache && !strcmp(no_cache, "1"))
        return NULL;
    const char *cache_home = g_getenv("XDG_CACHE_HOME");
    if (!cache_home || cache_home[0] != '/')
        return NULL;

    char *boot_id = NULL;
    gsize boot_len = 0;
    if (!g_file_get_contents(boot_id_path, &boot_id, &boot_len, NULL) || !boot_len) {
        g_free(boot_id);
        return NULL;
    }

    char *flatpak_info = NULL;
    gsize info_len = 0;
    if (!g_file_get_contents(flatpak_info_path, &flatpak_info, &info_len, NULL) || !info_len) {
        g_free(boot_id);
        g_free(flatpak_info);
        return NULL;
    }

    char *spawn_bytes = NULL;
    gsize spawn_len = 0;
    if (!g_file_get_contents(flatpak_spawn_path, &spawn_bytes, &spawn_len, NULL) || !spawn_len) {
        g_free(boot_id);
        g_free(flatpak_info);
        g_free(spawn_bytes);
        return NULL;
    }

    GChecksum *checksum = g_checksum_new(G_CHECKSUM_SHA256);
    g_checksum_update(checksum, (const guchar *)"renderer-probe-v2\n", 18);
    g_checksum_update(checksum, (const guchar *)abi, strlen(abi));
    g_checksum_update(checksum, (const guchar *)"\n", 1);
    g_checksum_update(checksum, (const guchar *)version, strlen(version));
    g_checksum_update(checksum, (const guchar *)"\n", 1);
    g_checksum_update(checksum, (const guchar *)boot_id, boot_len);
    g_checksum_update(checksum, (const guchar *)"\n", 1);

    gboolean saw_runtime_commit = FALSE;
    char **lines = g_strsplit(flatpak_info, "\n", -1);
    for (char **it = lines; it && *it; ++it) {
        if (g_str_has_prefix(*it, "app-commit=") ||
            g_str_has_prefix(*it, "runtime-commit=") ||
            g_str_has_prefix(*it, "runtime-extensions=") ||
            g_str_has_prefix(*it, "app-extensions=")) {
            if (g_str_has_prefix(*it, "runtime-commit="))
                saw_runtime_commit = TRUE;
            g_checksum_update(checksum, (const guchar *)*it, strlen(*it));
            g_checksum_update(checksum, (const guchar *)"\n", 1);
        }
    }
    g_strfreev(lines);
    g_free(boot_id);
    g_free(flatpak_info);

    if (!saw_runtime_commit) {
        g_free(spawn_bytes);
        g_checksum_free(checksum);
        return NULL;
    }

    g_checksum_update(checksum, (const guchar *)"flatpak-spawn\n", 14);
    g_checksum_update(checksum, (const guchar *)spawn_bytes, (gssize)spawn_len);
    g_free(spawn_bytes);

    char *filename = g_strdup_printf("renderer-probe.%s.ok", g_checksum_get_string(checksum));
    char *path = g_build_filename(cache_home, "enzim-webkit", filename, NULL);
    g_free(filename);
    g_checksum_free(checksum);
    return path;
}

static char *probe_cache_path(const char *abi, const char *version)
{
    return probe_cache_path_from(abi, version,
        "/proc/sys/kernel/random/boot_id", "/.flatpak-info", "/usr/bin/flatpak-spawn");
}

static gboolean probe_cache_valid(const char *path)
{
    if (!path)
        return FALSE;
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0)
        return FALSE;
    struct stat st;
    char buf[4];
    ssize_t n = 0;
    gboolean ok = fstat(fd, &st) == 0
        && S_ISREG(st.st_mode)
        && st.st_uid == geteuid()
        && (st.st_mode & 0022) == 0
        && st.st_size == 3
        && (n = read(fd, buf, sizeof(buf))) == 3
        && memcmp(buf, "ok\n", 3) == 0;
    close(fd);
    return ok;
}

static void probe_cache_record(const char *path)
{
    if (!path)
        return;
    char *dir = g_path_get_dirname(path);
    if (g_mkdir_with_parents(dir, 0700) == 0)
        g_file_set_contents_full(path, "ok\n", 3, G_FILE_SET_CONTENTS_CONSISTENT, 0600, NULL);
    g_free(dir);
}

static void check_renderer_launcher(pid_t application)
{
    char *arguments[] = {"flatpak-spawn", "--sandbox", "--no-network", "--directory=/",
        "--sandbox-expose-path-ro-try=/nonexistent-enzim-webkit-probe", "/usr/bin/true", NULL};
    GPid pid = 0;
    GError *error = NULL;
    if (!g_spawn_async(NULL, arguments, NULL, G_SPAWN_SEARCH_PATH | G_SPAWN_DO_NOT_REAP_CHILD,
                      NULL, NULL, &pid, &error))
        fail(error ? error->message : "cannot start the renderer sandbox probe");
    /* The first nested Flatpak launch may rebuild the runtime linker cache. */
    gint64 deadline = g_get_monotonic_time() + 30 * G_TIME_SPAN_SECOND;
    int status = 0;
    while (!application || getppid() == application) {
        pid_t result = waitpid(pid, &status, WNOHANG);
        if (result == pid) {
            g_spawn_close_pid(pid);
            if (!WIFEXITED(status) || WEXITSTATUS(status))
                fail("Flatpak renderer isolation is unavailable; check the Flatpak portal and flatpak-spawn");
            return;
        }
        if (result < 0 && errno != EINTR)
            fail("cannot observe the renderer sandbox probe");
        if (g_get_monotonic_time() >= deadline)
            break;
        g_usleep(10000);
    }
    kill(pid, SIGKILL);
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
    g_spawn_close_pid(pid);
    if (application && getppid() != application)
        _exit(64);
    fail("renderer sandbox probe timed out");
}

int main(int argc, char **argv)
{
    char executable[PATH_MAX + 1];
    ssize_t length = readlink("/proc/self/exe", executable, PATH_MAX);
    if (length <= 0 || length == PATH_MAX)
        fail("cannot locate the runtime installation");
    executable[length] = '\0';
    char *bin = g_path_get_dirname(executable);
    char *prefix = g_path_get_dirname(bin);
    char *descriptor = g_build_filename(prefix, "share/enzim-webkit/runtime.ini", NULL);
    GKeyFile *file = g_key_file_new();
    GError *error = NULL;
    if (!g_key_file_load_from_file(file, descriptor, G_KEY_FILE_NONE, &error))
        fail(error ? error->message : "missing runtime descriptor");
    char *abi = required(file, "Abi");
    char *cpu = required(file, "Cpu");
    char *version = required(file, "Version");
    if (argc == 2 && !strcmp(argv[1], "--describe")) {
        g_print("version=%s\nabi=%s\ncpu=%s\nprefix=%s\n", version, abi, cpu, prefix);
        return 0;
    }
    if (argc < 4 || !g_str_has_prefix(argv[1], "--abi=") || strcmp(argv[2], "--"))
        fail("usage: enzim-webkit-run --abi=VERSION -- COMMAND [ARGUMENTS]");
    if (strcmp(argv[1] + strlen("--abi="), abi))
        fail("application and engine ABI versions do not match");
    check_cpu(cpu);
    if (!g_file_test("/.flatpak-info", G_FILE_TEST_IS_REGULAR))
        fail("this launcher requires a Flatpak application");
    if (g_getenv("WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS") &&
        strcmp(g_getenv("WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS"), "0"))
        fail("renderer sandbox disabling is not supported");
    gboolean defer_probe = g_strcmp0(g_getenv("ENZIM_WEBKIT_DEFER_RENDERER_PROBE"), "1") == 0;
    g_unsetenv("ENZIM_WEBKIT_DEFER_RENDERER_PROBE");
    g_unsetenv("ENZIM_WEBKIT_RENDERER_PROBE_PID");
    char *cache_path = probe_cache_path(abi, version);
    if (!probe_cache_valid(cache_path)) {
        if (defer_probe) {
            /* Exec preserves the parent PID so the application can reap this child. */
            pid_t application = getpid();
            pid_t probe = fork();
            if (probe < 0)
                fail("cannot start the renderer sandbox probe supervisor");
            if (probe == 0) {
                check_renderer_launcher(application);
                probe_cache_record(cache_path);
                _exit(0);
            }
            char *probe_pid = g_strdup_printf("%ld", (long)probe);
            if (!g_setenv("ENZIM_WEBKIT_RENDERER_PROBE_PID", probe_pid, TRUE))
                fail("cannot pass the renderer sandbox probe to the application");
            g_free(probe_pid);
        } else {
            check_renderer_launcher(0);
            probe_cache_record(cache_path);
        }
    }
    g_free(cache_path);
    char *library = g_build_filename(prefix, "lib", NULL);
    char *helpers = g_build_filename(prefix, "libexec", NULL);
    char *inspector = g_build_filename(prefix, "share/wpe-webkit-2.0", NULL);
    char *plugins = g_build_filename(prefix, "lib/gstreamer-1.0", NULL);
    prepend("LD_LIBRARY_PATH", library);
    prepend("GST_PLUGIN_PATH_1_0", plugins);
    g_setenv("WEBKIT_EXEC_PATH", helpers, TRUE);
    g_setenv("WEBKIT_INJECTED_BUNDLE_PATH", library, TRUE);
    g_setenv("WEBKIT_INSPECTOR_RESOURCES_PATH", inspector, TRUE);
    g_setenv("ENZIM_WEBKIT_RUNTIME", prefix, TRUE);
    execvp(argv[3], argv + 3);
    fail("cannot execute the application");
}
