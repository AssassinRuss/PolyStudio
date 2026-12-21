#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <string>

static bool file_exists(const std::wstring& path) {
    DWORD attr = GetFileAttributesW(path.c_str());
    return attr != INVALID_FILE_ATTRIBUTES && !(attr & FILE_ATTRIBUTE_DIRECTORY);
}

static bool is_russian_ui() {
    return PRIMARYLANGID(GetUserDefaultUILanguage()) == LANG_RUSSIAN;
}

static std::wstring trim_ws(const std::wstring& s) {
    size_t a = s.find_first_not_of(L" \t\r\n");
    if (a == std::wstring::npos) return L"";
    size_t b = s.find_last_not_of(L" \t\r\n");
    return s.substr(a, b - a + 1);
}

int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR lpCmdLine, int) {
    const bool ru = is_russian_ui();
    wchar_t exe_buf[MAX_PATH * 4];
    DWORD n = GetModuleFileNameW(nullptr, exe_buf, (DWORD)(sizeof(exe_buf) / sizeof(wchar_t)));
    if (n == 0) return 1;

    std::wstring exe_path(exe_buf, n);
    size_t slash = exe_path.find_last_of(L"\\/");
    std::wstring root = (slash != std::wstring::npos) ? exe_path.substr(0, slash) : L".";

    std::wstring candidates[4] = {
        root + L"\\terminal\\python\\pythonw.exe",
        root + L"\\terminal\\python\\python.exe",
        root + L"\\terminal\\.venv\\Scripts\\pythonw.exe",
        root + L"\\terminal\\.venv\\Scripts\\python.exe",
    };
    std::wstring py_exe;
    for (const auto& c : candidates) {
        if (file_exists(c)) {
            py_exe = c;
            break;
        }
    }
    if (py_exe.empty()) {
        MessageBoxW(
            nullptr,
            ru
                ? L"Не найден встроенный Python runtime (terminal\\python\\pythonw.exe или terminal\\.venv).\nПереустановите PolyStudio через установщик."
                : L"Embedded Python runtime not found (terminal\\python\\pythonw.exe or terminal\\.venv).\nPlease reinstall PolyStudio using the installer.",
            L"PolyStudio",
            MB_OK | MB_ICONERROR
        );
        return 2;
    }

    std::wstring app_py = root + L"\\chat_ui\\polystrata_app.py";
    if (!file_exists(app_py)) {
        MessageBoxW(
            nullptr,
            ru
                ? L"Не найден файл chat_ui\\polystrata_app.py рядом с лаунчером."
                : L"Required file chat_ui\\polystrata_app.py was not found next to the launcher.",
            L"PolyStudio",
            MB_OK | MB_ICONERROR
        );
        return 3;
    }

    SetEnvironmentVariableW(L"PYTHONUTF8", L"1");

    std::wstring extra = lpCmdLine ? trim_ws(std::wstring(lpCmdLine)) : L"";
    bool has_port = (extra.find(L"--port") != std::wstring::npos);
    std::wstring cmd = L"\"" + py_exe + L"\" \"" + app_py + L"\"";
    if (!has_port) {
        cmd += L" --port 8080";
    }
    if (!extra.empty()) {
        cmd += L" " + extra;
    }

    STARTUPINFOW si{};
    si.cb = sizeof(si);
    PROCESS_INFORMATION pi{};

    BOOL ok = CreateProcessW(
        py_exe.c_str(),
        &cmd[0],
        nullptr, nullptr, FALSE,
        CREATE_NO_WINDOW,
        nullptr,
        root.c_str(),
        &si, &pi
    );
    if (!ok) {
        MessageBoxW(
            nullptr,
            ru ? L"Не удалось запустить PolyStudio." : L"Failed to launch PolyStudio.",
            L"PolyStudio",
            MB_OK | MB_ICONERROR
        );
        return 4;
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 0;
}
