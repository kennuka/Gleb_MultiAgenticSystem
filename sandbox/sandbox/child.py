"""Executed in a fresh `python -I -S` subprocess with resource limits.

Reads {"code": ..., "data": ...} from stdin, runs the code with a whitelist of builtins
and modules, writes {"ok", "result", "stdout", "error"} as JSON to stdout.
Uses only the standard library on purpose (no site-packages are importable here).
"""

import builtins
import contextlib
import io
import json
import sys

ALLOWED_MODULES = {
    "math",
    "statistics",
    "json",
    "decimal",
    "datetime",
    "fractions",
    "itertools",
    "functools",
    "collections",
}
SAFE_BUILTINS = (
    "abs",
    "all",
    "any",
    "bool",
    "dict",
    "divmod",
    "enumerate",
    "filter",
    "float",
    "format",
    "frozenset",
    "int",
    "isinstance",
    "len",
    "list",
    "map",
    "max",
    "min",
    "pow",
    "print",
    "range",
    "reversed",
    "round",
    "set",
    "slice",
    "sorted",
    "str",
    "sum",
    "tuple",
    "zip",
    "ValueError",
    "ZeroDivisionError",
    "Exception",
    "KeyError",
    "IndexError",
    "TypeError",
    "ArithmeticError",
)
MAX_STDOUT = 4000


def _guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
    if level or name.split(".", 1)[0] not in ALLOWED_MODULES:
        raise ImportError(f"import of {name!r} is not allowed")
    return __import__(name, globals, locals, fromlist, level)


def _jsonable(value):
    json.dumps(value)
    return value


def main() -> None:
    request = json.loads(sys.stdin.read())
    safe = {name: getattr(builtins, name) for name in SAFE_BUILTINS}
    safe["__import__"] = _guarded_import
    scope = {"__builtins__": safe, "data": request.get("data"), "result": None}
    captured = io.StringIO()
    response = {"ok": True, "result": None, "stdout": "", "error": None}
    try:
        with contextlib.redirect_stdout(captured):
            exec(compile(request["code"], "<agent>", "exec"), scope)
        response["result"] = _jsonable(scope.get("result"))
    except BaseException as exc:
        response["ok"] = False
        response["error"] = f"{type(exc).__name__}: {exc}"[:1000]
    response["stdout"] = captured.getvalue()[:MAX_STDOUT]
    sys.__stdout__.write(json.dumps(response, ensure_ascii=False))


if __name__ == "__main__":
    main()
