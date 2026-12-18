# Troubleshooting

Always check `Vodka\mods\HairStudioAddon\HairStudioAddon.log` first (it is recreated on each install; delete it before a test run to keep it short).

| Symptom | Check |
|---|---|
| **No NPC tab** | Log should contain `Validated NPC Hairstyles: Jason(mr1)=… Lucia(fr1)=…` and `NPC Tab ATTACHED`. If you see `SKIP hook … prologue mismatch`, your game build is not 1.0.2.1 — the plugin refuses to patch unknown code. |
| **Installer can't find the game** | Run `Install.cmd "D:\path\to\Vodka"`, or copy `HairStudioAddon.asi` next to `ViceHook.dll` by hand. |
| **"could not write to the mods folder"** | Close GTA VI (the `.asi` is locked while the game runs). |
| **Crash on startup / opening the barbershop** | Send `crashes.log` (Vodka data folder) + `HairStudioAddon.log`. Try removing other `.asi` mods that touch the barbershop/shop UI. |
| **A haircut is missing from the NPC list** | The plugin only lists styles that exist in your build (some names in `docs/NPC_HAIRSTYLES.md` are filtered out at startup — the log prints how many). |
| **Custom DAZ hair not shown** | All 4 LOD `.strands` files must exist; see [CUSTOM_DAZ_HAIR.md](CUSTOM_DAZ_HAIR.md). Log line `Staged …: p0=… (OK/MISSING)` tells you what it found. |
| **Want it gone** | `Uninstall.cmd`, or delete `HairStudioAddon.asi`. The plugin never edits save files, but it is safest to switch back to a stock haircut in a Barbershop before removing it. |

