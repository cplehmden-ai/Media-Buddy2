/* Native Finder launcher, no shell or Homebrew required. */
#include <mach-o/dyld.h>
#include <limits.h>
#include <libgen.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv) {
    char executable[PATH_MAX], resolved[PATH_MAX], app[PATH_MAX], python[PATH_MAX], script[PATH_MAX];
    uint32_t size = sizeof(executable);
    if (_NSGetExecutablePath(executable, &size) || !realpath(executable, resolved))
        return 1;
    char *slash = strrchr(resolved, '/');
    if (!slash) return 1;
    *slash = 0;
    slash = strrchr(resolved, '/');
    if (!slash) return 1;
    *slash = 0;
    const char *contents = resolved;
    if (snprintf(app, sizeof(app), "%s/Resources/app", contents) >= sizeof(app) ||
        snprintf(python, sizeof(python), "%s/Resources/runtime/bin/python3.12", contents) >= sizeof(python) ||
        snprintf(script, sizeof(script), "%s/Media_Buddy.py", app) >= sizeof(script))
        return 1;
    unsetenv("PYTHONHOME"); unsetenv("PYTHONPATH"); unsetenv("PYTHONUSERBASE");
    unsetenv("PYTHONSTARTUP");
    setenv("PYTHONNOUSERSITE", "1", 1);
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);
    /* Finder has no shell PATH. Use system commands only; bundled tools
       are located by tool_manager, and configured tools still work. */
    setenv("PATH", "/usr/bin:/bin:/usr/sbin:/sbin", 1);
    if (chdir(app)) { perror("Media-Buddy app directory"); return 1; }
    if (argc == 2 && !strcmp(argv[1], "--verify-runtime")) {
        char *const check[] = {python, "-I", "-B", "-c",
            "import app_paths, PySide6, cv2; print('Media-Buddy launcher OK')", NULL};
        execv(python, check);
        return 1;
    }
    char **args = calloc((size_t)argc + 4, sizeof(char *));
    if (!args) return 1;
    args[0] = python; args[1] = "-I"; args[2] = "-B"; args[3] = script;
    int j = 4;
    for (int i = 1; i < argc; ++i)
        if (strncmp(argv[i], "-psn_", 5)) args[j++] = argv[i];
    execv(python, args);
    perror("Media-Buddy Python launcher");
    return 1;
}
