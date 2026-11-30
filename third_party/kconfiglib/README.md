# Kconfiglib compatibility patches for OpenWrt

`kconfiglib.py` is vendored verbatim from **Kconfiglib 14.1.0**
(https://github.com/ulfalizer/Kconfiglib), released under the ISC license
(see `LICENSE.txt`).

- SHA-256: `d81c16ca77a451e52e93c99d39ad9451d645506450766c9a6b7193d55c439103`
- Upstream wheel: `kconfiglib-14.1.0-py2.py3-none-any.whl`

It is vendored (instead of installed with pip) so the app keeps working on
machines without internet access and so the exact behaviour is reproducible.

`kconfig_engine.py` adapts it to OpenWrt's Kconfig dialect without modifying
this file:

| OpenWrt construct | Why Kconfiglib needs help |
|---|---|
| bare `modules` type keyword | Kconfiglib only knows `option modules`; the wrapper rewrites `modules` to `option modules` while reading files |
| `reset if <expr>` (OpenWrt patch) | unknown keyword; the wrapper comments it out and counts it |
| `source "glob/*.in"` that matches nothing | Kconfiglib treats `source` as mandatory; the wrapper turns glob sources into optional `osource` |
| `source "Config-defaults.in"` relative to the including file | Kconfiglib resolves plain `source` against the tree root; the wrapper rewrites it to `rsource` when the file only exists next to the including file |
| `select` dependency cycles (e.g. `PACKAGE_libcurl` ↔ `LIBCURL_LDAP`) | the C kconfig tolerates them; the wrapper records them and breaks recursive evaluation like the C tool's "calculating" guard |

Notes:

- OpenWrt's Kconfig files use `$(shell, ...)`; parsing therefore runs the
  commands referenced by the Kconfig files, exactly like `make menuconfig`.
- Loading the full tree needs a deep Python stack (dependency expressions are
  very large), so the engine parses in a thread with a 64 MB stack and a
  raised recursion limit.
- Round-trip check against a real `openwrt-25.12` tree: 3057 `.config`
  symbols in → 3057 out, 0 missing, 0 added, 1 invisible busybox value
  differs (`BUSYBOX_CONFIG_PIDOF`, only relevant when `BUSYBOX_CUSTOM=y`).
