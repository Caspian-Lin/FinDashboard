/* CRT-free diagnostic for the dependencies of the staged Python runtime. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

typedef const char *(__cdecl *GetPythonVersion)(void);

struct library {
    const char *label;
    const WCHAR *name;
    BOOL local;
    BOOL python;
};

static const struct library libraries[] = {
    {"vcruntime140.dll", L"vcruntime140.dll", TRUE, FALSE},
    {"vcruntime140_1.dll", L"vcruntime140_1.dll", TRUE, FALSE},
    {"ucrtbase.dll", L"ucrtbase.dll", FALSE, FALSE},
    {"advapi32.dll", L"advapi32.dll", FALSE, FALSE},
    {"bcrypt.dll", L"bcrypt.dll", FALSE, FALSE},
    {"version.dll", L"version.dll", FALSE, FALSE},
    {"api-ms-win-core-path-l1-1-0.dll", L"api-ms-win-core-path-l1-1-0.dll", FALSE, FALSE},
    {"ws2_32.dll", L"ws2_32.dll", FALSE, FALSE},
    {"python312.dll", L"python312.dll", TRUE, TRUE},
    {"python313.dll", L"python313.dll", TRUE, TRUE},
    {"python314.dll", L"python314.dll", TRUE, TRUE},
    {"python3.dll", L"python3.dll", TRUE, FALSE},
};

static void write_text(HANDLE out, const char *text) {
    DWORD length = 0;
    DWORD written;
    while (text[length]) {
        ++length;
    }
    WriteFile(out, text, length, &written, NULL);
}

static void report(HANDLE out, const char *name, const char *operation, DWORD code) {
    static const char digits[] = "0123456789ABCDEF";
    char value[11];
    unsigned i;
    value[0] = '0';
    value[1] = 'x';
    for (i = 0; i < 8; ++i) {
        value[2 + i] = digits[(code >> (28 - i * 4)) & 15];
    }
    value[10] = '\0';
    write_text(out, name);
    write_text(out, " ");
    write_text(out, operation);
    write_text(out, "=");
    write_text(out, value);
    write_text(out, "\n");
}

static void probe_image_mapping(HANDLE out, const struct library *library, const WCHAR *path) {
    HANDLE file = CreateFileW(
        path, GENERIC_READ | GENERIC_EXECUTE, FILE_SHARE_READ | FILE_SHARE_DELETE,
        NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL
    );
    HANDLE mapping;
    void *view;
    report(out, library->label, "file_rx_error", file == INVALID_HANDLE_VALUE ? GetLastError() : 0);
    if (file == INVALID_HANDLE_VALUE) {
        return;
    }
    mapping = CreateFileMappingW(file, NULL, PAGE_READONLY | SEC_IMAGE, 0, 0, NULL);
    report(out, library->label, "image_section_error", mapping ? 0 : GetLastError());
    if (mapping) {
        view = MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, 0);
        report(out, library->label, "image_view_error", view ? 0 : GetLastError());
        if (view) {
            UnmapViewOfFile(view);
        }
        CloseHandle(mapping);
    }
    CloseHandle(file);
}

void WINAPI mainCRTStartup(void) {
    static WCHAR path[32768];
    HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
    DWORD end = GetModuleFileNameW(NULL, path, ARRAYSIZE(path));
    unsigned i;
    if (!end || end >= ARRAYSIZE(path)) {
        report(out, "probe", "path_error", GetLastError());
        ExitProcess(72);
    }
    while (end && path[end - 1] != L'\\') {
        --end;
    }
    for (i = 0; i < ARRAYSIZE(libraries); ++i) {
        const struct library *candidate = &libraries[i];
        const WCHAR *name = candidate->name;
        DWORD search = LOAD_LIBRARY_SEARCH_SYSTEM32;
        HMODULE loaded;
        if (candidate->local) {
            DWORD j = 0;
            while (name[j] && end + j + 1 < ARRAYSIZE(path)) {
                path[end + j] = name[j];
                ++j;
            }
            if (name[j]) {
                report(out, candidate->label, "path_error", ERROR_FILENAME_EXCED_RANGE);
                continue;
            }
            path[end + j] = L'\0';
            name = path;
            search |= LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR;
            probe_image_mapping(out, candidate, name);
            // This handle is only used to distinguish loader bookkeeping from
            // dependency resolution and DllMain. Never call any exports from it.
            loaded = LoadLibraryExW(name, NULL, search | DONT_RESOLVE_DLL_REFERENCES);
            report(out, candidate->label, "unresolved_load_error", loaded ? 0 : GetLastError());
            if (loaded) {
                FreeLibrary(loaded);
            }
        }
        report(out, candidate->label, "loading", 0);
        loaded = LoadLibraryExW(name, NULL, search);
        report(out, candidate->label, "load_error", loaded ? 0 : GetLastError());
        if (loaded && candidate->python) {
            GetPythonVersion version = (GetPythonVersion)GetProcAddress(loaded, "Py_GetVersion");
            if (!version) {
                report(out, candidate->label, "version_error", GetLastError());
            } else {
                const char *value = version();
                report(out, candidate->label, "version_error", value && *value ? 0 : ERROR_INVALID_DATA);
            }
        }
        if (loaded) {
            FreeLibrary(loaded);
        }
    }
    ExitProcess(0);
}
