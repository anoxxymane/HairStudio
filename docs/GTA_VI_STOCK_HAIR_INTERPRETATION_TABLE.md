# GTA VI Stock Hair Groom Interpretation Table (137 Authentic `packs.rpf` Grooms)

Empirical specification derived from **137 unique authentic stock GTA VI (1.0.2.1) `.strands` (Type 88 / `RSC8` v`0x6A`) grooms** in `packs.rpf` + all **15 protagonist hair assets** (5 Jason `mr1`, 10 Lucia `fr1`) in `work/index/hair_links.json` + SixNG `groom.rs` / `hairgen.rs` shader-derived semantics.

---

## 1. Protagonist Stock Hair Assets (Multi-Piece Architecture)

Rockstar builds protagonist hairstyles as **2 to 8 linked `.strands` pieces** per `.zdd` drawable (each piece having a 4-LOD chain `LOD0..LOD3`), splitting short scalp under-fill (`ct=0`, high `D0`) from long clumped spikes/locks (`ct=1`/`ct=0`/`ct=2`, high `D4`):

| Character | Asset Name (`packs.rpf` placeholder) | Model Hash64 | Pieces |
|---|---|---|---:|
| Jason | `player_story000_01_hairbuzzcut_mr1_000_straight_l01_non_non_n_full` | `0xAFE03DF3B4B6BDCC` | 2 |
| Jason | `player_story000_01_hairbuzzcut_mr1_001_straight_l02_f02_non_n_full` | `0xA02A4939D6788165` | 5 |
| Jason | `player_story000_01_hairfohawk_mr1_001_wavy_l03_f02_sf_p_full` | `0x7719F6595D27288E` | 3 |
| Jason | `player_story000_01_hairmullet_mr1_000_wavy_l05_non_sf_p_full` | `0x8451BDB8DA487ACE` | 5 |
| Jason | `player_story000_01_hairspiky_mr1_000_straight_l03_non_non_p_full` | `0x3AC7A7F57ECEAC07` | 4 |
| Lucia | `player_story000_00_hairbob_fr1_000_straight_l06_non_non_m_full` | `0x783A4D4785D8114C` | 8 |
| Lucia | `player_story000_00_hairbob_fr1_001_wavy_l05_f03_sr_p_full` | `0x410CB577CBBBBC3E` | 4 |
| Lucia | `player_story000_00_hairbob_fr1_029_wavy_l05_f03_sr_p_full` | `0x1E338007115DB749` | 4 |
| Lucia | `player_story000_00_hairbuzzcut_fr1_000_straight_l01_non_non_n_full` | `0x3520F12F938B42DB` | 2 |
| Lucia | `player_story000_00_hairpixie_fr1_000_straight_l06_non_sf_p_full` | `0x7D37239A3B639B81` | 4 |
| Lucia | `player_story000_00_hairpixie_fr1_001_wavy_l03_non_non_n_full` | `0x72214B25657F08BB` | 3 |
| Lucia | `player_story000_00_hairponytail_fr1_000_wavy_l08_non_sb_n_full` | `0x4D1F941085B0AA10` | 6 |
| Lucia | `player_story000_00_hairponytail_fr1_001_wavy_l08_non_sb_m_full` | `0x11BEDD51AF8E926F` | 8 |
| Lucia | `player_story000_00_hairponytail_fr1_002_wavy_l08_non_sm_m_full` | `0x4FEF821FBA031A63` | 8 |
| Lucia | `player_story000_00_hairponytail_fr1_002_wavy_l08_non_sm_p_full` | `0xB0F7C9F880055F78` | 7 |

### Reference Breakdown: Jason Spiky (`3ac7a7f5`) & Lucia Pixie (`7d37239a`)

| Piece | Role | `S` (LOD0) | `T` | `K` | `ct` (`+0x12D`) | `SYS+0x20` | `SYS+0x24` (LOD0 / LOD3) | `D0` (Scattered) | `D4` (Clumped) | Width (`+0xF0`) | Taper (`+0x110..11F`) | Pull (`GFX+0x90..9F`) | `A0[:,1]` Radius |
|---|---|---:|---:|---:|---:|---|---|---:|---:|---:|---|---|---:|
| Jason Spiky P0 (`1133d2010`) | Short dense scalp under-layer | 923 | 1675 | 3 | `0` | `0x005E0100` | `0x00007F82` / `0x00007F82` | 46,623 | 0 | `0.20 mm` | `[205..201]` | `[161..0]` | `4 mm` |
| Jason Spiky P1 (`1133f3010`) | Accent locks | 45 | 66 | 8 | `2` | `0x005F8100` | `0x0001ED8A` / `0x0000ED8A` | 267 | 329 | `0.20 mm` | `[255..255]` | increasing | `5 mm` |
| Jason Spiky P2 (`1133fa010`) | Long front/top spikes | 466 | 852 | 14 | `1` | `0x005F8100` | `0x0001FF8A` / `0x0000FF8A` | 1,648 | 4,928 | `0.20 mm` | `[255..255]` | `[54..208]` | `6 mm` |
| Jason Spiky P3 (`113419010`) | Main crown spikes | 167 | 271 | 8 | `0` | `0x005F8100` | `0x0001BF8A` / `0x0000BF8A` | 6,597 | 15,054 | `0.22 mm` | `[255..255]` | `[11..149]` | `5 mm` |
| Lucia Pixie P0 (`112e14010`) | Long accent locks | 150 | 47 | 26 | `1` | `0x005F8100` | `0x0001BF8A` / `0x0000BF8A` | 0 | 3,403 | `0.20 mm` | `[255..255]` | `[2..156]` | `7 mm` |
| Lucia Pixie P1 (`112e71010`) | Centroid clump mid-layer | 284 | 456 | 13 | `2` | `0x00FE0100` | `0x0001DD8A` / `0x0000DD8A` | 2,271 | 4,560 | `0.00*` | `[0..0]*` | `[30..187]` | `5 mm` |
| Lucia Pixie P2 (`112e80010`) | Scattered scalp base | 305 | 511 | 9 | `0` | `0x00FE0100` | `0x0001ED8A` / `0x0000ED8A` | 15,973 | 0 | `0.00*` | `[0..0]*` | `[0..73]` | `4 mm` |
| Lucia Pixie P3 (`112eb0010`) | Main crown & bangs | 215 | 380 | 22 | `0` | `0x005F8100` | `0x0001C58A` / `0x0000C58A` | 10,300 | 7,139 | `0.00*` | `[0..0]*` | `[6..193]` | `5 mm` |

> `*` When `width == 0` and `taper == [0..0]`, GTA VI falls back to the carrier's `type30` shader parameter width/taper. When `width > 0` (our custom grooms), **`taper[16]` is actively multiplied against `width`**, so `taper == [0..0]` produces 0.000 mm invisible strands!

---

## 2. Master Binary Field Interpretation Table (137 Stock Grooms)

| Offset | Type | Meaning | Observed Stock Range (137 Grooms) | Critical Invariant / Autoconverter Rule |
|---|---|---|---|---|
| `RSC8+0x08..0F` | `u32, u32` | `cpu_flags`, `gfx_flags` | Single-page `pagemap = 0x00000101` | If `gfx_size > 0xFFF0`, **MUST** pad to exact `0x10000` (64 KB) multiple (`0x144EFC910`). |
| `SYS+0x20` / `GFX+0x74` | `u32` | Feature / shader variant bitmask | `0x005E0100` (no clumps), `0x005F8100` (clumps/spikes) | Use `0x005F8100` for clumped hair, `0x005E0100` for scattered-only. |
| **`SYS+0x24`** | `u32` | **Runtime generator / sim feature flags** | **`0x00007F82`** (no clumps, no sim)<br>**`0x00007F86` / `0x0000BF8A`** (`ct=0`, `D4>0`, no sim)<br>**`0x0000FF8A` / `0x0000BF8A`** (`ct=1`, `D4>0`, no sim)<br>**`+ 0x00010000`** when `B1/B2/B3` sim present | **CRITICAL:** Bit 2 (`0x04`) or Bit 3 (`0x08`) **MUST** be set whenever `D4 > 0`! Passing `0x00007F82` with `D4 > 0` causes GTA VI to **skip all `D4` clumped strands**! |
| `SYS+0xC8..CF` | `u32, u32` | `context_preset`, `lod_preset` | Jason: `(0x74792000, 0x1CAEB442)`<br>Lucia: `(0xADF08015, 0xD54A2D40)` | Must match protagonist scalp HairContextSetup & HairLODPreset. |
| `SYS+0xD0` (`D0`) | `u32` | `gen_class0` (scattered strand budget) | `0` .. `55,809` | **MUST** equal `sum(B6[:, 0])`. |
| `SYS+0xD4` (`D4`) | `u32` | `gen_class1` (clumped strand budget) | `0` .. `54,220` | If `ct == 1`: **`D4 == sum(A0[:, 0])`** (13/13 stock).<br>If `ct in (0, 2)`: **`D4 == sum(B6[:, 1])`**. |
| `SYS+0xF0` | `f16` | Base strand width in **metres** | `0.15` – `0.23 mm` (human scalp; med `0.20 mm`) | Use `0.20–0.23 mm` for human hair (`0.22 mm` default). |
| `SYS+0xF8..103` | `6 × f16` | Style group 0: `(bend, fade_m, noise_m, curl_m, noise_f, curl_f)` | `bend: 0.01–0.68 (med 0.11)`<br>`fade_m: 0.005–0.50 (med 0.03)`<br>`noise_m: 0.001–0.008 (med 0.002)`<br>`curl_m: 0.001–0.014 (med 0.002)`<br>`noise_f: 0.0001–48 (med 6.0)`<br>`curl_f: 0.0001–53 (med 6.3)` | **CRITICAL:** `curl_m` and `noise_m` are in **METRES**! Values > `0.015 m` explode strands off the head. Keep `0.0005–0.0015 m` for sharp styles. |
| **`SYS+0x110..11F`** | `16 × u8` | **16-step root-to-tip width taper (`/ 255`)** | **Stock median:** `[255, 255, ..., 255, 194]`<br>**Stock sharp:** `[255, ..., 255, 253, 240, 111]` | **CRITICAL:** Stay **`235–255` for the first 80–85% of the strand** and ONLY taper at the **last 3–4 stops** down to `115–155` (`45–60%`). Early tapering below `100/255` makes GTA VI's stochastic TAA render hair as **translucent gray smoke**! |
| `SYS+0x12A..12B` | `u8, u8` | `clump_scale` (heading, side `/ 255`) | `[255, 255]` (`1.0, 1.0`) in >95% of grooms | Keep `0xFF, 0xFF`. |
| `SYS+0x12C` | `u8` | `tint_weight` (`/ 255`) | `255` (`1.0`) | Keep `0xFF`. |
| **`SYS+0x12D`** | `u8` | **`clump_type` (`ct`)** | `0`: 76 grooms (tri-hashed clumps)<br>`1`: 40 grooms (single-guide `smh_gen_16`)<br>`2`: 21 grooms (tri-centroid clumps) | `ct=1` for distinct spikes/locks (`f24 = 0x0000FF8A` / `0x0001FF8A`); `ct=0` for smooth/blended volume (`f24 = 0x0000BF8A` / `0x0001BF8A`). |
| `GFX+0x60..63` | `2 × f16` | `length_var = (amount, lowest)` | `amount: med 0.20`, `lowest: med 0.67` | `(0.25, 0.72)` gives natural organic tip variation without raggedness. |
| **`GFX+0x90..9F`** | `16 × u8` | **16-step clump pull profile (`0=wide, 255=pinched`)** | **125 / 130 increasing** root→tip!<br>Stock median: `[6, 20, 31, 47, 60, 73, 90, 111, 135, 149, 147, 157, 160, 174, 207, 208]` | `offset(t) = (1 - pull(t)/255) * R * T`. Always **monotonically increasing** from `~10` at root (full scalp coverage) to `160–225` at tip (sharp defined spikes). |
| `B4` | `T × 3 u16` | Scalp guide triangulation | **5,342 / 5,344 (99.96%) CW-outward** (`dot < 0`) | Enforce CW-outward winding + reject incoherent triangles across parts/bangs/spike gaps (`B6[:,0] = 0`). |
| `A0[:, 0..1]` | `S × 4 u8` | `[0]` per-guide clump count, `[1]` clump radius mm | `radius: 2–12 mm` (med `5 mm`) | Derive directly from 9D DAZ cluster member counts & p75 root spread! |

---

## 3. DAZ dForce → GTA VI Auto-Conversion Mapping Rules

1. **9D Trajectory Guide Reduction (`root*1.0, mid*0.7, tip*1.4`)**: Clusters all source DAZ strands (`63,848` on AK Sharp) into `S=600` prefix-ordered spike/lock centerlines, extracting real per-guide density (`A0[:,0]`) and root spread (`A0[:,1] = 2..12 mm`).
2. **Coherence-Filtered `B4` Triangulation**: Filters out bridging triangles across forehead bang openings and diverging spikes (`B6[:,0] = 0` on incoherent triangles) so wispy bangs stay wispy and negative space between spikes stays clean.
3. **Opaque Glossy Width + Late-Tip Taper**: `width = 0.22 mm`, `taper = [255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 248, 228, 192, 135]` — prevents TAA smoke artifacts while keeping sharp pointed tips.
4. **Authentic `SYS+0x24` Feature Bits**: Automatically sets `0x0000FF8A` (`ct=1`) or `0x0000BF8A` (`ct=0`) whenever `D4 > 0` (`+ 0x00010000` when simulation is enabled) so GTA VI actually dispatches the clump compute shader!
