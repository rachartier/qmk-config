#define WIN32_LEAN_AND_MEAN
#define _WIN32_WINNT 0x0600

#include <windows.h>
#include <hidsdi.h>
#include <hidpi.h>
#include <setupapi.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define HOTKEY_CLEAR     9
#define HOTKEY_SLOT_BASE 10
#define HOTKEY_PRIORITY  14

#define MAX_TARGETS 16

static CRITICAL_SECTION g_stdout_lock;
static const char      *g_targets[MAX_TARGETS];
static size_t           g_target_count = 0;
static ULONGLONG        g_suppress_focus_until_ms = 0;
static int              g_last_focused = -1;
static DWORD            g_main_thread_id = 0;
static uint16_t         g_vid = 0x36B0;
static uint16_t         g_pid = 0x313C;
static uint16_t         g_usage_page = 0xFF60;

static int send_hid_report(
    uint8_t value_id,
    const uint8_t payload[12],
    uint16_t vid,
    uint16_t pid,
    uint16_t usage_page
) {
    GUID hid_guid;
    HidD_GetHidGuid(&hid_guid);

    HDEVINFO dev_info = SetupDiGetClassDevsW(
        &hid_guid,
        NULL,
        NULL,
        DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    );
    if (dev_info == INVALID_HANDLE_VALUE) {
        return 1;
    }

    int result = 2;
    for (DWORD index = 0;; index++) {
        SP_DEVICE_INTERFACE_DATA iface_data;
        ZeroMemory(&iface_data, sizeof(iface_data));
        iface_data.cbSize = sizeof(iface_data);

        if (!SetupDiEnumDeviceInterfaces(dev_info, NULL, &hid_guid, index, &iface_data)) {
            break;
        }

        DWORD required_size = 0;
        SetupDiGetDeviceInterfaceDetailW(dev_info, &iface_data, NULL, 0, &required_size, NULL);
        if (required_size < sizeof(SP_DEVICE_INTERFACE_DETAIL_DATA_W)) {
            continue;
        }

        PSP_DEVICE_INTERFACE_DETAIL_DATA_W detail =
            (PSP_DEVICE_INTERFACE_DETAIL_DATA_W)malloc(required_size);
        if (detail == NULL) {
            result = 1;
            break;
        }
        detail->cbSize = sizeof(SP_DEVICE_INTERFACE_DETAIL_DATA_W);

        if (!SetupDiGetDeviceInterfaceDetailW(
                dev_info, &iface_data, detail, required_size, NULL, NULL)) {
            free(detail);
            continue;
        }

        HANDLE handle = CreateFileW(
            detail->DevicePath,
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            NULL,
            OPEN_EXISTING,
            0,
            NULL
        );
        free(detail);

        if (handle == INVALID_HANDLE_VALUE) {
            continue;
        }

        HIDD_ATTRIBUTES attrs;
        ZeroMemory(&attrs, sizeof(attrs));
        attrs.Size = sizeof(attrs);
        if (!HidD_GetAttributes(handle, &attrs) ||
            attrs.VendorID != vid ||
            attrs.ProductID != pid) {
            CloseHandle(handle);
            continue;
        }

        PHIDP_PREPARSED_DATA preparsed = NULL;
        if (!HidD_GetPreparsedData(handle, &preparsed)) {
            CloseHandle(handle);
            continue;
        }

        HIDP_CAPS caps;
        ZeroMemory(&caps, sizeof(caps));
        NTSTATUS caps_status = HidP_GetCaps(preparsed, &caps);
        HidD_FreePreparsedData(preparsed);

        if (caps_status < 0 || caps.UsagePage != usage_page) {
            CloseHandle(handle);
            continue;
        }

        size_t report_len = caps.OutputReportByteLength > 33 ? caps.OutputReportByteLength : 33;
        uint8_t *report = (uint8_t *)calloc(report_len, 1);
        if (report == NULL) {
            CloseHandle(handle);
            result = 1;
            break;
        }

        report[0] = 0x00;
        report[1] = 0x07;
        report[2] = 0x00;
        report[3] = value_id;
        memcpy(report + 4, payload, 12);

        DWORD written = 0;
        BOOL write_ok = WriteFile(handle, report, (DWORD)report_len, &written, NULL);
        free(report);
        CloseHandle(handle);

        result = (write_ok && written == (DWORD)report_len) ? 0 : 1;
        break;
    }

    SetupDiDestroyDeviceInfoList(dev_info);
    return result;
}

static bool is_target_process(const char *name) {
    if (name == NULL) {
        return false;
    }
    for (size_t i = 0; i < g_target_count; i++) {
        if (_stricmp(name, g_targets[i]) == 0) {
            return true;
        }
    }
    return false;
}

static bool get_process_name_for_hwnd(HWND hwnd, char *out, size_t out_size) {
    if (hwnd == NULL || out_size == 0) {
        return false;
    }
    DWORD pid = 0;
    GetWindowThreadProcessId(hwnd, &pid);
    if (pid == 0) {
        return false;
    }

    HANDLE proc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (proc == NULL) {
        return false;
    }

    char path[MAX_PATH];
    DWORD path_len = (DWORD)sizeof(path);
    BOOL ok = QueryFullProcessImageNameA(proc, 0, path, &path_len);
    CloseHandle(proc);
    if (!ok || path_len == 0) {
        return false;
    }

    const char *base = strrchr(path, '\\');
    const char *slash = strrchr(path, '/');
    if (slash != NULL && (base == NULL || slash > base)) {
        base = slash;
    }
    base = (base != NULL) ? (base + 1) : path;

    size_t len = strlen(base);
    if (len >= 4 && _stricmp(base + len - 4, ".exe") == 0) {
        len -= 4;
    }
    if (len == 0 || len >= out_size) {
        return false;
    }

    memcpy(out, base, len);
    out[len] = '\0';
    return true;
}

static void emit_line(const char *json) {
    EnterCriticalSection(&g_stdout_lock);
    fputs(json, stdout);
    fputc('\n', stdout);
    fflush(stdout);
    LeaveCriticalSection(&g_stdout_lock);
}

static void report_foreground_window(HWND hwnd, bool force) {
    char name[MAX_PATH];
    bool has_name = get_process_name_for_hwnd(hwnd, name, sizeof(name));
    bool focused = has_name && is_target_process(name);

    if (!force && g_last_focused == (focused ? 1 : 0)) {
        return;
    }
    g_last_focused = focused ? 1 : 0;

    if (focused) {
        char buf[MAX_PATH + 128];
        snprintf(
            buf,
            sizeof(buf),
            "{\"type\":\"host_app_focus\",\"payload\":{\"focused\":true,\"process\":\"%s\"}}",
            name
        );
        emit_line(buf);
    } else {
        emit_line("{\"type\":\"host_app_focus\",\"payload\":{\"focused\":false}}");
    }
}

typedef struct {
    HWND found;
} focus_search_t;

static BOOL CALLBACK focus_enum_proc(HWND hwnd, LPARAM lparam) {
    if (!IsWindowVisible(hwnd) || GetWindow(hwnd, GW_OWNER) != NULL) {
        return TRUE;
    }
    char name[MAX_PATH];
    if (get_process_name_for_hwnd(hwnd, name, sizeof(name)) && is_target_process(name)) {
        focus_search_t *search = (focus_search_t *)lparam;
        search->found = hwnd;
        return FALSE;
    }
    return TRUE;
}

static bool focus_rex_window(void) {
    focus_search_t search = { NULL };
    EnumWindows(focus_enum_proc, (LPARAM)&search);
    if (search.found == NULL) {
        return false;
    }
    if (IsIconic(search.found)) {
        ShowWindow(search.found, SW_RESTORE);
    }
    return SetForegroundWindow(search.found) != FALSE;
}

static void emit_jump(const char *json) {
    g_suppress_focus_until_ms = GetTickCount64() + 1000ULL;
    if (focus_rex_window()) {
        g_last_focused = 1;
    }
    emit_line(json);
}

static bool parse_slots(const char *spec, uint8_t payload[12]) {
    if (spec == NULL || *spec == '\0') {
        return false;
    }

    const char *p = spec;
    for (int slot = 0; slot < 4; slot++) {
        for (int ch = 0; ch < 3; ch++) {
            if (*p < '0' || *p > '9') {
                return false;
            }
            char *end = NULL;
            unsigned long val = strtoul(p, &end, 10);
            if (end == p || val > 255UL) {
                return false;
            }
            payload[slot * 3 + ch] = (uint8_t)val;
            p = end;

            char expected_sep = (ch < 2) ? ',' : ((slot < 3) ? ';' : '\0');
            if (*p != expected_sep) {
                return false;
            }
            if (expected_sep != '\0') {
                p++;
            }
        }
    }
    return true;
}

static DWORD WINAPI stdin_pump_thread(LPVOID param) {
    (void)param;
    char line[256];
    while (fgets(line, sizeof(line), stdin) != NULL) {
        size_t len = strlen(line);
        while (len > 0 && (line[len - 1] == '\n' || line[len - 1] == '\r' ||
                           line[len - 1] == ' ' || line[len - 1] == '\t')) {
            line[--len] = '\0';
        }
        const char *p = line;
        while (*p == ' ' || *p == '\t') {
            p++;
        }
        if (strncmp(p, "slots ", 6) != 0) {
            continue;
        }
        uint8_t payload[12];
        if (parse_slots(p + 6, payload) &&
            send_hid_report(0x02, payload, g_vid, g_pid, g_usage_page) != 0) {
            fprintf(stderr, "Warning: failed to write Raw HID slots report to Geonix\n");
            fflush(stderr);
        }
    }

    if (g_main_thread_id != 0) {
        PostThreadMessageW(g_main_thread_id, WM_QUIT, 0, 0);
    }
    return 0;
}

static void CALLBACK on_win_event(
    HWINEVENTHOOK hWinEventHook,
    DWORD eventType,
    HWND hwnd,
    LONG idObject,
    LONG idChild,
    DWORD dwEventThread,
    DWORD dwmsEventTime
) {
    (void)hWinEventHook;
    (void)eventType;
    (void)idObject;
    (void)idChild;
    (void)dwEventThread;
    (void)dwmsEventTime;

    if (hwnd == NULL || GetTickCount64() < g_suppress_focus_until_ms) {
        return;
    }
    report_foreground_window(hwnd, false);
}

static void try_register_hotkey(int *registered, size_t *count, int id, UINT vk, const char *label) {
    if (RegisterHotKey(NULL, id, 0, vk)) {
        registered[(*count)++] = id;
    } else {
        fprintf(
            stderr,
            "Warning: failed to register hotkey %s (win32 error %lu)\n",
            label,
            (unsigned long)GetLastError()
        );
        fflush(stderr);
    }
}

static int run_bridge(void) {
    InitializeCriticalSection(&g_stdout_lock);
    g_main_thread_id = GetCurrentThreadId();

    HWINEVENTHOOK hook = SetWinEventHook(
        EVENT_SYSTEM_FOREGROUND,
        EVENT_SYSTEM_FOREGROUND,
        NULL,
        on_win_event,
        0,
        0,
        WINEVENT_OUTOFCONTEXT
    );
    if (hook == NULL) {
        fprintf(stderr, "SetWinEventHook failed (win32 error %lu)\n", (unsigned long)GetLastError());
        DeleteCriticalSection(&g_stdout_lock);
        return 1;
    }

    int    registered[6];
    size_t registered_count = 0;
    try_register_hotkey(registered, &registered_count, HOTKEY_CLEAR, VK_F19, "F19");
    for (int slot = 0; slot < 4; slot++) {
        char label[8];
        snprintf(label, sizeof(label), "F%d", 20 + slot);
        try_register_hotkey(
            registered, &registered_count, HOTKEY_SLOT_BASE + slot, VK_F20 + (UINT)slot, label
        );
    }
    try_register_hotkey(registered, &registered_count, HOTKEY_PRIORITY, VK_F24, "F24");

    HANDLE stdin_thread = CreateThread(NULL, 0, stdin_pump_thread, NULL, 0, NULL);
    report_foreground_window(GetForegroundWindow(), true);

    MSG msg;
    while (GetMessageW(&msg, NULL, 0, 0) > 0) {
        if (msg.message == WM_HOTKEY) {
            int hk_id = (int)msg.wParam;
            if (hk_id == HOTKEY_CLEAR) {
                emit_line("{\"type\":\"clear_all\",\"payload\":{}}");
                continue;
            }
            if (hk_id >= HOTKEY_SLOT_BASE && hk_id < HOTKEY_SLOT_BASE + 4) {
                char buf[64];
                snprintf(
                    buf,
                    sizeof(buf),
                    "{\"type\":\"jump_to_slot\",\"payload\":{\"slot\":%d}}",
                    hk_id - HOTKEY_SLOT_BASE
                );
                emit_jump(buf);
                continue;
            }
            if (hk_id == HOTKEY_PRIORITY) {
                emit_jump("{\"type\":\"jump_to_waiting\",\"payload\":{}}");
                continue;
            }
        }
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }

    for (size_t i = 0; i < registered_count; i++) {
        UnregisterHotKey(NULL, registered[i]);
    }
    UnhookWinEvent(hook);
    if (stdin_thread != NULL) {
        CloseHandle(stdin_thread);
    }
    DeleteCriticalSection(&g_stdout_lock);
    return 0;
}

static bool parse_u16(const char *text, uint16_t *out) {
    if (text == NULL || *text == '\0') {
        return false;
    }
    int base = (strncmp(text, "0x", 2) == 0 || strncmp(text, "0X", 2) == 0) ? 16 : 10;
    const char *digits = (base == 16) ? (text + 2) : text;
    if (*digits == '\0' || *digits == '-' || *digits == '+') {
        return false;
    }
    char *end = NULL;
    unsigned long val = strtoul(text, &end, base);
    if (end == text || *end != '\0' || val > 0xFFFFUL) {
        return false;
    }
    *out = (uint16_t)val;
    return true;
}

static int send_one_shot(const uint8_t payload[12]) {
    int rc = send_hid_report(0x02, payload, g_vid, g_pid, g_usage_page);
    if (rc == 2) {
        fprintf(
            stderr,
            "Geonix Raw HID device (VID 0x%04X, PID 0x%04X, UsagePage 0x%04X) not found\n",
            g_vid,
            g_pid,
            g_usage_page
        );
    } else if (rc != 0) {
        fprintf(stderr, "Failed to write Raw HID report to Geonix\n");
    }
    return rc;
}

int main(int argc, char **argv) {
    g_targets[0] = "rexapp";
    g_targets[1] = "rex";
    g_targets[2] = "rex-win32";
    g_target_count = 3;

    const char *slots_spec = NULL;
    const char *state_arg = NULL;
    char       *process_copy = NULL;

    for (int i = 1; i < argc; i++) {
        const char *flag = argv[i];
        if (i + 1 >= argc) {
            fprintf(stderr, "Missing value for option: %s\n", flag);
            free(process_copy);
            return 1;
        }
        const char *val = argv[++i];

        if (_stricmp(flag, "--slots") == 0) {
            slots_spec = val;
        } else if (_stricmp(flag, "--state") == 0) {
            state_arg = val;
        } else if (_stricmp(flag, "--process") == 0) {
            free(process_copy);
            process_copy = _strdup(val);
            if (process_copy == NULL) {
                return 1;
            }
            g_target_count = 0;
            char *tok = strtok(process_copy, ",");
            while (tok != NULL && g_target_count < MAX_TARGETS) {
                if (*tok != '\0') {
                    g_targets[g_target_count++] = tok;
                }
                tok = strtok(NULL, ",");
            }
        } else if (_stricmp(flag, "--vid") == 0) {
            if (!parse_u16(val, &g_vid)) {
                fprintf(stderr, "Invalid --vid value: %s\n", val);
                free(process_copy);
                return 1;
            }
        } else if (_stricmp(flag, "--pid") == 0) {
            if (!parse_u16(val, &g_pid)) {
                fprintf(stderr, "Invalid --pid value: %s\n", val);
                free(process_copy);
                return 1;
            }
        } else if (_stricmp(flag, "--usage-page") == 0) {
            if (!parse_u16(val, &g_usage_page)) {
                fprintf(stderr, "Invalid --usage-page value: %s\n", val);
                free(process_copy);
                return 1;
            }
        } else {
            fprintf(stderr, "Unknown option: %s\n", flag);
            free(process_copy);
            return 1;
        }
    }

    if (slots_spec != NULL && state_arg != NULL) {
        fprintf(stderr, "--slots and --state cannot be used together\n");
        free(process_copy);
        return 1;
    }

    if (slots_spec != NULL) {
        uint8_t payload[12];
        if (!parse_slots(slots_spec, payload)) {
            fprintf(stderr, "--slots must contain 4 semicolon-separated r,g,b triplets\n");
            free(process_copy);
            return 1;
        }
        int rc = send_one_shot(payload);
        free(process_copy);
        return rc;
    }

    if (state_arg != NULL) {
        uint8_t payload[12] = {0};
        if (strcmp(state_arg, "1") == 0) {
            for (int i = 0; i < 4; i++) {
                payload[i * 3] = 255;
                payload[i * 3 + 1] = 15;
                payload[i * 3 + 2] = 0;
            }
        } else if (strcmp(state_arg, "0") != 0) {
            fprintf(stderr, "--state must be 0 or 1\n");
            free(process_copy);
            return 1;
        }
        int rc = send_one_shot(payload);
        free(process_copy);
        return rc;
    }

    int rc = run_bridge();
    free(process_copy);
    return rc;
}
