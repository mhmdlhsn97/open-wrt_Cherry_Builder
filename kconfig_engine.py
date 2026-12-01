"""KconfigLib-backed engine for reading and writing OpenWrt ``.config`` files.

Wraps the vendored Kconfiglib (``third_party/kconfiglib``) so the app gets the
real Kconfig semantics (expressions, choices, ranges, generated package menus)
instead of the simplified regex parser in ``kconfig.py``.

OpenWrt-specific quirks are handled in :class:`OpenWrtKconfig`:

* bare ``modules`` type keyword -> ``option modules``
* ``reset if ...`` (OpenWrt patch) -> ignored
* glob ``source`` that matches nothing -> optional ``osource``
* ``source`` paths relative to the including file -> ``rsource``
* ``select`` dependency cycles -> recorded and broken during evaluation

See ``third_party/kconfiglib/README.md`` for details.
"""

from __future__ import annotations

import io
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional

BASE_DIR = Path(__file__).parent.absolute()
_VENDOR_DIR = BASE_DIR / "third_party" / "kconfiglib"
if str(_VENDOR_DIR) not in sys.path:
    sys.path.insert(0, str(_VENDOR_DIR))

import kconfiglib  # noqa: E402  (path set up above)

KCONFIGLIB_VERSION = ".".join(str(part) for part in kconfiglib.VERSION)

# OpenWrt's generated package/target metadata produces very deep dependency
# expressions (thousands of nested AND/OR terms). The default limit is far too
# low; parsing additionally runs in a thread with a large stack.
if sys.getrecursionlimit() < 30000:
    sys.setrecursionlimit(30000)


# ---------------------------------------------------------------------------
# Compatibility with OpenWrt's Kconfig dialect
# ---------------------------------------------------------------------------

# Dependency cycles found while parsing (e.g. PACKAGE_libcurl <-> LIBCURL_LDAP)
_DEP_CYCLES: List[tuple] = []
# Symbols currently being evaluated, used to break recursive expressions
_EVAL_STACK = set()


def _record_dep_loop(loop, cur):
    """Record select/depends cycles instead of raising (the C tool warns)."""
    if cur is loop[0]:
        _DEP_CYCLES.append(tuple(getattr(item, "name", "?") for item in loop))
    return None


if hasattr(kconfiglib, "_found_dep_loop"):
    kconfiglib._found_dep_loop = _record_dep_loop

def _iterative_expr_value(root):
    """Iterative equivalent of ``kconfiglib.expr_value``.

    OpenWrt's generated metadata produces expression trees with tens of
    thousands of nested terms, which blows Python's recursion limit. This
    post-order walk evaluates them with an explicit stack and breaks cycles by
    treating a re-entered expression as ``n`` (the same result the C kconfig
    gets from its SYMBOL_CALCULATING guard).
    """
    values = []
    stack = [(root, False)]
    active = set()

    while stack:
        expr, expanded = stack.pop()

        if expr.__class__ is not tuple:
            values.append(expr.tri_value)
            continue

        key = id(expr)
        if not expanded:
            if key in active:
                values.append(0)  # cycle
                continue
            active.add(key)
            stack.append((expr, True))
            operator = expr[0]
            if operator is not kconfiglib.NOT:
                stack.append((expr[2], False))
            stack.append((expr[1], False))
            continue

        active.discard(key)
        operator = expr[0]

        if operator is kconfiglib.NOT:
            values.append(2 - values.pop())
            continue

        v2 = values.pop()
        v1 = values.pop()

        if operator is kconfiglib.AND:
            values.append(0 if not v1 else min(v1, v2))
            continue
        if operator is kconfiglib.OR:
            values.append(2 if v1 == 2 else max(v1, v2))
            continue

        # Relation (<, <=, >, >=, =, !=)
        left, right = expr[1], expr[2]
        if left.orig_type is kconfiglib.STRING and right.orig_type is kconfiglib.STRING:
            comparison = kconfiglib._strcmp(left.str_value, right.str_value)
        else:
            try:
                comparison = kconfiglib._sym_to_num(left) - kconfiglib._sym_to_num(right)
            except ValueError:
                comparison = kconfiglib._strcmp(left.str_value, right.str_value)
        matched = (
            comparison == 0 if operator is kconfiglib.EQUAL else
            comparison != 0 if operator is kconfiglib.UNEQUAL else
            comparison < 0 if operator is kconfiglib.LESS else
            comparison <= 0 if operator is kconfiglib.LESS_EQUAL else
            comparison > 0 if operator is kconfiglib.GREATER else
            comparison >= 0
        )
        values.append(2 * int(matched))

    return values[-1] if values else 0


kconfiglib.expr_value = _iterative_expr_value


def _guard_property(cls, name, fallback):
    getter = getattr(cls, name).fget

    def guarded(self):
        key = (name, id(self))
        if key in _EVAL_STACK:
            return fallback
        _EVAL_STACK.add(key)
        try:
            return getter(self)
        finally:
            _EVAL_STACK.discard(key)

    guarded.__doc__ = getter.__doc__
    setattr(cls, name, property(guarded))


for _property_name, _fallback in (("visibility", 0), ("tri_value", 0), ("str_value", "n")):
    _guard_property(kconfiglib.Symbol, _property_name, _fallback)



# ---------------------------------------------------------------------------
# Kconfig subclass with OpenWrt dialect support
# ---------------------------------------------------------------------------

class OpenWrtKconfig(kconfiglib.Kconfig):
    """Kconfiglib parser that understands OpenWrt's Kconfig extensions."""

    extensions: Dict[str, int] = {}
    srctree_root = ""

    _SOURCE_RE = re.compile(r'(?m)^([ \t]*)source([ \t]+)"([^"]*)"([^\n]*)$')
    _MODULES_RE = re.compile(r'(?m)^([ \t]*)modules[ \t]*$')
    _RESET_RE = re.compile(r'(?m)^([ \t]*)reset([ \t].*)?$')

    def __init__(self, tree):
        self.srctree_root = str(Path(tree).resolve())
        entry = os.path.join(self.srctree_root, "Config.in")
        if not os.path.isfile(entry):
            raise FileNotFoundError(f"Config.in not found in {self.srctree_root}")
        super().__init__(entry, warn_to_stderr=False)

    @classmethod
    def _count(cls, key):
        cls.extensions[key] = cls.extensions.get(key, 0) + 1

    def _open(self, filename, mode):
        handle = super()._open(filename, mode)
        if mode != "r":
            return handle
        try:
            text = handle.read()
        finally:
            handle.close()
        type(self)._count("files")
        text = self._MODULES_RE.sub(self._rewrite_modules, text)
        text = self._RESET_RE.sub(self._rewrite_reset, text)
        text = self._SOURCE_RE.sub(lambda match: self._rewrite_source(match, filename), text)
        return io.StringIO(text)

    def _rewrite_modules(self, match):
        type(self)._count("bare_modules")
        return f"{match.group(1)}option modules"

    def _rewrite_reset(self, match):
        type(self)._count("reset")
        return f"{match.group(1)}# OpenWrt 'reset' directive ignored by the web editor"

    def _rewrite_source(self, match, filename):
        indent, separator, path, rest = match.groups()
        if any(char in path for char in "*?["):
            if not os.path.isabs(path):
                type(self)._count("glob_source")
                return f'{indent}osource{separator}"{path}"{rest}'
            return match.group(0)
        root_path = path if os.path.isabs(path) else os.path.join(self.srctree_root, path)
        if not os.path.exists(root_path):
            relative_path = os.path.join(os.path.dirname(filename), path)
            if os.path.exists(relative_path):
                type(self)._count("relative_source")
                return f'{indent}rsource{separator}"{path}"{rest}'
        return match.group(0)


def _construct(tree):
    """Build an OpenWrtKconfig with $srctree set and the tree as cwd."""
    tree = str(Path(tree).resolve())
    previous_srctree = os.environ.get("srctree")
    previous_cwd = os.getcwd()
    os.environ["srctree"] = tree
    os.chdir(tree)
    try:
        return OpenWrtKconfig(tree)
    finally:
        os.chdir(previous_cwd)
        if previous_srctree is None:
            os.environ.pop("srctree", None)
        else:
            os.environ["srctree"] = previous_srctree


def _run_with_big_stack(func):
    """Run func in a thread with a large stack (OpenWrt expressions are deep)."""
    result = {}
    failure = {}

    def work():
        try:
            result["value"] = func()
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller
            failure["error"] = exc

    try:
        previous_stack = threading.stack_size(64 * 1024 * 1024)
    except (ValueError, RuntimeError):
        previous_stack = None

    previous_limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(previous_limit, 100000))
    try:
        thread = threading.Thread(target=work, name="kconfig-parse")
        thread.start()
        thread.join()
    finally:
        sys.setrecursionlimit(previous_limit)
        if previous_stack is not None:
            try:
                threading.stack_size(previous_stack)
            except (ValueError, RuntimeError):
                pass

    if "error" in failure:
        raise failure["error"]
    return result["value"]


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

_CONFIG_LINE_RE = re.compile(r'^(?:# )?CONFIG_([A-Za-z0-9_]+)(?:=.*| is not set)$')
_TYPE_NAMES = {
    kconfiglib.BOOL: "bool",
    kconfiglib.TRISTATE: "tristate",
    kconfiglib.STRING: "string",
    kconfiglib.INT: "int",
    kconfiglib.HEX: "hex",
}


def _truth(expr):
    """Evaluate a Kconfig expression to a bool, treating errors as 'n'."""
    if expr is None:
        return True
    try:
        return kconfiglib.expr_value(expr) != 0
    except Exception:  # noqa: BLE001 - never let a bad expression kill the request
        return False


def _expr_text(expr, limit=240):
    """Compact, truncated string form of an expression for the UI."""
    try:
        text = " ".join(kconfiglib.expr_str(expr).split())
    except Exception:  # noqa: BLE001
        return ""
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _config_header(text):
    """Return the leading comment block of an existing .config, or None."""
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or not stripped:
            lines.append(line)
            continue
        break
    header = "\n".join(lines).strip("\n")
    return header + "\n" if header else None


class KconfigEngine:
    """Parsed OpenWrt Kconfig tree plus its current .config values."""

    def __init__(self, tree):
        self.tree_path = Path(tree).resolve()
        self.config_path = self.tree_path / ".config"
        self.config_header = None
        self.loaded_names = set()
        self.warnings: List[str] = []
        self._tree_cache = {}
        self._stats_cache = None
        self._gzip_cache = {}

        OpenWrtKconfig.extensions = {}
        _DEP_CYCLES.clear()
        started = time.time()
        self.kconf = _run_with_big_stack(lambda: _construct(self.tree_path))
        self.parse_seconds = time.time() - started

        self.extensions = dict(OpenWrtKconfig.extensions)
        self.dep_cycles = list(_DEP_CYCLES)
        if self.dep_cycles:
            self.warnings.append(
                f"{len(self.dep_cycles)} select dependency cycle(s) tolerated "
                "(matches OpenWrt's own kconfig)"
            )
        self._load_config()

    # -- configuration ------------------------------------------------
    def _load_config(self):
        if not self.config_path.is_file():
            return
        text = self.config_path.read_text(errors="replace")
        self.config_header = _config_header(text)
        names = set()
        for line in text.splitlines():
            match = _CONFIG_LINE_RE.match(line.strip())
            if match:
                names.add(match.group(1))
        self.kconf.load_config(str(self.config_path))
        # Keep symbols that were present in the file in the next .config even
        # when they are invisible and equal to their default. The C tools do
        # the same (SYMBOL_WRITE is sticky once a symbol was read).
        for name in names:
            symbol = self.kconf.syms.get(name)
            if symbol is not None:
                symbol.str_value  # force value calculation
                symbol._write_to_conf = True
        self.loaded_names = names

    def values(self) -> Dict[str, str]:
        """Current value of every loaded or user-visible symbol."""
        values = {}
        for name in sorted(self.loaded_names):
            symbol = self.kconf.syms.get(name)
            if symbol is not None:
                values[name] = symbol.str_value
        for name, symbol in self.kconf.syms.items():
            if name in values or not symbol.visibility:
                continue
            if any(node.prompt for node in symbol.nodes):
                values[name] = symbol.str_value
        return values

    def stats(self) -> Dict[str, object]:
        if self._stats_cache is not None:
            return dict(self._stats_cache)
        visible = 0
        for symbol in self.kconf.syms.values():
            if symbol.visibility and any(node.prompt for node in symbol.nodes):
                visible += 1
        result = {
            "symbols": len(self.kconf.syms),
            "visible_symbols": visible,
            "choices": len(self.kconf.named_choices),
            "config_symbols": len(self.loaded_names),
            "config_exists": self.config_path.is_file(),
            "parse_seconds": round(self.parse_seconds, 2),
            "kconfiglib": KCONFIGLIB_VERSION,
            "extensions": self.extensions,
            "dependency_cycles": len(self.dep_cycles),
            "warnings": list(self.warnings),
        }
        self._stats_cache = dict(result)
        return result


    # -- writing ------------------------------------------------------
    def set_values(self, selections: Dict[str, str]) -> int:
        """Apply symbol values without writing the .config yet."""
        applied = 0
        for name, value in (selections or {}).items():
            if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_]+', name):
                continue
            symbol = self.kconf.syms.get(name)
            if symbol is None:
                continue
            text = "" if value is None else str(value).strip()
            if symbol.orig_type in (kconfiglib.BOOL, kconfiglib.TRISTATE):
                lowered = text.lower()
                if lowered in ("1", "true", "yes", "on", "y"):
                    text = "y"
                elif lowered in ("2", "module", "m"):
                    text = "m"
                else:
                    text = "n"
            symbol.set_value(text)
            applied += 1
        if applied:
            self._tree_cache.clear()
            self._stats_cache = None
            self._gzip_cache.clear()
        return applied

    def save(self) -> Path:
        """Write the current values to <tree>/.config (keeps .config.old)."""
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.kconf.write_config(str(self.config_path), header=self.config_header)
        self._tree_cache.clear()
        self._stats_cache = None
        self._gzip_cache.clear()
        return self.config_path


    # -- serialisation ------------------------------------------------
    def tree(self, mode: str = "visible", query: str = "") -> Dict[str, object]:
        """Flat list of menu nodes with depth, ready for the web editor."""
        include_hidden = str(mode).lower() == "all"
        query_l = (query or "").strip().lower()
        cache_key = (include_hidden, query_l)
        if cache_key in self._tree_cache:
            return self._tree_cache[cache_key]
        nodes: List[dict] = []
        stats = {"symbols": 0, "menus": 0, "choices": 0, "comments": 0, "visible": 0}

        def matches(text):
            return not query_l or query_l in (text or "").lower()

        def emit(entry, extra_text=""):
            stats["visible"] += 1
            if query_l and not (
                matches(entry.get("name")) or matches(entry.get("prompt"))
                or matches(entry.get("help")) or matches(entry.get("text"))
                or matches(extra_text)
            ):
                return
            nodes.append(entry)

        def walk(node, depth):
            while node is not None:
                item = node.item
                prompt = node.prompt[0] if node.prompt else ""
                help_text = getattr(node, "help", None) or ""
                visible = _truth(node.dep) and (
                    node.prompt is None or _truth(node.prompt[1])
                )
                visibility_expr = getattr(node, "visibility", None)
                if visibility_expr is not None:
                    visible = visible and _truth(visibility_expr)

                if item is kconfiglib.MENU:
                    if prompt:
                        stats["menus"] += 1
                        if visible or include_hidden:
                            emit({
                                "type": "menu",
                                "name": prompt,
                                "prompt": prompt,
                                "depth": depth,
                                "visible": bool(visible),
                                "help": help_text,
                            })
                        child_depth = depth + 1
                    else:
                        child_depth = depth  # implicit submenu from 'depends on'
                elif item is kconfiglib.COMMENT:
                    if visible or include_hidden:
                        stats["comments"] += 1
                        emit({
                            "type": "comment",
                            "text": prompt,
                            "depth": depth,
                            "visible": bool(visible),
                        })
                    child_depth = depth + 1
                elif isinstance(item, kconfiglib.Choice):
                    stats["choices"] += 1
                    if visible or include_hidden:
                        selection = item.selection
                        emit({
                            "type": "choice",
                            "name": item.name or "",
                            "prompt": prompt,
                            "depth": depth,
                            "visible": bool(visible),
                            "value": selection.name if selection is not None else "",
                            "optional": bool(item.is_optional),
                            "children": [sym.name for sym in item.syms],
                            "help": help_text,
                        }, extra_text=" ".join(sym.name for sym in item.syms))
                    child_depth = depth + 1

                else:  # Symbol
                    stats["symbols"] += 1
                    symbol = item
                    symbol_visible = bool(
                        visible and symbol.visibility != 0
                        and any(n.prompt for n in symbol.nodes)
                    )
                    if symbol_visible or include_hidden:
                        ranges = [
                            (low.str_value, high.str_value)
                            for low, high, _cond in symbol.ranges
                        ][:1]
                        emit({
                            "type": "symbol",
                            "name": symbol.name,
                            "prompt": prompt,
                            "depth": depth,
                            "sym_type": _TYPE_NAMES.get(symbol.orig_type, "unknown"),
                            "value": symbol.str_value,
                            "visible": symbol_visible,
                            "assignable": list(symbol.assignable)
                            if symbol.orig_type in (kconfiglib.BOOL, kconfiglib.TRISTATE)
                            else [],
                            "help": help_text,
                            "depends_on": ""
                            if node.dep is self.kconf.y else _expr_text(node.dep),
                            "default": [
                                kconfiglib.expr_str(value)[:120]
                                for value, _cond in symbol.defaults[:3]
                            ],
                            "choice": symbol.choice.name
                            if getattr(symbol, "choice", None) and symbol.choice.name else "",
                            "range": ranges,
                        }, extra_text=symbol.name)
                    child_depth = depth + 1

                if node.list is not None:
                    walk(node.list, child_depth)
                node = node.next

        walk(self.kconf.top_node.list, 0)
        result = {
            "nodes": nodes,
            "stats": stats,
            "mode": "all" if include_hidden else "visible",
        }
        self._tree_cache[cache_key] = result
        return result


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

_ENGINES: Dict[str, tuple] = {}
_ENGINE_LOCK = threading.RLock()
_SIGNATURE_FILES = (
    "Config.in",
    "target/Config.in",
    "tmp/.config-package.in",
    "tmp/.config-target.in",
    "tmp/.config-feeds.in",
    ".config",
)


def _signature(tree: Path):
    parts = []
    for relative in _SIGNATURE_FILES:
        path = tree / relative
        try:
            stat = path.stat()
            parts.append((relative, stat.st_mtime_ns, stat.st_size))
        except OSError:
            parts.append((relative, None, None))
    return tuple(parts)


def get_engine(tree) -> KconfigEngine:
    """Return a cached KconfigEngine, reparsing when Kconfig inputs change."""
    tree = Path(tree).resolve()
    key = str(tree)
    with _ENGINE_LOCK:
        signature = _signature(tree)
        cached = _ENGINES.get(key)
        if cached and cached[0] == signature:
            return cached[1]
        engine = KconfigEngine(tree)
        _ENGINES[key] = (signature, engine)
        return engine


def clear_engine_cache():
    with _ENGINE_LOCK:
        _ENGINES.clear()


def refresh_cached_signature(tree):
    """Update the cache signature after this process wrote the .config itself."""
    tree = Path(tree).resolve()
    key = str(tree)
    with _ENGINE_LOCK:
        entry = _ENGINES.get(key)
        if entry:
            _ENGINES[key] = (_signature(tree), entry[1])

