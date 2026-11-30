/* Diagnostic entrypoint. Link without the CRT so Windows only loads Kernel32. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

void WINAPI mainCRTStartup(void) {
    static const char marker[] = "finboard startup reached\n";
    HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
    DWORD written = 0;
    BOOL ok = WriteFile(out, marker, sizeof(marker) - 1, &written, NULL);
    ExitProcess(ok && written == sizeof(marker) - 1 ? 0 : 71);
}
