"""Runs one agent script with everything but computing taken away.

Started by `sandbox.run_python` as a program of its own, on the plain standard library. It reads
{"source", "names"} from stdin, gives up its rights, runs the script, and writes
{"ok", "output"} to stdout. `sandbox.check_code` has already refused what can be seen in the
text; this holds if something slips past it:

1. `confine` asks the operating system: no writing to the user's files, no second process, a
   memory limit. If that fails, nothing runs.
2. An audit hook refuses every file, network, process and memory operation Python reports. It
   can't be removed once set.
3. The script gets a short list of builtins and imports.
"""

from __future__ import annotations

import ast
import builtins
import importlib
import io
import json
import sys
from typing import Any

MEMORY = 512 * 1024 * 1024
MOST_OUTPUT = 4000  # characters

# What Python may report while computing. Anything else is refused.
_FINE = frozenset(
    {"compile", "exec", "builtins.id", "sys._getframe", "sys._getframemodulename", "time.sleep"}
    | {
        "object.__getattr__",
        "object.__setattr__",
        "object.__delattr__",
        "sys.excepthook",
        "sys.unraisablehook",
    }
)
_NO_BUILTIN = frozenset(
    {"open", "eval", "exec", "compile", "input", "breakpoint", "globals", "locals", "vars"}
    | {"getattr", "setattr", "delattr", "memoryview", "help", "exit", "quit", "copyright"}
    | {"credits", "license"}
)


def confine() -> None:
    """Give up rights for good. Raises OSError when the system refuses."""
    if sys.platform == "win32":
        _confine_windows()
    else:
        import resource

        for what, limit in (
            (resource.RLIMIT_AS, MEMORY),
            (resource.RLIMIT_FSIZE, 0),  # every write to a file fails
            (resource.RLIMIT_NPROC, 0),
        ):
            resource.setrlimit(what, (limit, limit))


def _confine_windows() -> None:
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes as w

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32.GetCurrentProcess.restype = w.HANDLE
    k32.CreateJobObjectW.restype = w.HANDLE
    k32.CreateJobObjectW.argtypes = [w.LPVOID, w.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
    k32.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    k32.CloseHandle.argtypes = [w.HANDLE]
    adv.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
    adv.ConvertStringSidToSidW.argtypes = [w.LPCWSTR, ctypes.POINTER(w.LPVOID)]
    adv.SetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
    adv.GetLengthSid.argtypes = [w.LPVOID]

    def must(ok: Any) -> None:
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

    class Basic(ctypes.Structure):
        _fields_ = (
            ("process_time", ctypes.c_int64),
            ("job_time", ctypes.c_int64),
            ("flags", w.DWORD),
            ("min_set", ctypes.c_size_t),
            ("max_set", ctypes.c_size_t),
            ("processes", w.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority", w.DWORD),
            ("scheduling", w.DWORD),
        )

    class Limits(ctypes.Structure):
        _fields_ = (
            ("basic", Basic),
            ("io", ctypes.c_uint64 * 6),
            ("process_memory", ctypes.c_size_t),
            ("job_memory", ctypes.c_size_t),
            ("peak_process", ctypes.c_size_t),
            ("peak_job", ctypes.c_size_t),
        )

    limits = Limits()
    limits.basic.flags = 0x8 | 0x100  # a number of processes, memory per process
    limits.basic.processes = 1
    limits.process_memory = MEMORY
    me = k32.GetCurrentProcess()
    job = k32.CreateJobObjectW(None, None)
    must(job)
    must(k32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
    must(k32.AssignProcessToJobObject(job, me))
    k32.CloseHandle(job)  # the limits stay for as long as the process lives

    # Low integrity: Windows then refuses writes to anything of the user's.
    class Label(ctypes.Structure):
        _fields_ = (("sid", w.LPVOID), ("attributes", w.DWORD))

    token, sid = w.HANDLE(), w.LPVOID()
    must(adv.OpenProcessToken(me, 0x0080 | 0x0008, ctypes.byref(token)))
    must(adv.ConvertStringSidToSidW("S-1-16-4096", ctypes.byref(sid)))
    label = Label(sid, 0x20)
    size = ctypes.sizeof(label) + adv.GetLengthSid(sid)
    must(adv.SetTokenInformation(token, 25, ctypes.byref(label), size))
    k32.CloseHandle(token)


def _guard() -> None:
    fine = _FINE

    def refuse(event: str, _args: Any) -> None:
        if event not in fine:
            raise PermissionError(f"not allowed here: {event}")

    sys.addaudithook(refuse)


class _Output(io.StringIO):
    def write(self, s: str) -> int:
        if self.tell() + len(s) > MOST_OUTPUT:
            super().write(s[: MOST_OUTPUT - self.tell()])
            raise OverflowError(f"printed more than {MOST_OUTPUT} characters: print a summary")
        return super().write(s)


def _builtins(modules: frozenset[str]) -> dict[str, Any]:
    real = builtins.__import__

    def bring(name: str, *args: Any, **more: Any) -> Any:
        if name.split(".")[0] not in modules and name != "_strptime":  # datetime.strptime's own
            raise ImportError(f"import not allowed: {name}")
        return real(name, *args, **more)

    every = {k: v for k, v in vars(builtins).items() if k not in _NO_BUILTIN}
    return {**every, "__import__": bring}


def _run(source: str, names: dict[str, Any], modules: frozenset[str]) -> tuple[bool, str]:
    out = _Output()
    tree = ast.parse(source)
    last = tree.body[-1] if tree.body else None
    if isinstance(last, ast.Expr) and not (
        isinstance(last.value, ast.Call)
        and isinstance(last.value.func, ast.Name)
        and last.value.func.id == "print"
    ):  # show the value of a last line, as a notebook does
        shown = ast.Call(ast.Name("print", ast.Load()), [last.value], [])
        tree.body[-1] = ast.fix_missing_locations(ast.copy_location(ast.Expr(shown), last))
    scope = {"__name__": "__main__", "__builtins__": _builtins(modules), **names}
    program = compile(tree, "<script>", "exec")
    sys.stdout = out
    try:
        exec(program, scope)
    except BaseException as e:
        line, tb = 0, e.__traceback__
        while tb:
            if tb.tb_frame.f_code.co_filename == "<script>":
                line = tb.tb_lineno
            tb = tb.tb_next
        return False, f"{out.getvalue()}\n{type(e).__name__} on line {line}: {str(e)[:500]}".strip()
    finally:
        sys.stdout = sys.__stdout__
    return True, out.getvalue().strip()


def main() -> None:
    asked = json.loads(sys.stdin.buffer.read())
    modules = frozenset(asked["modules"])
    for name in sorted(modules):  # nothing can be read once the guard is up
        importlib.import_module(name)
    importlib.import_module("_strptime")
    reply = sys.stdout.buffer
    confine()
    for name in [m for m in sys.modules if m.split(".")[0] in ("ctypes", "_ctypes")]:
        del sys.modules[name]
    _guard()
    ok, output = _run(asked["source"], asked["names"], modules)
    reply.write(json.dumps({"ok": ok, "output": output}).encode())
    reply.flush()


if __name__ == "__main__":
    main()
