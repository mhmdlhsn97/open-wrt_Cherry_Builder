"""CLI-level Kconfig menuconfig (terminal UI) for OpenWrt build configuration.

A curses-based text interface that mirrors OpenWrt's ``make menuconfig``:
browse the parsed Kconfig symbol tree, expand/collapse menus, toggle bool
symbols, choose within choices, and save a ``.config`` file for a prepared
repos_final source tree.

Standalone usage::

    python cli_menuconfig.py /path/to/repos_final [--target <target>] \
        [--config /path/to/.config]

Integrated via the app::

    python app.py menuconfig /path/to/repos_final
"""

from __future__ import annotations

import argparse
import curses
import sys
from pathlib import Path
from typing import Dict, Optional

from kconfig import (
    KconfigParser,
    KconfigSymbol,
    KconfigMenu,
    KconfigComment,
    KconfigChoice,
)


class CursesMenuconfig:
    """Terminal UI for navigating and editing a Kconfig symbol tree."""

    def __init__(self, parser: KconfigParser, target: Optional[str] = None,
                 config_path: Optional[Path] = None):
        self.parser = parser
        self.target = target or ""
        self.config_path = config_path

        # Flat tree of all visible nodes (depth-first, menus expanded).
        self.flat = parser.parse_openwrt(target)

        # Map node id -> depth for indentation.
        self._depth: Dict[int, int] = {}
        for entry in self.flat:
            self._depth[id(entry["node"])] = entry["depth"]

        # Map symbol name -> choice node it belongs to (for mutual exclusion).
        self._symbol_choice: Dict[str, KconfigChoice] = {}
        self._build_choice_map(parser.tree)

        # Expanded state: set of menu/choice node ids that are expanded.
        self.expanded = set()

        # Cursor / scroll over the visible (rendered) list.
        self.cursor = 0
        self.scroll = 0

        # Status message shown temporarily.
        self.status_msg = ""
        self.status_msg_until = 0

        # Load existing .config values so defaults/resolved values show.
        if self.config_path and self.config_path.exists():
            parser.load_config(str(self.config_path))

    # ------------------------------------------------------------------
    # Tree helpers
    # ------------------------------------------------------------------
    def _build_choice_map(self, nodes) -> None:
        for node in nodes:
            if isinstance(node, KconfigChoice):
                for child in node.children:
                    if isinstance(child, KconfigSymbol):
                        self._symbol_choice[child.name] = node
            elif isinstance(node, KconfigMenu):
                self._build_choice_map(node.children)

    def _visible_entries(self):
        """Depth-first list of nodes to render, honoring expanded menus."""
        result = []

        def walk(nodes, depth):
            for node in nodes:
                if not node.visible:
                    continue
                result.append((node, depth))
                if isinstance(node, (KconfigMenu, KconfigChoice)) and id(node) in self.expanded:
                    walk(node.children, depth + 1)

        walk(self.parser.tree, 0)
        return result

    def _node(self):
        """Node at the current cursor position, or None."""
        visible = self._visible_entries()
        if not visible or self.cursor >= len(visible):
            return None
        return visible[self.cursor][0]

    def _sym_value(self, sym: KconfigSymbol):
        """Resolved value for a symbol: user value > config value > default."""
        if sym.user_value is not None:
            return sym.user_value
        if sym.value is not None:
            return sym.value
        if sym.default:
            return sym.default[0]
        return None

    def _is_y(self, val) -> bool:
        return str(val).strip().lower() in ("y", "yes", "true", "1")

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _toggle_expand(self, node) -> bool:
        if isinstance(node, (KconfigMenu, KconfigChoice)):
            nid = id(node)
            if nid in self.expanded:
                self.expanded.discard(nid)
            else:
                self.expanded.add(nid)
            return True
        return False

    def _toggle_symbol(self, sym: KconfigSymbol) -> bool:
        """Toggle a bool symbol, or select within a choice (mutual exclusion)."""
        choice = self._symbol_choice.get(sym.name)
        if choice is not None:
            # Choice: pick this symbol, deselect its siblings.
            for child in choice.children:
                if isinstance(child, KconfigSymbol):
                    child.user_value = "y" if child is sym else "n"
            return True

        if sym.type in ("bool", "def_bool"):
            cur = self._sym_value(sym)
            sym.user_value = "n" if self._is_y(cur) else "y"
            return True

        return False

    def _save(self) -> str:
        selections = {}
        for sym in self.parser.symbols.values():
            uv = sym.user_value
            if uv is not None:
                selections[sym.name] = uv
        save_path = self.config_path or (self.parser.root_dir / ".config")
        save_path.parent.mkdir(parents=True, exist_ok=True)
        self.parser.save_config(str(save_path), selections)
        return str(save_path)

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------
    def _format_node(self, node, depth, width) -> str:
        indent = "  " * depth
        if isinstance(node, KconfigSymbol):
            val = self._sym_value(node)
            if self._is_y(val):
                marker = "[y]"
            elif val is not None and str(val).strip() not in ("", "n", "N", "false", "0"):
                marker = "[?]"
            else:
                marker = "[n]" if val is not None else "[ ]"
            prompt = f' "{node.prompt}"' if node.prompt else ""
            dep = f"  (depends: {node.depends_on})" if node.depends_on else ""
            return f"{indent}{marker} {node.name}{prompt}{dep}"[: width - 1]
        if isinstance(node, KconfigChoice):
            exp = "v " if id(node) in self.expanded else "> "
            return f"{indent}{exp}[choice] {node.name or 'Target'}"[: width - 1]
        if isinstance(node, KconfigMenu):
            exp = "v " if id(node) in self.expanded else "> "
            dep = f"  (depends: {node.depends_on})" if node.depends_on else ""
            return f"{indent}{exp}{node.name}{dep}"[: width - 1]
        if isinstance(node, KconfigComment):
            return f"{indent}# {node.text}"[: width - 1]
        return f"{indent}{node}"[: width - 1]

    def _status_line(self, width, node) -> str:
        parts = []
        if isinstance(node, KconfigSymbol):
            parts.append(f"{node.name} ({node.type})")
            if node.prompt:
                parts.append(f'prompt="{node.prompt}"')
            if node.depends_on:
                parts.append(f"depends={node.depends_on}")
            val = self._sym_value(node)
            parts.append(f"value={val}")
            if node.help_text:
                parts.append(f"help={node.help_text.strip().splitlines()[0] if node.help_text else ''}")
        elif isinstance(node, (KconfigMenu, KconfigChoice)):
            parts.append(f"{node.name} (expandable)")
        elif isinstance(node, KconfigComment):
            parts.append(node.text)

        help_txt = (
            "UP/DOWN navigate  ENTER expand  SPACE toggle  "
            "S save  Q quit  H help"
        )
        left = " | ".join(parts)
        right = help_txt
        if len(left) + len(right) + 3 > width:
            left = left[: width - len(right) - 4] + "..."
        return f"{left}   {right}"[: width - 1]

    def _draw(self, stdscr) -> None:
        stdscr.erase()
        height, width = stdscr.getmaxyx()

        # Header.
        title = " OpenWrt Kconfig Menuconfig "
        try:
            stdscr.addnstr(0, 0, title[: width - 1], width - 1, curses.A_BOLD)
        except curses.error:
            pass
        sub = f"source={self.parser.root_dir.name}  target={self.target or '(any)'}  config={self.config_path.name if self.config_path else '(default .config)'}"
        try:
            stdscr.addnstr(1, 0, sub[: width - 1], width - 1)
        except curses.error:
            pass
        try:
            stdscr.hline(2, 0, "-", min(width - 1, 60))
        except curses.error:
            pass

        # List area.
        list_top = 3
        list_height = max(1, height - list_top - 2)
        visible = self._visible_entries()
        total = len(visible)

        if total == 0:
            self.cursor = 0
            self.scroll = 0
        else:
            self.cursor = max(0, min(self.cursor, total - 1))
            if self.cursor < self.scroll:
                self.scroll = self.cursor
            elif self.cursor >= self.scroll + list_height:
                self.scroll = self.cursor - list_height + 1
            self.scroll = max(0, min(self.scroll, max(0, total - list_height)))

        for i in range(list_height):
            idx = self.scroll + i
            if idx >= total:
                break
            node, depth = visible[idx]
            y = list_top + i
            attr = curses.A_REVERSE if idx == self.cursor else curses.A_NORMAL
            try:
                stdscr.addnstr(y, 0, self._format_node(node, depth, width), width - 1, attr)
            except curses.error:
                pass

        # Status bar.
        node = self._node()
        status = self._status_line(width, node)
        if self.status_msg:
            status = self.status_msg
        try:
            stdscr.addnstr(height - 1, 0, status[: width - 1], width - 1, curses.A_BOLD)
        except curses.error:
            pass
        stdscr.refresh()

    def _show_help(self, stdscr) -> None:
        height, width = stdscr.getmaxyx()
        lines = [
            "OpenWrt Kconfig Menuconfig - Help",
            "",
            "UP / DOWN     Move selection up / down",
            "ENTER / RIGHT Expand a menu or choice block",
            "LEFT          Collapse the current menu or choice block",
            "SPACE         Toggle a bool symbol (y <-> n) / select a choice option",
            "S             Save .config to disk",
            "Q             Quit (unsaved changes are lost)",
            "H             Show this help",
            "",
            "Press any key to return",
        ]
        stdscr.erase()
        for i, line in enumerate(lines):
            if i >= height - 1:
                break
            try:
                stdscr.addnstr(i, 0, line[: width - 1], width - 1,
                               curses.A_BOLD if i == 0 else curses.A_NORMAL)
            except curses.error:
                pass
        stdscr.refresh()
        stdscr.nodelay(False)
        stdscr.getch()

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------
    def run(self, stdscr) -> int:
        curses.curs_set(0)
        stdscr.nodelay(False)
        stdscr.keypad(True)

        while True:
            self._draw(stdscr)
            try:
                key = stdscr.getch()
            except curses.error:
                continue

            if key == curses.KEY_RESIZE:
                continue

            if key in (ord("q"), ord("Q")):
                return 0

            if key in (ord("h"), ord("H")):
                self._show_help(stdscr)
                continue

            if key in (ord("s"), ord("S")):
                try:
                    path = self._save()
                    self.status_msg = f"Saved config to {path}"
                except Exception as exc:  # noqa: BLE001
                    self.status_msg = f"Save failed: {exc}"
                continue

            node = self._node()
            if node is None:
                continue

            if key in (curses.KEY_UP, ord("k"), ord("K")):
                self.cursor -= 1
            elif key in (curses.KEY_DOWN, ord("j"), ord("J")):
                self.cursor += 1
            elif key in (curses.KEY_RIGHT, curses.KEY_ENTER, 10, 13):
                if not self._toggle_expand(node):
                    self.status_msg = "Not expandable"
            elif key in (curses.KEY_LEFT, ord("h"), ord("H")):
                # 'h' is help only when not collapsing; use left-arrow to collapse.
                if key == curses.KEY_LEFT:
                    if not self._toggle_expand(node):
                        self.status_msg = "Not collapsible"
            elif key == ord(" "):
                if isinstance(node, KconfigSymbol):
                    if not self._toggle_symbol(node):
                        self.status_msg = f"{node.type} symbols are read-only here"
                else:
                    self.status_msg = "Select a symbol to toggle"

        return 0


def run_menuconfig(repos_final_path: str, target: Optional[str] = None,
                   config_path: Optional[str] = None) -> int:
    """Run the curses menuconfig against a repos_final source tree."""
    root = Path(repos_final_path)
    if not root.is_dir():
        print(f"error: repos_final path not found: {root}", file=sys.stderr)
        return 2

    cfg: Optional[Path] = None
    if config_path:
        cfg = Path(config_path)
    else:
        default_cfg = root / ".config"
        if default_cfg.exists():
            cfg = default_cfg

    parser = KconfigParser(str(root))
    ui = CursesMenuconfig(parser, target=target, config_path=cfg)
    try:
        return curses.wrapper(ui.run)
    except KeyboardInterrupt:
        return 1


def main(argv=None) -> int:
    arg_parser = argparse.ArgumentParser(
        description="CLI-level Kconfig menuconfig for OpenWrt build configuration.",
    )
    arg_parser.add_argument("repos_final", help="Path to prepared repos_final source tree")
    arg_parser.add_argument("--target", default="", help="Optional OpenWrt target filter")
    arg_parser.add_argument(
        "--config", default="", help="Path to .config file (default: <repos_final>/.config)",
    )
    args = arg_parser.parse_args(argv)

    return run_menuconfig(
        args.repos_final,
        target=args.target or None,
        config_path=args.config or None,
    )


if __name__ == "__main__":
    sys.exit(main())
