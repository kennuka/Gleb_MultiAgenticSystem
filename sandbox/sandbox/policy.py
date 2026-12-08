"""Static policy for code written by the analyst agent: what may appear in the AST."""

from __future__ import annotations

import ast

ALLOWED_MODULES = frozenset(
    {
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
)
FORBIDDEN_NAMES = frozenset(
    {
        "__import__",
        "exec",
        "eval",
        "compile",
        "open",
        "input",
        "breakpoint",
        "globals",
        "locals",
        "vars",
        "getattr",
        "setattr",
        "delattr",
        "help",
        "exit",
        "quit",
        "memoryview",
        "__builtins__",
        "__loader__",
        "__spec__",
    }
)
MAX_CODE_LENGTH = 10_000


class PolicyViolation(ValueError):
    pass


def check(code: str) -> ast.Module:
    if len(code) > MAX_CODE_LENGTH:
        raise PolicyViolation(f"код длиннее {MAX_CODE_LENGTH} символов")
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        raise PolicyViolation(f"синтаксическая ошибка: {exc.msg} (строка {exc.lineno})") from exc
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                _check_module(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                raise PolicyViolation("относительный импорт запрещён")
            _check_module(node.module or "")
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            raise PolicyViolation(f"имя {node.id!r} запрещено")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise PolicyViolation(f"обращение к атрибуту {node.attr!r} запрещено")
        elif isinstance(node, (ast.Global, ast.Nonlocal, ast.AsyncFunctionDef, ast.Await)):
            raise PolicyViolation(f"конструкция {type(node).__name__} запрещена")
    return tree


def _check_module(name: str) -> None:
    root = name.split(".", 1)[0]
    if root not in ALLOWED_MODULES:
        raise PolicyViolation(
            f"импорт модуля {name!r} запрещён; разрешены: {', '.join(sorted(ALLOWED_MODULES))}"
        )
