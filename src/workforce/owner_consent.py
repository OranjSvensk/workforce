# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Windows desktop Hello prompt. No agent-provided input can substitute for verification."""
import ctypes as c
import os
import time
from uuid import UUID

Ptr = c.c_void_p
IID = c.c_ubyte * 16


def guid(value):
    return IID.from_buffer_copy(UUID(value).bytes_le)


def method(obj, slot, *types):
    table = c.cast(obj, c.POINTER(c.POINTER(Ptr))).contents
    return c.WINFUNCTYPE(c.c_long, Ptr, *types)(table[slot])


def check(hr):
    if hr < 0:
        raise OSError("Windows consent API unavailable")


def verify(message=None):
    if os.name != "nt":
        return False  # no other platform has a prompt that agents can't answer
    # Windows SDK UserConsentVerifierInterop.idl and windows.security.credentials.ui.h.
    runtime = c.WinDLL("combase.dll")
    user = c.WinDLL("user32.dll")
    user.GetForegroundWindow.restype = Ptr
    objects = []
    strings = []

    def hstring(text):
        handle = Ptr()
        check(runtime.WindowsCreateString(c.c_wchar_p(text), len(text.encode("utf-16-le"))//2,
                                          c.byref(handle)))
        strings.append(handle)
        return handle

    def output():
        value = Ptr()
        objects.append(value)
        return value

    hr = runtime.RoInitialize(0)
    if hr != -2147417850:  # RPC_E_CHANGED_MODE, caller already initialized as STA.
        check(hr)
    try:
        factory = output()
        cls = hstring("Windows.Security.Credentials.UI.UserConsentVerifier")
        check(runtime.RoGetActivationFactory(cls, guid("39e050c3-4e74-441a-8dc0-b81104df949c"),
                                             c.byref(factory)))
        if message is None:
            return False  # activation probe only
        window = user.GetForegroundWindow()
        if not window:
            return False
        operation = output()
        check(method(factory,6,Ptr,Ptr,Ptr,Ptr)(factory, window, hstring("Workforce approval - "+message),
              guid("fd596ffd-2318-558f-9dbe-d21df43764a5"), c.byref(operation)))
        info = output()
        check(method(operation,0,Ptr,Ptr)(operation,guid("00000036-0000-0000-c000-000000000046"),
                                         c.byref(info)))
        deadline = time.monotonic()+90
        status = c.c_int(-1)
        while time.monotonic()<deadline:
            check(method(info,7,Ptr)(info,c.byref(status)))
            if status.value != 0:
                break
            time.sleep(.1)
        if status.value != 1:
            return False
        result = c.c_int(-1)
        check(method(operation,8,Ptr)(operation,c.byref(result)))
        return result.value == 0
    finally:
        for obj in reversed(objects):
            if obj.value:
                method(obj,2)(obj)
        for value in strings:
            runtime.WindowsDeleteString(value)
        if hr >= 0:
            runtime.RoUninitialize()
