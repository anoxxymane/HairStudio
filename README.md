# Hair Studio for GTA VI

Adds a new **NPC** tab to the Barbershop (Hairstyles) with **every NPC haircut that exists in the game** — 500+ styles for both **Jason** and **Lucia** (story-NPC cuts like *Cal - Mullet*, *Boobie Ike - Fingerwave*, *Drequan - Cornrows*, *Dwnply - Dreadlocks*, plus all the ambient ones). They are unlocked in the shop and use the game's own hair (native strands, physics, LODs, materials), and nothing in your game files is modified.

- No `packs.rpf` / `data.rpf` / `.exe` edits — one `.asi` plugin, remove it and the game is back to stock.
- Optional: load your **own DAZ dForce hair** into a Barbershop slot (see [Custom DAZ hair](docs/CUSTOM_DAZ_HAIR.md)). No DAZ asset is bundled.

> Screenshots: add yours to `docs/img/` and link them here before publishing.

## Requirements

- GTA VI PC with the **Vodka / ViceHook** mod loader (the folder that has `ViceHook.dll` + a `mods` folder).
- Game build **1.0.2.1**. The plugin checks the machine code at every hook point and *skips* anything that doesn't match, so a different build fails safe (no NPC tab) instead of crashing — see the log if the tab is missing.

## Install (1 minute)

1. Download **`HairStudio-vX.Y.Z.zip`** from [Releases](../../releases) and extract it anywhere.
2. Close the game, double-click **`Install.cmd`**.
   - It finds your Vodka folder automatically (or asks you to pick it once).
   - Prefer manual? Copy `HairStudioAddon.asi` into the folder that contains `ViceHook.dll` (`Vodka\mods`). Done.
3. Start GTA VI → **Barbershop → Hairstyles → NPC** tab (next to Signature / Standard / Magazine / Special).

Uninstall: run **`Uninstall.cmd`** (or just delete `HairStudioAddon.asi`).

## Troubleshooting

See [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md). The plugin writes `mods\HairStudioAddon\HairStudioAddon.log` — attach it when reporting an issue.

## What's in this repo

| Path | What |
|---|---|
| `src/` | Plugin source (`HairStudioAddon.cpp`, `npc_hairs_data.h`) |
| `scripts/build.cmd` | Builds `dist\HairStudioAddon.asi` (MSVC x64) |
| `scripts/make_release.ps1` | Builds the release zips + checksums |
| `installer/` | `Install.cmd`, `Install.ps1`, `Uninstall.cmd` |
| `docs/NPC_HAIRSTYLES.md` | Full list of included NPC haircuts |
| `docs/CUSTOM_DAZ_HAIR.md` | Using your own DAZ hair |
| `tools/daz_converter/` | **Developer preview** DAZ dForce → GTA VI `.strands` converter + Hair Studio GUI |

## Legal

Unofficial fan modification, not affiliated with or endorsed by Rockstar Games / Take-Two. The repo contains **no game assets and no DAZ3D assets**: NPC haircuts are referenced by the game's own asset names/hashes and loaded from *your* installed game. Use only with a legitimately owned copy. MIT licensed (see `LICENSE`).

