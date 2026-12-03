#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <glib.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

static void fail(const char *message)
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

static void check_renderer_launcher(pid_t application)
{
    char *arguments[] = {"flatpak-spawn", "--sandbox", "--no-network", "--directory=/",
        "--sandbox-expose-path-ro-try=/nonexistent-enzim-webkit-probe", "/usr/bin/true", NULL};
    GPid pid = 0;
    GError *error = NULL;
    if (!g_spawn_async(NULL, arguments, NULL, G_SPAWN_SEARCH_PATH | G_SPAWN_DO_NOT_REAP_CHILD,
                      NULL, NULL, &pid, &error))
        fail(error ? error->message : "cannot start the renderer sandbox probe");
    gint64 deadline = g_get_monotonic_time() + 5 * G_TIME_SPAN_SECOND;
    int status = 0;
    while (g_get_monotonic_time() < deadline && (!application || getppid() == application)) {
        pid_t result = waitpid(pid, &status, WNOHANG);
        if (result == pid) {
            g_spawn_close_pid(pid);
            if (!WIFEXITED(status) || WEXITSTATUS(status))
                fail("Flatpak renderer isolation is unavailable; check the Flatpak portal and flatpak-spawn");
            return;
        }
        if (result < 0 && errno != EINTR)
            fail("cannot observe the renderer sandbox probe");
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
    if (defer_probe) {
        /* Exec preserves the parent PID so the application can reap this child. */
        pid_t application = getpid();
        pid_t probe = fork();
        if (probe < 0)
            fail("cannot start the renderer sandbox probe supervisor");
        if (probe == 0) {
            check_renderer_launcher(application);
            _exit(0);
        }
        char *probe_pid = g_strdup_printf("%ld", (long)probe);
        if (!g_setenv("ENZIM_WEBKIT_RENDERER_PROBE_PID", probe_pid, TRUE))
            fail("cannot pass the renderer sandbox probe to the application");
        g_free(probe_pid);
    } else {
        check_renderer_launcher(0);
    }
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
