# Custom DAZ hair (optional)

The plugin has one optional **custom hair slot** per character (Jason + Lucia). If compiled `.strands` files are present for a slot, that haircut shows up in **Barbershop → Hairstyles → Standard** (priced/unlocked like the others). If the files are absent, the slot is simply not registered — the NPC tab works the same either way.

> No DAZ asset is shipped with this mod. DAZ hair is a licensed product: convert only hair you own, and **do not redistribute the converted `.strands` files** (they are derived from the paid asset).

## Files the plugin looks for

Inside `Vodka\mods\HairStudioAddon\`:

```
ak_sharp_jason\ak_sharp_jason.strands          (LOD0, required)
ak_sharp_jason\ak_sharp_jason_lod1.strands     (LOD1..LOD3, required)
ak_sharp_jason\ak_sharp_jason_lod2.strands
ak_sharp_jason\ak_sharp_jason_lod3.strands
ak_sharp_jason\ak_sharp_jason_spikes*.strands  (optional 2nd piece, same 4 LODs)

ak_sharp_lucia\ak_sharp_lucia*.strands         (same layout for Lucia)

daz_hair_name.txt                              (optional: name shown in the shop, <= 40 chars)
```

(The `ak_sharp_` prefix is only the internal slot name — the first hair this was built for. The label you see in the shop comes from `daz_hair_name.txt`, default `Custom DAZ Hair`.)

A slot is registered only when **all 4 LOD files** of its main piece exist. `.strands` are copied to `.zsm` automatically on first launch. Restart the game after changing files (Store 88 keeps loaded resources in memory).

## Making the files

The converter lives in [`tools/daz_converter/`](../tools/daz_converter) and is documented in [DAZ_HAIR_PIPELINE.md](DAZ_HAIR_PIPELINE.md); [GTA_VI_STOCK_HAIR_INTERPRETATION_TABLE.md](GTA_VI_STOCK_HAIR_INTERPRETATION_TABLE.md) explains how stock hair parameters are interpreted.

**Status: developer preview, not one-click.** It reads DAZ `.dsf/.duf` (or `.obj` curves), bins them to the GTA scalp, picks guides, and writes RSC8 `.strands`. Two things keep it from being turnkey:

- It needs **scalp/head meshes extracted from your own game archives** (`daz_hair.load_gta_scalp`). That extraction step is part of the author's private research tree and is not included here.
- The Hair Studio GUI (`hair_studio.py`) is built around a specific pre-extracted DAZ dataset and is a work in progress.

If you are comfortable with Python, `hair_strands.py` (RSC8 writer/validator) and `daz_hair.py` (loaders, guide selection, auto-profile) are usable on their own. Requires `numpy scipy pillow`.
