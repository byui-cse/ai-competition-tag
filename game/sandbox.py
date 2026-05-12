"""
game/sandbox.py — Two-tier agent sandboxing.

Tier 1 (AST):         Static analysis before loading.  Catches banned imports,
                       banned built-in calls, and raw dunder-attribute access.
                       Surfaces clear error messages with line numbers.

Tier 2 (restricted exec):  Runtime enforcement.  The agent source is compiled
                       normally but executed inside a namespace whose
                       __builtins__ has dangerous entries removed and whose
                       __import__ is replaced with a whitelist-enforcing
                       version.  This blocks runtime escapes even if Tier 1 is
                       somehow bypassed.

Note: RestrictedPython's compiler (compile_restricted) was evaluated but
rejected because it prohibits underscore-prefixed variable names and type
annotations — both common in normal Python code.  The restricted-exec approach
used here is more compatible while still blocking practical attack vectors.

Usage
-----
    from game.sandbox import load_agent_restricted, SecurityError

    ns = load_agent_restricted("/path/to/agent.py", "agent_0")
    result = ns.agent_action(messages, memory)
"""

from __future__ import annotations

import ast
import builtins
import sys
import types
from typing import Callable


# ---------------------------------------------------------------------------
# Policy configuration
# ---------------------------------------------------------------------------

# Modules agents are explicitly allowed to import.
ALLOWED_IMPORTS: frozenset[str] = frozenset({
    '__future__',
    'math', 'random', 're', 'copy', 'json',
    'collections', 'itertools', 'functools', 'heapq', 'operator',
    'typing', 'dataclasses', 'enum', 'abc',
    'string', 'struct', 'textwrap', 'pprint',
})

# Built-in names that agents may never call.
BANNED_BUILTIN_CALLS: frozenset[str] = frozenset({
    'exec', 'eval', 'compile', 'open', '__import__',
    'breakpoint', 'input',
})

# Dunder attributes that are normal to define/use on a user class.
# All others are blocked by the AST visitor.
_ALLOWED_DUNDERS: frozenset[str] = frozenset({
    '__init__', '__new__', '__del__',
    '__repr__', '__str__', '__bytes__', '__format__',
    '__bool__', '__len__', '__length_hint__',
    '__eq__', '__ne__', '__lt__', '__le__', '__gt__', '__ge__', '__hash__',
    '__iter__', '__next__', '__contains__',
    '__getitem__', '__setitem__', '__delitem__',
    '__add__', '__sub__', '__mul__', '__truediv__', '__floordiv__',
    '__mod__', '__pow__', '__radd__', '__rsub__', '__rmul__',
    '__and__', '__or__', '__xor__', '__lshift__', '__rshift__',
    '__iadd__', '__isub__', '__imul__', '__itruediv__',
    '__neg__', '__pos__', '__abs__', '__invert__',
    '__enter__', '__exit__',
})

# Built-in names removed from the restricted __builtins__.
# These are the runtime enforcement counterparts to BANNED_BUILTIN_CALLS.
_REMOVED_BUILTINS: frozenset[str] = frozenset({
    'exec', 'eval', 'compile', 'open', '__import__',
    'breakpoint', 'input',
    '__loader__', '__spec__',
})


# ---------------------------------------------------------------------------
# Tier 1 — AST static analysis
# ---------------------------------------------------------------------------

class SecurityError(Exception):
    """Raised when an agent fails the security check."""


class _ASTSecurityVisitor(ast.NodeVisitor):
    """Walk the AST and raise SecurityError on the first policy violation."""

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            top = alias.name.split('.')[0]
            if top not in ALLOWED_IMPORTS:
                raise SecurityError(
                    f"line {node.lineno}: import of '{alias.name}' is not allowed. "
                    f"Permitted modules: {sorted(ALLOWED_IMPORTS)}"
                )
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module is None:
            self.generic_visit(node)
            return
        top = node.module.split('.')[0]
        if top not in ALLOWED_IMPORTS:
            raise SecurityError(
                f"line {node.lineno}: 'from {node.module} import ...' is not allowed. "
                f"Permitted modules: {sorted(ALLOWED_IMPORTS)}"
            )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Name) and node.func.id in BANNED_BUILTIN_CALLS:
            raise SecurityError(
                f"line {node.lineno}: calling '{node.func.id}' is not allowed"
            )
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        attr = node.attr
        if (attr.startswith('__') and attr.endswith('__')
                and attr not in _ALLOWED_DUNDERS):
            raise SecurityError(
                f"line {node.lineno}: access to '{attr}' is not allowed"
            )
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        name = node.id
        # Block direct use of dunder names as bare identifiers (e.g. __builtins__,
        # __import__, __globals__) unless they are a permitted dunder.
        if (name.startswith('__') and name.endswith('__')
                and name not in _ALLOWED_DUNDERS):
            raise SecurityError(
                f"line {node.lineno}: use of '{name}' is not allowed"
            )
        self.generic_visit(node)


def check_agent_source(filepath: str) -> None:
    """
    Tier 1: Parse the agent source and raise SecurityError (or SyntaxError)
    if a violation is found.
    """
    with open(filepath, 'r', encoding='utf-8') as fh:
        source = fh.read()
    tree = ast.parse(source, filename=filepath)
    _ASTSecurityVisitor().visit(tree)


# ---------------------------------------------------------------------------
# Tier 2 — Restricted exec environment
# ---------------------------------------------------------------------------

def _make_import_guard(allowed: frozenset[str]) -> Callable:
    """Return a __import__ that only permits top-level names in *allowed*."""
    def _guarded_import(name, globals_=None, locals_=None, fromlist=(), level=0):
        top = name.split('.')[0]
        if top not in allowed:
            raise ImportError(
                f"Import of '{name}' is not allowed in agent code. "
                f"Permitted modules: {sorted(allowed)}"
            )
        return __import__(name, globals_, locals_, fromlist, level)
    return _guarded_import


def _make_restricted_builtins() -> dict:
    """
    Build a __builtins__ dict from the real builtins with dangerous entries
    removed and __import__ replaced by our whitelist guard.
    """
    safe = vars(builtins).copy()
    for name in _REMOVED_BUILTINS:
        safe.pop(name, None)
    safe['__import__'] = _make_import_guard(ALLOWED_IMPORTS)
    return safe


def load_agent_restricted(filepath: str, module_name: str) -> types.SimpleNamespace:
    """
    Apply both tiers and return a namespace with a callable ``agent_action``.
    The returned object is a drop-in replacement for the module returned by
    the old ``load_agent_module``.

    Raises
    ------
    SecurityError   — Tier 1 or Tier 2 policy violation.
    SyntaxError     — The file is not valid Python.
    AttributeError  — The file does not define a callable ``agent_action``.
    """
    # ── Tier 1 ────────────────────────────────────────────────────────────────
    check_agent_source(filepath)

    # ── Tier 2 ────────────────────────────────────────────────────────────────
    with open(filepath, 'r', encoding='utf-8') as fh:
        source = fh.read()

    code = compile(source, filepath, 'exec')

    restricted_globals: dict = {
        '__builtins__': _make_restricted_builtins(),
        '__name__':     module_name,
        '__file__':     filepath,
    }

    module = types.ModuleType(module_name)
    module.__file__ = filepath
    module.__dict__.update(restricted_globals)

    previous_module = sys.modules.get(module_name)
    sys.modules[module_name] = module
    try:
        exec(code, module.__dict__)  # noqa: S102 — intentional restricted exec
    finally:
        if previous_module is None:
            sys.modules.pop(module_name, None)
        else:
            sys.modules[module_name] = previous_module

    agent_action = module.__dict__.get('agent_action')
    if not callable(agent_action):
        raise AttributeError(
            f"Agent file {filepath!r} must define a callable 'agent_action'"
        )

    return types.SimpleNamespace(agent_action=agent_action)
