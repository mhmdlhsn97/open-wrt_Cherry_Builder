"""Kconfig/Config.in parser for OpenWrt build configuration.

Parses Kconfig files (used by OpenWrt's make menuconfig) into a symbol tree
with dependencies, defaults, selects, and help text. Provides functions to
evaluate symbol visibility and serialize/deserialize .config files.
"""

import os
import re
from pathlib import Path


class KconfigSymbol:
    """Represents a Kconfig symbol (config option)."""

    def __init__(self, name, sym_type="bool", prompt="", help_text="",
                 depends_on="", default=None, select=None):
        self.name = name
        self.type = sym_type  # bool, def_bool, int, string, hex, choice, menu, comment
        self.prompt = prompt
        self.help_text = help_text or ""
        self.depends_on = depends_on or ""
        self.default = default if default is not None else []
        self.select = select if select is not None else []
        self.visible = True
        self.value = None  # resolved value (y/n/m/string/int)
        self.user_value = None  # value explicitly set by user

    def to_dict(self):
        return {
            "name": self.name,
            "type": self.type,
            "prompt": self.prompt,
            "help": self.help_text,
            "depends_on": self.depends_on,
            "default": self.default,
            "select": self.select,
            "visible": self.visible,
            "value": self.value,
        }


class KconfigMenu:
    """Represents a Kconfig menu block."""

    def __init__(self, name, depends_on=""):
        self.name = name
        self.depends_on = depends_on or ""
        self.children = []  # list of KconfigSymbol, KconfigMenu, KconfigComment, KconfigChoice
        self.visible = True

    def to_dict(self):
        return {
            "type": "menu",
            "name": self.name,
            "depends_on": self.depends_on,
            "visible": self.visible,
            "children": [c.to_dict() if hasattr(c, 'to_dict') else c for c in self.children],
        }


class KconfigComment:
    """Represents a Kconfig comment."""

    def __init__(self, text, depends_on=""):
        self.text = text
        self.depends_on = depends_on or ""
        self.visible = True

    def to_dict(self):
        return {
            "type": "comment",
            "text": self.text,
            "depends_on": self.depends_on,
            "visible": self.visible,
        }


class KconfigChoice:
    """Represents a Kconfig choice block."""

    def __init__(self, name, depends_on=""):
        self.name = name
        self.depends_on = depends_on or ""
        self.children = []  # list of KconfigSymbol
        self.visible = True

    def to_dict(self):
        return {
            "type": "choice",
            "name": self.name,
            "depends_on": self.depends_on,
            "visible": self.visible,
            "children": [c.to_dict() if hasattr(c, 'to_dict') else c for c in self.children],
        }


class KconfigParser:
    """Parses Kconfig/Config.in files into a tree of symbols, menus, comments, and choices."""

    def __init__(self, root_dir):
        self.root_dir = Path(root_dir)
        self.symbols = {}  # name -> KconfigSymbol
        self.tree = []  # top-level nodes
        self._source_stack = set()  # track included files to avoid cycles
        self._config_values = {}  # name -> value from .config

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def parse(self, entry_file="Config.in"):
        """Parse a Kconfig entry file and return the top-level tree."""
        entry_path = self.root_dir / entry_file
        if not entry_path.exists():
            # Try Kconfig
            entry_path = self.root_dir / "Kconfig"
        if not entry_path.exists():
            return []
        self._source_stack.clear()
        self.tree = []
        self._parse_file(entry_path, self.tree)
        self.resolve()
        return self.tree

    def resolve(self):
        """Evaluate visibility and resolve symbol values from the loaded .config.

        Call after parsing (and after ``load_config`` if a .config is present) so
        that ``symbol.value`` and ``symbol.visible`` reflect the real state.
        """
        self._compute_visibility()
        return self.tree

    def parse_openwrt(self, target=None):
        """Parse the OpenWrt Kconfig tree for a source directory.

        Parses target/Config.in, target-specific image Config.in files, and all
        package/feeds Config.in files, mirroring what OpenWrt's menuconfig sees.
        Returns the flattened list of visible nodes.
        """
        self._source_stack.clear()
        self.tree = []

        target_config = self.root_dir / "target" / "Config.in"
        if target_config.exists():
            self._parse_file(str(target_config), self.tree)

        if target:
            target_dir = self.root_dir / "target" / "linux" / target
            if target_dir.exists():
                target_config_in = target_dir / "Config.in"
                if target_config_in.exists():
                    self._parse_file(str(target_config_in), self.tree)
                image_dir = target_dir / "image"
                if image_dir.exists():
                    for config_in in sorted(image_dir.glob("Config.in")):
                        self._parse_file(str(config_in), self.tree)

        for pkg_root_name in ("package", "feeds"):
            pkg_root = self.root_dir / pkg_root_name
            if not pkg_root.exists():
                continue
            for config_in in sorted(pkg_root.rglob("Config.in")):
                self._parse_file(str(config_in), self.tree)

        self.resolve()
        return self.flatten(self.tree)

    def load_config(self, config_path):
        """Load values from a .config file into self._config_values."""
        self._config_values = {}
        path = Path(config_path)
        if not path.exists():
            return
        for line in path.read_text(errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = re.match(r'^CONFIG_([A-Za-z0-9_]+)=(.*)$', line)
            if m:
                name = m.group(1)
                val = m.group(2)
                # Strip surrounding quotes
                if val.startswith('"') and val.endswith('"'):
                    val = val[1:-1]
                self._config_values[name] = val

    def save_config(self, config_path, user_selections):
        """Write a .config file from user selections and resolved symbol values."""
        path = Path(config_path)
        lines = []
        for sym in sorted(self.symbols.values(), key=lambda s: s.name):
            val = user_selections.get(sym.name, sym.value)
            if val is None:
                continue
            if sym.type in ("bool", "def_bool"):
                if val in ("y", "Y", "true", "1", True):
                    lines.append(f"CONFIG_{sym.name}=y")
                elif val in ("m", "M"):
                    lines.append(f"CONFIG_{sym.name}=m")
                else:
                    lines.append(f"# CONFIG_{sym.name} is not set")
            elif sym.type in ("int", "hex", "string"):
                lines.append(f"CONFIG_{sym.name}={val}")
        path.write_text("\n".join(lines) + "\n")

    def get_symbol(self, name):
        return self.symbols.get(name)

    # ------------------------------------------------------------------
    # Internal parsing
    # ------------------------------------------------------------------
    def _parse_file(self, file_path, container):
        """Parse a single Kconfig file and append nodes to container."""
        if isinstance(file_path, str):
            file_path = Path(file_path)
        real = file_path.resolve()
        if real in self._source_stack:
            return  # avoid include cycles
        self._source_stack.add(real)

        try:
            text = file_path.read_text(errors="replace")
        except Exception:
            self._source_stack.discard(real)
            return

        lines = text.splitlines()
        i = 0
        while i < len(lines):
            line = lines[i].rstrip()
            stripped = line.strip()

            if not stripped or stripped.startswith("#"):
                i += 1
                continue

            # source directive
            m = re.match(r'^source\s+"([^"]+)"', stripped)
            if m:
                inc = m.group(1)
                inc_path = self.root_dir / inc
                if not inc_path.exists():
                    # Try relative to the including file's directory
                    inc_path = file_path.parent / inc
                if inc_path.exists():
                    self._parse_file(inc_path, container)
                i += 1
                continue

            # comment
            m = re.match(r'^comment\s+"([^"]*)"', stripped)
            if m:
                comment = KconfigComment(m.group(1))
                container.append(comment)
                i += 1
                # collect depends_on if on next line
                i = self._collect_trailing(lines, i, comment)
                continue

            # menu
            m = re.match(r'^menu\s+"([^"]*)"', stripped)
            if m:
                menu = KconfigMenu(m.group(1))
                container.append(menu)
                i += 1
                i = self._collect_trailing(lines, i, menu)
                i = self._parse_block(lines, i, menu.children, file_path)
                # expect endmenu
                while i < len(lines) and lines[i].strip() not in ("endmenu", ""):
                    i += 1
                if i < len(lines):
                    i += 1  # consume endmenu
                continue

            # choice
            if stripped == "choice":
                choice = KconfigChoice("")
                container.append(choice)
                i += 1
                i = self._collect_trailing(lines, i, choice)
                i = self._parse_block(lines, i, choice.children, file_path)
                while i < len(lines) and lines[i].strip() not in ("endchoice", ""):
                    i += 1
                if i < len(lines):
                    i += 1  # consume endchoice
                continue

            # config symbol
            m = re.match(r'^config\s+([A-Za-z0-9_\-]+)', stripped)
            if m:
                name = m.group(1)
                rest = stripped[m.end():].strip()
                sym = KconfigSymbol(name)
                # prompt can be on config line: config FOO bool "prompt"
                # or config FOO def_bool <expr>
                type_m = re.match(r'^(bool|def_bool|int|string|hex|tristate)\s+(.*)$', rest, re.I)
                if type_m:
                    kw = type_m.group(1).lower()
                    after_type = type_m.group(2).strip()
                    if kw == "def_bool":
                        sym.type = "bool"
                        p_m = re.match(r'^"([^"]*)"(.*)$', after_type)
                        if p_m:
                            sym.prompt = p_m.group(1)
                            after_type = p_m.group(2).strip()
                        if after_type:
                            sym.default.append(after_type)
                    else:
                        sym.type = kw
                        p_m = re.match(r'^"([^"]*)"(.*)$', after_type)
                        if p_m:
                            sym.prompt = p_m.group(1)
                container.append(sym)
                self.symbols[name] = sym
                i += 1
                i = self._collect_config_options(lines, i, sym, file_path)
                continue

            i += 1

        self._source_stack.discard(real)

    def _parse_block(self, lines, i, container, file_path):
        """Parse a block of lines (inside menu/choice) until the block ends."""
        while i < len(lines):
            stripped = lines[i].strip()
            if not stripped or stripped.startswith("#"):
                i += 1
                continue

            # source
            m = re.match(r'^source\s+"([^"]+)"', stripped)
            if m:
                inc = m.group(1)
                inc_path = self.root_dir / inc
                if not inc_path.exists():
                    inc_path = file_path.parent / inc
                if inc_path.exists():
                    self._parse_file(inc_path, container)
                i += 1
                continue

            # comment
            m = re.match(r'^comment\s+"([^"]*)"', stripped)
            if m:
                comment = KconfigComment(m.group(1))
                container.append(comment)
                i += 1
                i = self._collect_trailing(lines, i, comment)
                continue

            # menu
            m = re.match(r'^menu\s+"([^"]*)"', stripped)
            if m:
                menu = KconfigMenu(m.group(1))
                container.append(menu)
                i += 1
                i = self._collect_trailing(lines, i, menu)
                i = self._parse_block(lines, i, menu.children, file_path)
                while i < len(lines) and lines[i].strip() not in ("endmenu", ""):
                    i += 1
                if i < len(lines):
                    i += 1
                continue

            # choice
            if stripped == "choice":
                choice = KconfigChoice("")
                container.append(choice)
                i += 1
                i = self._collect_trailing(lines, i, choice)
                i = self._parse_block(lines, i, choice.children, file_path)
                while i < len(lines) and lines[i].strip() not in ("endchoice", ""):
                    i += 1
                if i < len(lines):
                    i += 1
                continue

            # config symbol
            m = re.match(r'^config\s+([A-Za-z0-9_\-]+)', stripped)
            if m:
                name = m.group(1)
                rest = stripped[m.end():].strip()
                sym = KconfigSymbol(name)
                type_m = re.match(r'^(bool|def_bool|int|string|hex|tristate)\s+(.*)$', rest, re.I)
                if type_m:
                    kw = type_m.group(1).lower()
                    after_type = type_m.group(2).strip()
                    if kw == "def_bool":
                        sym.type = "bool"
                        p_m = re.match(r'^"([^"]*)"(.*)$', after_type)
                        if p_m:
                            sym.prompt = p_m.group(1)
                            after_type = p_m.group(2).strip()
                        if after_type:
                            sym.default.append(after_type)
                    else:
                        sym.type = kw
                        p_m = re.match(r'^"([^"]*)"(.*)$', after_type)
                        if p_m:
                            sym.prompt = p_m.group(1)
                container.append(sym)
                self.symbols[name] = sym
                i += 1
                i = self._collect_config_options(lines, i, sym, file_path)
                continue

            # end of block
            if stripped in ("endmenu", "endchoice"):
                break

            i += 1
        return i

    def _collect_trailing(self, lines, i, node):
        """Collect depends_on and other directives that appear after a node header."""
        while i < len(lines):
            stripped = lines[i].strip()
            if not stripped or stripped.startswith("#"):
                i += 1
                continue
            m = re.match(r'^depends\s+on\s+(.+)$', stripped, re.I)
            if m:
                node.depends_on = m.group(1).strip()
                i += 1
                continue
            break
        return i

    def _collect_config_options(self, lines, i, sym, file_path):
        """Collect config symbol options (type, prompt, default, depends, select, help)."""
        while i < len(lines):
            stripped = lines[i].strip()
            if not stripped or stripped.startswith("#"):
                i += 1
                continue

            # depends on
            m = re.match(r'^depends\s+on\s+(.+)$', stripped, re.I)
            if m:
                sym.depends_on = m.group(1).strip()
                i += 1
                continue

            # select
            m = re.match(r'^select\s+([A-Za-z0-9_\-]+)', stripped, re.I)
            if m:
                sym.select.append(m.group(1))
                i += 1
                continue

            # default
            m = re.match(r'^default\s+(.+)$', stripped, re.I)
            if m:
                val = m.group(1).strip()
                # Strip quotes
                if val.startswith('"') and val.endswith('"'):
                    val = val[1:-1]
                sym.default.append(val)
                i += 1
                continue

            # prompt
            m = re.match(r'^prompt\s+"([^"]*)"', stripped, re.I)
            if m:
                sym.prompt = m.group(1)
                i += 1
                continue

            # help
            if stripped == "help":
                i += 1
                help_lines = []
                while i < len(lines):
                    hl = lines[i]
                    if not hl.strip():
                        i += 1
                        continue
                    if hl.strip().startswith("#"):
                        i += 1
                        continue
                    # Stop at next Kconfig directive
                    if re.match(r'^(config|menu|comment|choice|endmenu|endchoice|endconfig|source|depends|select|default|prompt|bool|def_bool|int|string|hex|tristate|range)', hl.strip(), re.I):
                        break
                    help_lines.append(hl.rstrip())
                    i += 1
                sym.help_text = "\n".join(help_lines).strip()
                continue

            # type re-declaration (bool, def_bool, int, etc.)
            m = re.match(r'^(bool|def_bool|int|string|hex|tristate)\b', stripped, re.I)
            if m:
                kw = m.group(1).lower()
                rest = stripped[m.end():].strip()
                if kw == "def_bool":
                    # def_bool <expr> means type=bool with default expression
                    sym.type = "bool"
                    if rest:
                        p_m = re.match(r'^"([^"]*)"(.*)$', rest)
                        if p_m:
                            sym.prompt = p_m.group(1)
                            rest = p_m.group(2).strip()
                        if rest:
                            sym.default.append(rest)
                else:
                    sym.type = kw
                    p_m = re.match(r'^"([^"]*)"(.*)$', rest)
                    if p_m:
                        sym.prompt = p_m.group(1)
                i += 1
                continue

            # end of symbol block (next directive at same indent or dedent)
            if re.match(r'^(config|menu|comment|choice|endmenu|endchoice)', stripped, re.I):
                break

            i += 1
        return i

    # ------------------------------------------------------------------
    # Visibility / dependency evaluation
    # ------------------------------------------------------------------
    def _compute_visibility(self):
        """Apply configured values, then evaluate depends_on expressions."""
        # Values must be resolved before evaluating dependencies, otherwise a
        # symbol that depends on a value from .config would always be hidden.
        for sym in self.symbols.values():
            if sym.user_value is not None:
                sym.value = sym.user_value
            elif sym.name in self._config_values:
                sym.value = self._config_values[sym.name]
            elif sym.default:
                sym.value = sym.default[0]

        changed = True
        while changed:
            changed = self._eval_visibility(self.tree, False)

    def _eval_visibility(self, nodes, changed):
        for node in nodes:
            if isinstance(node, KconfigMenu):
                old = node.visible
                node.visible = self._eval_expr(node.depends_on)
                if node.visible != old:
                    changed = True
                changed = self._eval_visibility(node.children, changed)
            elif isinstance(node, KconfigComment):
                old = node.visible
                node.visible = self._eval_expr(node.depends_on)
                if node.visible != old:
                    changed = True
            elif isinstance(node, KconfigChoice):
                old = node.visible
                node.visible = self._eval_expr(node.depends_on)
                if node.visible != old:
                    changed = True
                changed = self._eval_visibility(node.children, changed)
            elif isinstance(node, KconfigSymbol):
                old = node.visible
                node.visible = self._eval_expr(node.depends_on)
                if node.visible != old:
                    changed = True
        return changed

    def _eval_expr(self, expr):
        """Evaluate a Kconfig dependency expression against current symbol values."""
        if not expr or not expr.strip():
            return True
        expr = expr.strip()
        # Simple symbol reference
        if re.match(r'^[A-Za-z0-9_]+$', expr):
            return self._symbol_is_y(expr)
        # Comparison: SYMBOL = value
        m = re.match(r'^([A-Za-z0-9_]+)\s*=\s*(.+)$', expr)
        if m:
            name = m.group(1)
            val = m.group(2).strip().strip('"')
            sym = self.symbols.get(name)
            if sym is None:
                return False
            return str(sym.value or sym.default[0] if sym.default else "") == val
        # NOT
        m = re.match(r'^!\s*(.+)$', expr)
        if m:
            return not self._eval_expr(m.group(1).strip())
        # Parenthesized
        m = re.match(r'^\((.+)\)$', expr)
        if m:
            return self._eval_expr(m.group(1).strip())
        # AND
        if " && " in expr:
            parts = [p.strip() for p in expr.split("&&")]
            return all(self._eval_expr(p) for p in parts)
        # OR
        if " || " in expr:
            parts = [p.strip() for p in expr.split("||")]
            return any(self._eval_expr(p) for p in parts)
        return True

    def _symbol_is_y(self, name):
        """Check if a symbol is set to y."""
        sym = self.symbols.get(name)
        if sym is None:
            return False
        val = sym.value
        if val is None and sym.default:
            val = sym.default[0]
        return str(val) in ("y", "Y", "true", "1", True)

    # ------------------------------------------------------------------
    # Flatten for UI
    # ------------------------------------------------------------------
    def flatten(self, nodes=None, result=None, depth=0):
        """Flatten the tree into a list of nodes with depth info for rendering."""
        if nodes is None:
            nodes = self.tree
        if result is None:
            result = []
        for node in nodes:
            if not node.visible:
                continue
            entry = {"node": node, "depth": depth}
            result.append(entry)
            if isinstance(node, (KconfigMenu, KconfigChoice)):
                self.flatten(node.children, result, depth + 1)
        return result
