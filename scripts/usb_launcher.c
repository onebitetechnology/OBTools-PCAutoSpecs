#define UNICODE
#define _UNICODE
#include <windows.h>
#include <shellapi.h>
#include <wchar.h>
int WINAPI wWinMain(HINSTANCE h, HINSTANCE prev, PWSTR args, int mode) {
    WCHAR root[MAX_PATH], python[MAX_PATH], command[MAX_PATH+8];
    DWORD n=GetModuleFileNameW(NULL,root,MAX_PATH);
    if (!n || n>=MAX_PATH-36 || !wcsrchr(root,L'\\')) {
        MessageBoxW(NULL,L"Extract the complete ZIP to a short path on the USB.", L"PCAutoSpec beta.57",MB_ICONERROR);
        return 1;
    }
    *wcsrchr(root,L'\\')=0;
    swprintf(python, MAX_PATH, L"%ls\\python\\PCAutoSpecUI.exe",root);
    swprintf(command, MAX_PATH+8, L"-B \"%ls\\run.py\"",root);
    if ((INT_PTR)ShellExecuteW(NULL,L"runas",python,command,root,SW_SHOWNORMAL)<=32) {
        MessageBoxW(NULL,L"Launch cancelled or missing components. Extract the complete folder and approve the Windows administrator prompt.",L"PCAutoSpec beta.57",MB_ICONWARNING);
        return 1;
    }
    return 0;
}
