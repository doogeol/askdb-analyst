"""Windows boundary of the PST opt-in. No new COM object, elevation, forced close or shell."""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import time
from ctypes import wintypes as wt
from pathlib import Path

from . import outlook_live, pst_open


class WinLayer:
    sleep = staticmethod(time.sleep)
    monotonic = staticmethod(time.monotonic)

    def __init__(self):
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.OpenProcess.restype = wt.HANDLE
        self.kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        self.kernel.CloseHandle.argtypes = [wt.HANDLE]
        self.kernel.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
        self.user.GetForegroundWindow.restype = wt.HWND
        self.user.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        self.kernel.GetTickCount.restype = wt.DWORD

    def _ps(self, text, timeout=8):
        code = ("$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
                "$r=&{" + text + "};ConvertTo-Json -InputObject $r -Compress")
        try:
            data = subprocess.run([outlook_live.powershell(), "-NoProfile", "-NonInteractive", "-STA",
                                   "-EncodedCommand", outlook_live.encode(code)], timeout=timeout,
                                  stdin=subprocess.DEVNULL, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            if data.returncode == 0:
                return json.loads(data.stdout.decode("utf-8-sig"))
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        return None

    def outlook_pids(self):
        value = self._ps("$sid=[Diagnostics.Process]::GetCurrentProcess().SessionId;"
                         "$ids=@([Diagnostics.Process]::GetProcessesByName('OUTLOOK')|"
                         "Where-Object {$_.SessionId -eq $sid}|ForEach-Object {$_.Id});@{ids=$ids}")
        if not isinstance(value, dict) or not isinstance(value.get("ids"), list):
            raise OSError("Outlook 프로세스를 확인하지 못했습니다.")
        return value["ids"]

    def _image(self, pid):
        handle = self.kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            buf, size = ctypes.create_unicode_buffer(32768), wt.DWORD(32768)
            if self.kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
        finally:
            self.kernel.CloseHandle(handle)

    def image_path(self, pid):
        return self._image(pid)

    def alive(self, pid):
        if not 0 < pid <= 0xffffffff:
            return False
        handle = self.kernel.OpenProcess(0x100000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5  # access denied is no proof of exit
        try:
            return self.kernel.WaitForSingleObject(wt.HANDLE(handle), 0) != 0
        finally:
            self.kernel.CloseHandle(handle)

    def command_line(self, pid):
        line = self._ps(f'(Get-CimInstance Win32_Process -Filter "ProcessId = {int(pid)}").CommandLine')
        if not isinstance(line, str) or not line:
            return None
        split = ctypes.WinDLL("shell32").CommandLineToArgvW
        split.argtypes = [wt.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
        split.restype = ctypes.POINTER(wt.LPWSTR)
        count = ctypes.c_int()
        parts = split(line, ctypes.byref(count))
        if parts:
            try:
                return parts[:count.value]
            finally:
                self.kernel.LocalFree(ctypes.cast(parts, ctypes.c_void_p))
        return None

    def main_window(self, pid):
        found = []

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def visit(hwnd, unused):
            if self.window_pid(hwnd) == pid and self.window_class(hwnd) == "rctrl_renwnd32":
                found.append(hwnd)
            return not found

        self.user.EnumWindows(visit, 0)
        return found[0] if found else None

    def window_class(self, hwnd):
        name = ctypes.create_unicode_buffer(128)
        self.user.GetClassNameW(wt.HWND(hwnd), name, 128)
        return name.value

    def window_state(self, hwnd):
        handle = wt.HWND(hwnd)
        if not self.user.IsWindowVisible(handle):
            return "hidden"
        if self.user.IsIconic(handle):
            return "minimized"
        return "maximized" if self.user.IsZoomed(handle) else "normal"

    def window_pid(self, hwnd):
        pid = wt.DWORD()
        self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    def foreground(self):
        return self.user.GetForegroundWindow() or 0

    def set_foreground(self, hwnd):
        return bool(self.user.SetForegroundWindow(wt.HWND(hwnd)))

    def show(self, hwnd, how):
        handle = wt.HWND(hwnd)
        self.user.ShowWindowAsync(handle, 4 if how == "normal" else 7)
        if how == "minimized_max":
            class Placement(ctypes.Structure):
                _fields_ = [("length", wt.UINT), ("flags", wt.UINT), ("show", wt.UINT),
                            ("min", wt.POINT), ("max", wt.POINT), ("normal", wt.RECT)]
            data = Placement()
            data.length = ctypes.sizeof(data)
            if self.user.GetWindowPlacement(handle, ctypes.byref(data)):
                data.flags |= 2  # WPF_RESTORETOMAXIMIZED
                data.show = 7
                self.user.SetWindowPlacement(handle, ctypes.byref(data))

    def idle_seconds(self):
        class Info(ctypes.Structure):
            _fields_ = [("size", wt.UINT), ("last", wt.DWORD)]
        value = Info(ctypes.sizeof(Info), 0)
        if self.user.GetLastInputInfo(ctypes.byref(value)):
            return ((self.kernel.GetTickCount() - value.last) & 0xffffffff) / 1000
        return 0

    _COM = ("$app=[Runtime.InteropServices.Marshal]::GetActiveObject('Outlook.Application');"
            "$drafts=$app.Inspectors.Count;$outbox=$app.Session.GetDefaultFolder(4).Items.Count;")

    def com_state(self):
        return self._ps(self._COM + "$stores=@($app.Session.Stores|ForEach-Object {$_.FilePath});"
                        "@{inspectors=$drafts;outbox=$outbox;stores=$stores}")

    def com_quit(self):
        return self._ps(self._COM + "if($drafts -eq 0 -and $outbox -eq 0){$app.Quit();$true}", 15) is True

    def post_close(self, hwnd):
        return bool(self.user.PostMessageW(wt.HWND(hwnd), 0x0010, 0, 0))

    def can_open(self, path):
        try:
            opened = pst_open.open_read(path)
        except pst_open.Denied:
            raise
        except pst_open.Locked:
            return False
        opened.handle.close()
        return True

    def registry_exe(self):
        import winreg

        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\App Paths\OUTLOOK.EXE") as key:
                    value, kind = winreg.QueryValueEx(key, "")
                    if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                        path = Path(os.path.expandvars(value).strip('"'))
                        if (path.is_absolute() and path.name.lower() == "outlook.exe"
                                and not str(path).startswith(("//", "\\\\")) and path.is_file()):
                            return str(path)
            except OSError:
                pass
        return None

    def start(self, exe, args):
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 7  # SW_SHOWMINNOACTIVE
        return subprocess.Popen([exe, *args], startupinfo=startup, shell=False, cwd=str(Path(exe).parent),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid
