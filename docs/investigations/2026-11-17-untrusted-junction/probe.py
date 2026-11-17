"""Read-only Windows RedirectionGuard and path probe. No policy changes."""
import ctypes
from ctypes import wintypes as w
import json
import os
import sys

k = ctypes.WinDLL("kernel32", use_last_error=True)
k.GetCurrentProcess.restype = w.HANDLE
k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
k.OpenProcess.restype = w.HANDLE
k.CloseHandle.argtypes = [w.HANDLE]
k.GetProcessMitigationPolicy.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t]
k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
k.CreateFileW.restype = w.HANDLE

def policy(pid):
    handle = k.OpenProcess(0x1000, False, pid)
    if not handle:
        return {"pid": pid, "open_error": ctypes.get_last_error()}
    flags = w.DWORD()
    ok = k.GetProcessMitigationPolicy(handle, 16, ctypes.byref(flags), 4)
    result = {"pid": pid, "ok": bool(ok), "flags": flags.value,
              "enforce": bool(flags.value & 1), "audit": bool(flags.value & 2)}
    if not ok:
        result["error"] = ctypes.get_last_error()
    k.CloseHandle(handle)
    return result

print(json.dumps({"python": sys.executable, "pid": os.getpid(), "ppid": os.getppid()}))
for pid in [os.getpid(), os.getppid()] + [int(p) for p in sys.argv[1:]]:
    print(json.dumps(policy(pid)))

for root in [r"C:\Users\tanitta\Documents\houdini22.0\packages\hvenvloader", r"D:\dev\hvenvloader"]:
    file_path = root + r"\scripts\python\hvenvloader\package_sync.py"
    handle = k.CreateFileW(file_path, 0x80000000, 7, None, 3, 0, None)
    error = ctypes.get_last_error() if handle == w.HANDLE(-1).value else 0
    print(json.dumps({"root": root, "action": "CreateFileW", "winerror": error}))
    if not error:
        k.CloseHandle(handle)
    for action in ["listdir", "read"]:
        try:
            if action == "listdir":
                value = len(os.listdir(root))
            else:
                with open(root + r"\scripts\python\hvenvloader\package_sync.py", "rb") as f:
                    value = len(f.read())
            result = {"root": root, "action": action, "ok": True, "value": value}
        except OSError as exc:
            result = {"root": root, "action": action, "ok": False,
                      "winerror": exc.winerror, "error": str(exc)}
        print(json.dumps(result, ensure_ascii=False))
