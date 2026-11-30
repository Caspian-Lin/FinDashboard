/* CRT-free diagnostic for the dependencies of the staged Python runtime. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <winternl.h>
#include <intrin.h>

typedef const char *(__cdecl *GetPythonVersion)(void);

struct image_notification {
    ULONG flags;
    const UNICODE_STRING *full_name;
    const UNICODE_STRING *base_name;
    void *base;
    ULONG image_size;
};

typedef void (CALLBACK *ImageCallback)(ULONG, const struct image_notification *, void *);
typedef LONG (NTAPI *RegisterImageCallback)(ULONG, ImageCallback, void *, void **);
typedef LONG (NTAPI *UnregisterImageCallback)(void *);

struct image_trace {
    volatile LONG count;
    char basenames[24][64];
};

enum { IMAGE_LOADED = 1 };

static void CALLBACK record_image(
    ULONG reason, const struct image_notification *event, void *context
) {
    struct image_trace *trace = context;
    LONG slot;
    unsigned i;
    unsigned length;
    if (reason != IMAGE_LOADED || !event->base_name) {
        return;
    }
    length = event->base_name->Length / sizeof(WCHAR);
    if (!length || length >= ARRAYSIZE(trace->basenames[0])) {
        return;
    }
    slot = _InterlockedIncrement(&trace->count) - 1;
    if (slot >= (LONG)ARRAYSIZE(trace->basenames)) {
        return;
    }
    trace->basenames[slot][0] = '\0';
    for (i = 0; i < length; ++i) {
        WCHAR character = event->base_name->Buffer[i];
        if (character >= L'A' && character <= L'Z') {
            character += L'a' - L'A';
        }
        if (character > 127) {
            trace->basenames[slot][0] = '\0';
            return;
        }
        trace->basenames[slot][i] = (char)character;
    }
    trace->basenames[slot][length] = '\0';
}

struct library {
    const char *label;
    const WCHAR *name;
    BOOL local;
    BOOL python;
};

static const WCHAR path_api[] = L"api-ms-win-core-path-l1-1-0.dll";

static const struct library libraries[] = {
    {"vcruntime140.dll", L"vcruntime140.dll", TRUE, FALSE},
    {"vcruntime140_1.dll", L"vcruntime140_1.dll", TRUE, FALSE},
    {"ucrtbase.dll", L"ucrtbase.dll", FALSE, FALSE},
    {"advapi32.dll", L"advapi32.dll", FALSE, FALSE},
    {"bcrypt.dll", L"bcrypt.dll", FALSE, FALSE},
    {"version.dll", L"version.dll", FALSE, FALSE},
    {"api-ms-win-core-path-l1-1-0.dll", path_api, FALSE, FALSE},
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
    static struct image_trace trace;
    HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
    DWORD end = GetModuleFileNameW(NULL, path, ARRAYSIZE(path));
    HMODULE ntdll = GetModuleHandleW(L"ntdll.dll");
    RegisterImageCallback audit = (RegisterImageCallback)GetProcAddress(ntdll, "LdrRegisterDllNotification");
    UnregisterImageCallback unaudit =
        (UnregisterImageCallback)GetProcAddress(ntdll, "LdrUnregisterDllNotification");
    void *subscription = NULL;
    PROCESS_MITIGATION_CONTROL_FLOW_GUARD_POLICY cfg;
    unsigned i;
    report(out, "probe", "process_id", GetCurrentProcessId());
    if (!end || end >= ARRAYSIZE(path)) {
        report(out, "probe", "path_error", GetLastError());
        ExitProcess(72);
    }
    if (audit && unaudit) {
        report(out, "probe", "registration_status", (DWORD)audit(0, record_image, &trace, &subscription));
    }
    if (GetProcessMitigationPolicy(GetCurrentProcess(), ProcessControlFlowGuardPolicy, &cfg, sizeof(cfg))) {
        report(out, "probe", "cfg_flags", cfg.Flags);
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
        trace.count = 0;
        loaded = LoadLibraryExW(name, NULL, search);
        report(out, candidate->label, "load_error", loaded ? 0 : GetLastError());
        for (LONG j = 0; j < trace.count && j < (LONG)ARRAYSIZE(trace.basenames); ++j) {
            if (trace.basenames[j][0]) {
                report(out, trace.basenames[j], "mapped_before_dynamic_link", 0);
            }
        }
        if (loaded && candidate->name == path_api) {
            FARPROC combine = GetProcAddress(loaded, "PathCchCombineEx");
            report(out, candidate->label, "combine_export_error", combine ? 0 : GetLastError());
            FARPROC skip = GetProcAddress(loaded, "PathCchSkipRoot");
            report(out, candidate->label, "skip_root_export_error", skip ? 0 : GetLastError());
        }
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
    if (subscription) {
        unaudit(subscription);
    }
    ExitProcess(0);
}
