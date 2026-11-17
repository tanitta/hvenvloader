"""Attempt a policy change only inside this disposable diagnostic process."""
import ctypes
from ctypes import wintypes as w
import json
import os
import sys

k = ctypes.WinDLL("kernel32", use_last_error=True)
k.GetCurrentProcess.restype = w.HANDLE
k.GetProcessMitigationPolicy.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t]
k.SetProcessMitigationPolicy.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t]
def state():
    flags = w.DWORD()
    if not k.GetProcessMitigationPolicy(k.GetCurrentProcess(), 16, ctypes.byref(flags), 4):
        raise ctypes.WinError(ctypes.get_last_error())
    return flags.value

print(json.dumps({"pid": os.getpid(), "before": state()}))
flags = w.DWORD(int(sys.argv[1]))
ctypes.set_last_error(0)
ok = k.SetProcessMitigationPolicy(16, ctypes.byref(flags), 4)
print(json.dumps({"requested": flags.value, "success": bool(ok),
                  "error": ctypes.get_last_error(), "after": state()}))
try:
    print(json.dumps({"junction_entries": len(os.listdir(r"C:\Users\tanitta\Documents\houdini22.0\packages\hvenvloader"))}))
except OSError as exc:
    print(json.dumps({"winerror": exc.winerror}))
