// Keep the taskbar icon in the executable that owns the Qt windows.
// Run beside the USB kit's CPython DLL and its isolated python312._pth.
#define UNICODE
#define _UNICODE
#include <windows.h>
#include <shellapi.h>

typedef int (__cdecl *PythonMain)(int, wchar_t **);

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE prev, PWSTR args, int mode) {
    int argc = 0;
    LPWSTR *argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    HMODULE runtime = LoadLibraryExW(L"python312.dll", NULL,
        LOAD_LIBRARY_SEARCH_APPLICATION_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32);
    PythonMain start = runtime ? (PythonMain)GetProcAddress(runtime, "Py_Main") : NULL;
    if (!start || !argv || argc < 2) {
        MessageBoxW(NULL, L"Extract the complete USB kit and start PCAutoSpec.exe.",
                    L"PCAutoSpec", MB_ICONERROR);
        if (argv) LocalFree(argv);
        return 1;
    }
    int result = start(argc, argv);
    LocalFree(argv);
    return result;
}
