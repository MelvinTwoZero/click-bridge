/* Click Bridge.app main executable: runs `python -m clickbridge.gui` in-process
 * with the project's venv, so macOS sees one app (Dock name, icon, Bluetooth
 * and local-network permissions all belong to Click Bridge). */
#include <Python.h>
#include <string.h>
#include <unistd.h>

#ifndef PROJECT_DIR
#error "build with -DPROJECT_DIR=..."
#endif

int main(int argc, char **argv) {
    if (chdir(PROJECT_DIR) != 0) return 1;
    PyConfig cfg;
    PyConfig_InitPythonConfig(&cfg);
    cfg.parse_argv = 0;
    PyStatus st = PyConfig_SetBytesString(&cfg, &cfg.executable, PROJECT_DIR "/.venv/bin/python");
    if (!PyStatus_Exception(st)) st = PyConfig_SetBytesString(&cfg, &cfg.program_name, PROJECT_DIR "/.venv/bin/python");
    if (!PyStatus_Exception(st)) st = PyConfig_SetBytesString(&cfg, &cfg.run_module, "clickbridge.gui");
    char *args[argc + 1];
    int n = 0;
    args[n++] = argv[0];
    for (int i = 1; i < argc; i++)
        if (strncmp(argv[i], "-psn_", 5) != 0) args[n++] = argv[i];  /* old Finder arg */
    if (!PyStatus_Exception(st)) st = PyConfig_SetBytesArgv(&cfg, n, args);
    if (!PyStatus_Exception(st)) st = Py_InitializeFromConfig(&cfg);
    PyConfig_Clear(&cfg);
    if (PyStatus_Exception(st)) Py_ExitStatusException(st);
    return Py_RunMain();
}
