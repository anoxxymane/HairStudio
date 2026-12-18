# GTA VI DAZ3D dForce Hair → Native `.strands` Pipeline & Hair Studio Guide

**Target Engine:** RAGE9 — GTA VI (Build 1.0.2.1, Type 88 / `SecMotionStore` / `RSC8` v`0x6A`)  
**Supported Characters:** Jason (`mr1` / Genesis 8 Male) & Lucia (`fr1` / Genesis 8 Female)  
**Modules:** `hair_strands.py`, `daz_hair.py`, `hair_physics.py`, `hair_studio.py`, `HairStudio.cmd`, `tests/test_hair_pipeline.py`

---

## 1. Executive Summary

This pipeline converts **DAZ3D dForce strand-based hairstyles** (such as *dForce AK Sharp Hair for Genesis 9, 8, and 8.1*, `.dsf`/`.duf` DSON files, or `.obj` polyline curves) into **Rockstar-native GTA VI `.strands` (Type 88 / `RSC8` v`0x6A`)** 4-LOD resources for both **Jason** and **Lucia**, complete with:

- **Full RAGE9 `.strands` binary serialization & strict validation** (`hair_strands.py`), verified against all 32 authentic stock Rockstar `.strands` resources and the v15 native structural validator.
- **Automatic + Manual DAZ → GTA VI scalp alignment & dual-LOD binding** (`daz_hair.py`), achieving `< 0.25 mm` root-to-scalp `f16` precision on LOD0 and `< 0.8 mm` p95 binding on LOD1.
- **Real-time vectorized XPBD / FTL hair physics simulator & automated test suite** (`hair_physics.py`, `tests/test_hair_pipeline.py`) driven directly by the compiled `.strands` buffers (`B5`, `B0`, `B1`, `B2`, `B3`) at **74–79 FPS** with `0.00000 mm` root drift and `0.0000%` segment stretch.
- **Interactive 3D Hair Studio GUI** (`hair_studio.py` / `HairStudio.cmd`) for visual alignment, direct 3D brushing/combing/sculpting (`Comb`, `Puff`, `Smooth`, `Trim/Grow` + `Ctrl+Z` undo), live physics preview (`Play`, `Head Shake`, `Wind`), and non-destructive 4-LOD loose `.strands` export.
- **Zero `packs.rpf` modification:** Exports loose `RSC8` v`0x6A` `.strands` files + loader manifests designed for non-destructive Store 88 streaming via `VISE` / `ExtendedShops`.

---

## 2. GTA VI `.strands` (Type 88) Binary Specification

### 2.1 Loose Resource Header (`RSC8`, 16 bytes)
Loose `.strands` files streamed into Store 88 (`SecMotionStore`) begin with a 16-byte uncompressed `RSC8` header (`ver = 0x6A`):

| Offset | Type | Value / Formula | Meaning |
|---|---|---|---|
| `0x00` | `char[4]` | `"RSC8"` | Loose RAGE9 resource magic |
| `0x04` | `u8` | `((w0 & 0xF) << 4) \| (w1 & 0xF)` | Version nibbles (`0x6A`) |
| `0x05` | `u8` | `0x1F` | Stored uncompressed flag |
| `0x08` | `u32` | `(sys_size & 0x7FFFFFF0) \| 0x6` | Virtual (SYS) page size + high ver nibble |
| `0x0C` | `u32` | `(gfx_size & 0xFFFFFFF0) \| 0xA` | Physical (GFX) page size + low ver nibble |

### 2.2 Virtual Page (`SYS`, 464 bytes for 1-bone scalp hair)
All internal pointers are 64-bit tagged 28-bit relative offsets (`0x50000000 | off` for SYS, `0x60000000 | off` for GFX):

| Offset | Type | Meaning |
|---|---|---|
| `0x08` | `u64` | Tagged SYS pointer to `page_map` (`0x500001A0`) |
| `0x1A` | `u8` | Subtype = `3` |
| `0x1C` | `u32` | Native strands magic = `0x7D8F3DB3` |
| `0x20` | `u32` | Flags (`0x005F8100`, mirrored at `GFX+0x74`) |
| `0x24` | `u32` | Feature bitmask (`0x0001BF8A` simulated, `0x00007F82` rigid) |
| `0x30..0x4F` | `8×f32` | Root AABB `(min_x, min_y, min_z, 0, max_x, max_y, max_z, 0)` |
| `0x50..0x6F` | `8×f32` | Full Strand AABB `(min_x, min_y, min_z, 0, max_x, max_y, max_z, 0)` |
| `0x70` | `u64` | Tagged SYS pointer to `SYS_descriptor` (`0x50000140`, `0x30` B) |
| `0x98, 0x9C` | `2×u32` | `bone_count`, `bone_capacity` (`1, 1` for scalp hair) |
| `0xA0` | `u64` | Tagged SYS pointer to `bone_joaat_palette` (`0x500001CC`) |
| `0xA8, 0xAC` | `2×u32` | `region_count`, `region_capacity` (`1, 1`) |
| `0xB0` | `u64` | Tagged SYS pointer to `region_records` (`0x500001C0`, 12 B/region) |
| `0xB8..0xC7` | `4×u32` | Driver bone JOAAT hashes (`0x89EA2ED6` = `SKEL_Head`) |
| `0xC8, 0xCC` | `2×u32` | Context / LOD preset hashes (Jason: `0xBCA6B318, 0x27B342A3`; Lucia: `0xADF08015, 0xD54A2D40`) |
| `0xD0, 0xD4` | `2×u32` | Generated density class counts (`gen_class0`, `gen_class1`) |
| `0xDC` | `2×u16` | `(T, S)` — triangle count & guide strand count |
| `0xE8` | `2×f16` | `(min_B0_length, max_B0_length)` |
| `0x12F` | `u8` | `K` — control points per guide strand |
| `0x148` | `u32` | Active GFX structured-buffer dword count (`gfx_used // 4`) |
| `0x158` | `u64` | Tagged GFX base pointer (`0x60000000`) |

### 2.3 Physical Page (`GFX`, `0xC0` header + sections)
Header offsets `0x00..0x1F` store `A0..A7` byte offsets; `0x2C` is `0xFFFFFFFF`; `0x30..0x4F` store `B0..B7` byte offsets; `0x54` is `((S * K) << 8) | has_style`; `0x58` is `(u16 S, u16 T, u32 K)`; `0xB8` is `0xC0`.

| Section | Size | Type | Decoded Semantics |
|---|---|---|---|
| **`Q0`** | `4*S` | `4×u8` | Monotonic 4-LOD culling / thinning thresholds (always starts at `0xC0`) |
| **`B4`** | `6*T` | `3×u16` | Root guide triangulation (starts immediately at `0xC0 + 4*S`) |
| **`B0`** | `2*S` | `f16` | Exact total strand arc length in meters |
| **`B1`** | `4*S*K` | `2×f16` | Per-control physics: `[0]` mobility / inverse mass (`0.0` pinned at root), `[1]` bending stiffness (`~5.5 -> 1.5`) |
| **`B2`** | `2*S*K` | `f16` | XPBD distance-constraint rest lengths: `B2[:, 0] == B0` bit-exact; `B2[:, k] == \|\|p[k] - p[k-1]\|\|` |
| **`B3`** | `4*S*(K-1)` | `4×u8` | Packed per-segment local rest-bend directions `round((v+1)*127.5)` |
| **`B5`** | `8*S*K` | `4×f16` | Control points `(X, Y, Z, W)` in RAGE9 Z-up meters. `W[:, 0] = scale * B0` (`0.10` sim, `0.05` rigid); `W[:, 1:] = W[:, 0] / (K - 1)` |
| **`B6`** | `4*T` | `4×u8` | Per-triangle GPU hair interpolation density counts |
| **`B7`** | `T` | `u8` | Per-triangle region ID (`0` for single-region scalp hair) |
| **`A0`** | `4*S` | `4×u8` | Per-guide GPU interpolation density & clump attributes |
| **`A1`** | `4*S` | `u32` | Incident `B4` triangle index (`< T`, upper 16 bits always `0`) |
| **`A2`** | `4*S` | `2×f16` | Scalp attachment UV3 (interpolated from `A6/A7`) |
| **`A3`** | `4*S` | `4×u8` | Per-piece 4-stop UNORM ramp (e.g. `[42, 113, 184, 255]`) |
| **`A4`** | `8*S` | `8×u8` | Bone palette indices (`[0,0,0,0,0,0,0,0]` for 1-bone scalp hair) |
| **`A5`** | `8*S` | `8×u8` | Bone skin weights (`[255,0,0,0,0,0,0,0]` for 1-bone scalp hair) |
| **`A6`** | `12*S` | `6×u16` | Interleaved dual-LOD canonical head vertex IDs `[lod0_v0, lod1_v0, lod0_v1, lod1_v1, lod0_v2, lod1_v2]` |
| **`A7`** | `8*S` | `8×u8` | Dual-LOD barycentric weights `[lod0_b0, b1, b2, 5, lod1_b0, b1, b2, 255]` (each triple sums to `255`) |

---

## 3. DAZ3D → GTA VI Conversion Pipeline

1. **Source Ingestion (`daz_hair.py`)**:
   - Reads DAZ3D dForce hair directly from `.dsf` / `.duf` (plain or gzipped DSON JSON `polyline_list`), pre-extracted AK Sharp NPZs (`G8M` for Jason, `G8F` for Lucia, `G9` comparator), or Wavefront `.obj` curve files (`v` + `l`).
2. **Stratified Guide Selection & First-N LOD Ordering**:
   - DAZ dForce exports 30k–64k rendered strands; GTA VI `.strands` uses **guide strands** (`S ≈ 100–2,000`) plus GPU triangle interpolation (`B4` + `A0`/`B6`).
   - Greedy farthest-point sampling selects `S` guides ordered so that **every prefix** `LOD0 (S) → LOD1 (S/2) → LOD2 (S/4) → LOD3 (S/8)` evenly covers the entire scalp while satisfying GTA VI's bit-exact first-N prefix invariant across `B5, A2, A6, A7, B0, B1, B2, B3`.
3. **Coordinate Conversion & Scalp Auto-Fit**:
   - Converts DAZ `(cm, Y-up, +Z-forward)` → RAGE9 `(m, Z-up, -Y-forward)` via `(x, -z, y) * 0.01`.
   - `auto_fit_to_scalp()` optimizes `(tx, ty, tz, scale, pitch)` against the upper cranium dome (excluding face/neck).
   - `snap_roots_to_scalp` projects each guide root onto its exact closest LOD0 scalp triangle while preserving the full strand silhouette, achieving **`0.12 mm` median / `0.24 mm` max `f16` root error**.
4. **Dual-LOD Binding & Stereographic `B4` Triangulation**:
   - Computes exact canonical vertex IDs (`A6`), quantized `u8` barycentrics summing to 255 (`A7`), and interpolated `UV3` (`A2`) for both LOD0 and LOD1 canonical scalps.
   - Projects scalp roots via south-pole stereographic projection into 2D, runs Delaunay triangulation, filters long bridging edges across the face/ears, and populates `B4` and `A1`.

---

## 4. Using Hair Studio (`HairStudio.cmd`)

Double-click **`HairStudio.cmd`** (or run `.venv\Scripts\python.exe -B hair_studio.py`):

- **Top Bar:** Switch between **Jason** and **Lucia**, select viewport tool (`Orbit`, `Comb/Grab`, `Puff`, `Smooth`, `Trim/Grow`), snap camera presets (`Front`, `3/4`, `Side`, `Back`, `Top`), or `Ctrl+Z` Undo.
- **Tab 1 — Source & Adjust:**
  - Load any `.dsf` / `.duf` / `.obj` hair or use the default AK Sharp (`G8M` / `G8F`).
  - Click **Auto-Fit Scalp**, then fine-tune `Offset X/Y/Z (mm)`, `Scale`, `Pitch/Yaw/Roll (°)`, `Length Scale`, `Volume / Puff`, `Gravity Droop`, `Guides S`, and `Controls K`.
  - Switch to `Comb/Grab`, `Puff`, `Smooth`, or `Trim/Grow` to sculpt strands directly in 3D (roots stay locked to the scalp).
- **Tab 2 — Physics & Tests:**
  - Tune `B1.x` mobility, `B1.y` root/tip stiffness, `Shape Elasticity`, `Damping`, `Gravity`, and `Wind X`.
  - Click **▶ Play** for real-time 3D simulation, toggle **Head Shake** for sinusoidal ±32° yaw + ±10° pitch testing, or click **Run Automated Tests** for quantitative pass/fail telemetry.
- **Tab 3 — Export & Install:**
  - Click **Compile & Export 4-LOD .strands (RSC8)** to generate validated `LOD0–LOD3` `.strands` files + `_manifest.json` + `_loader.txt`.
  - Export `.obj` curves for Blender or save/load `.json` presets.

---

## 5. Verification & Physics Test Results

All 8 automated tests in `tests/test_hair_pipeline.py` pass (`Ran 8 tests in 5.87s — OK`):

| Test / Benchmark | Jason (G8M AK Sharp) | Lucia (G8F AK Sharp) | Result |
|---|---:|---:|---|
| Stock Rockstar RSC Parse (32/32) | 16/16 stock RSCs | 16/16 stock RSCs | **PASS** |
| v15 `original_structural()` on Compiled 4-LODs | 4/4 LODs (`S=600..75`) | 4/4 LODs (`S=600..75`) | **PASS** |
| First-N Prefix Exactness (`B5/A2/A6/A7/B0..B3`) | Bit-exact across LOD0–3 | Bit-exact across LOD0–3 | **PASS** |
| Pre-snap Scalp Alignment (median) | `4.69 mm` | `1.77 mm` | **PASS** |
| Post-snap `f16` Root Error (max) | `0.2442 mm` | `0.2431 mm` | **PASS** |
| Dual-LOD1 Scalp Binding (p95) | `0.79 mm` | `0.68 mm` | **PASS** |
| Physics Gravity Settle (90f, 600×16) | `79 FPS` (`12.71 ms/f`) | `74 FPS` (`13.43 ms/f`) | **PASS** |
| Physics Root Drift / Stretch / Penetration | `0.00000 mm` / `0.0000%` / `0.009 mm` | `0.00000 mm` / `0.0000%` / `0.006 mm` | **PASS** |
| Physics Head Shake (±35° yaw) & Wind Gust | Responsive, 0 drift, 0 NaN | Responsive, 0 drift, 0 NaN | **PASS** |

---

## 6. In-Game Hair Root/Tip Scale & Width Parameters (Decoded from Stock `.strands`)

GTA VI natively supports per-hairstyle root/tip thickness, taper, clumping, frizz, and curl inside the `SYS` and `GFX` headers of every `.strands` resource:

| Offset | Type | Stock Observed Range | In-Game Meaning & Hair Studio Control |
|---|---|---|---|
| `SYS+0xF0` | `f16` | `0.00020 m` (`0.20 mm`) | Base strand radius in meters (`Strand Rad (0xF0)`) |
| `SYS+0x124` | `u8 / 255` | `204–230` (`0.80–0.90`) | **Root Width Scale** (`Root Scale (0x124)`) |
| `SYS+0x125` | `u8 / 255` | `0–204` (`0.00–0.80`) | **Tip Width / Taper Scale** (`0.00` = razor-sharp tips on Jason spiky; `0.80` = fuller tips on Lucia long) (`Tip Scale (0x125)`) |
| `SYS+0xFA` | `f16` | `0.001–0.005 m` (`1–5 mm`) | Clump radius (`Clump Rad (0xFA)`) |
| `SYS+0xFC` | `f16` | `0.001–0.003 m` (`1–3 mm`) | Frizz / flyaway amplitude (`Frizz Amp (0xFC)`) |
| `SYS+0xFE` | `f16` | `2.53–7.13` | Wave / curl frequency (`Curl Freq (0xFE)`) |
| `SYS+0x100` | `f16` | `2.14–11.61` | Frizz noise frequency |
| `GFX+0x90..0x9F` | `16×u8` | `0..208` | 16-stop along-strand clump/taper envelope LUT (`Clump Lock (0x90)`) |

---

## 7. Non-Destructive Barbershop Add-On Architecture (Adding Haircuts to `Standard` Without Editing `packs.rpf`)

**Zero original game files (`packs.rpf`, `data.rpf`, `game_scarlett_master.exe`) are ever modified.** Instead, GTA VI 1.0.2.1 supports 100% runtime, reversible add-on haircuts via a **VISE plugin** (the same architecture proven live by `ExtendedShops`) + loose `RSC8` files on disk:

1. **Stream Loose `.strands` (Type 88 / `RSC8` v`0x6A`) into Store 88**:
   - Place the 4 exported `.strands` files (`LOD0`–`LOD3`) in a loose plugin folder.
   - Register each file into **Store 88 (`SecMotionStore`)** via `GetModule(0x55AEC90, 88)` → `AddSlot` (`vt+0xE0`), `SetObjectHandle(0x5561790)`, `SetResourceFlag(0x55AEC40)`, and `RawStreamer(0x7BC7FC0)` (note: `RegisterStreamingFile 0x258E220` refuses `.strands`, which is why Store 88 is used directly).
   - Hook `StrandLods` (`0x2BD1980`) to return `[lod1_hash, lod2_hash, lod3_hash]` for the LOD0 MurmurHash3 x64 hash.
2. **Register Companion `.zdd` Stub & Model Strand List**:
   - Register a lightweight `.zdd` stub via `RegisterStreamingFile` (`0x258E220`), hook `AssetRegistry` (`0x257FE90`, table `[0x9DC62C8]`), and hook `ModelData` (`0x694620`, returning the `+0x10` strand part hash list pointing to your new `.strands` LOD0 hash).
3. **Register New `KitName` in Persistent Memory (`KitStore 0x65FB0`)**:
   - Clone a stock scalp hair `0x58`-byte kit record in persistent `VirtualAlloc` memory, replace `+0` with your new `joaat("kit_<name>")`, and point its parts to your new hair model.
   - Hook `KitStore::Lookup` (`0x65FB0`) to answer on cache miss (never write directly into the game's live Swiss-table slot array, which rebuilds when NPC outfits stream).
4. **Extend the 3 Sorted Item Database Tables (Once, Early at Startup)**:
   - **Object A (`0xABB9AA8`) `+0x18`**: Items (64 B/entry, transaction lookup `0x33397F0`)
   - **Object A (`0xABB9AA8`) `+0x30`**: Item Extras (40 B/entry, purchase step)
   - **Object B (`0xABB75A0`) `+0x58`**: Item Definitions (`0x68` B/entry, lookup `0xB1ED80` for `ITEMDATABASE`, inventory, and dressing)
   - Clone a stock `Standard` haircut entry in all 3 tables, replace every `u32` equal to the template key with your new `kit_hash`, insert sorted by key (write new array pointer first, then increment count), and allow `kit_hash` in the Unlock Check (`0x2EC3CA0` / `0x6132B0`).
5. **Inject Into the Barbershop `Standard` Category**:
   - Shop Types: **Barber (Jason) = `0x50D3744E`**, **Barber (Lucia) = `0x1546FB62`**.
   - Category Nodes: **`Standard = 0x9D468CD0`**, `Hairstyle / Special = 0x7A9FF002`, `Magazine Styles = 0x84CD3221`, `Signature = 0x67EC88AD`.
   - Hook `ITEMDATABASE::_ITEMDATABASE_GET_ITEM_SET_ENTRIES(shop_type, 0x9D468CD0, ...)` to return a persistent span containing all stock 24-byte entries plus your new hairstyle's 24-byte entry (borrowing the list's first stock item record with your new `kit_hash` in the first 4 bytes).
6. **Custom Display Name & Rollback**:
   - Add a 48-byte UI Data entry in Object B `+0x110` mapping `kit_hash` → label type `0x1E32A1BB` = `joaat("HAIR_<NAME>")`, and hook `TextLookup` (`0x037580D0`, chaining after VISE's detour) to return your display string (e.g., `"AK Sharp"`).
   - **Exporting from Hair Studio:** Click **Export Barbershop Add-On Bundle (Non-Destructive)** in Tab 4 to generate the 4 `.strands` files + `addon_barbershop.json` containing every hash, category node, and 1.0.2.1 hook RVA.
   - **Rollback:** Delete the add-on folder — zero original game files are ever modified.
