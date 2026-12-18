# Changelog

## 1.0.0
- New **NPC** Barbershop tab with all NPC hairstyles for Jason (`mr1`) and Lucia (`fr1`), unlocked. 511 validated on build 1.0.2.1 (605 candidates).
- One-click `Install.cmd` / `Uninstall.cmd`; no game files modified.
- Early bootstrap: hooks install at process start so equipped styles are present when a save loads.
- Optional custom DAZ hair slot (files you supply); configurable shop label via `daz_hair_name.txt`. When no DAZ files are installed the plugin runs in NPC-only mode and leaves stock hairstyles untouched.
- Fixed crash in text lookup hook (64-bit pointer argument).
- Developer preview of the DAZ dForce → `.strands` converter under `tools/daz_converter/`.

