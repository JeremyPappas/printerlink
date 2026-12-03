// PrinterLink.app launcher. Starts the PrinterLink service (Python) as a child process and waits, so
// macOS attributes the service's local-network access to this app: it appears as "PrinterLink" in
// System Settings > Privacy & Security > Local Network. PL_PYTHON is set at build time.
#include <libgen.h>
#include <mach-o/dyld.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <sys/wait.h>
#include <unistd.h>
#ifndef PL_PYTHON
#error "build with -DPL_PYTHON=\"/path/to/venv/bin/python\""
#endif
extern char **environ;
static pid_t child = 0;
static void forward(int sig) { if (child > 0) kill(child, sig); }
int main(void) {
    char *argv[] = {PL_PYTHON, "-I", "-m", "printerlink", "service", "run", NULL};
    signal(SIGTERM, forward); signal(SIGINT, forward); signal(SIGHUP, forward);
    if (posix_spawn(&child, argv[0], NULL, NULL, argv, environ) != 0) { perror("PrinterLink: cannot start service"); return 1; }
    int status = 0;
    while (waitpid(child, &status, 0) < 0) {}
    return WIFEXITED(status) ? WEXITSTATUS(status) : 1;
}
