/* Synapse.app/Contents/MacOS/Synapse: runs the Python inside this app.

   It loads Python into this very process instead of starting it, because macOS
   takes name, icon and permissions from the program that it started itself.
   Built by build.py, which sets PYTHON and LIBRARY to the names of the files. */

#include <dlfcn.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef __APPLE__
#include <mach-o/dyld.h>
#else /* only to try this file on Linux */
#include <unistd.h>
#endif

int main(int n, char **v) {
    char here[PATH_MAX] = "", self[PATH_MAX], library[PATH_MAX + 100], python[PATH_MAX + 100], *end;
    char **args = calloc((size_t)n + 4, sizeof *args);
    int (*run)(int, char **), i;
    void *loaded;
#ifdef __APPLE__
    uint32_t size = sizeof here;
    if (_NSGetExecutablePath(here, &size)) return 1;
#else
    if (readlink("/proc/self/exe", here, sizeof here - 1) < 0) return 1;
#endif
    if (!args || !realpath(here, self)) return 1;
    for (i = 0; i < 2; i++) /* from Contents/MacOS/Synapse to Contents */
        if ((end = strrchr(self, '/'))) *end = 0;
    snprintf(library, sizeof library, "%s/Resources/python/lib/%s", self, LIBRARY);
    snprintf(python, sizeof python, "%s/Resources/python/bin/%s", self, PYTHON);
    if (!(loaded = dlopen(library, RTLD_NOW | RTLD_GLOBAL)) || !(run = (int (*)(int, char **))dlsym(loaded, "Py_BytesMain"))) {
        fprintf(stderr, "Synapse is damaged. Please install it again. (%s)\n", dlerror());
        return 1;
    }
    args[0] = python; /* so Python finds its files, and starts its other processes, as if this were it */
    args[1] = "-I";   /* your own Python settings and packages stay out of it */
    args[2] = "-m";
    args[3] = "synapse.desktop";
    for (i = 1; i < n; i++) args[i + 3] = v[i];
    return run(n + 3, args);
}
