// HairStudioAddon.cpp — Clean-Room Non-Destructive GTA VI (1.0.2.1) Barbershop Hair Add-On Plugin
// Target Runner: Vodka + ViceHook 0.3.5 (Xbox Series build 1794606036 / 1.0.2.1)
// Zero packs.rpf / data.rpf / executable modifications. Uninstall by deleting HairStudioAddon.asi + folder.

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>
#include <algorithm>
#include <atomic>
#include <mutex>
#include <fstream>
#include "npc_hairs_data.h"

// ── ViceHook 0.3.5 Dynamic Imports ───────────────────────────────────────────
using fn_getGameBase      = uintptr_t (*)();
using fn_scriptRegister   = void (*)(HMODULE, void(*)());
using fn_scriptUnregister = void (*)(HMODULE);
using fn_scriptWait       = void (*)(DWORD);
using fn_logLine          = void (*)(const char*);
using fn_showNotification = void (*)(const char*);

static HMODULE              g_self       = nullptr;
static uintptr_t            g_base       = 0;
static fn_getGameBase       vh_gameBase  = nullptr;
static fn_scriptRegister    vh_reg       = nullptr;
static fn_scriptUnregister  vh_unreg     = nullptr;
static fn_scriptWait        vh_wait      = nullptr;
static fn_logLine           vh_log       = nullptr;
static fn_showNotification  vh_notify    = nullptr;
static std::string          g_addon_dir;
static std::atomic<bool>    g_stop{false};

static void Log(const char* fmt, ...) {
    char buf[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);

    std::string line = std::string("[HairStudioAddon] ") + buf;
    if (vh_log) vh_log(line.c_str());
    if (!g_addon_dir.empty()) {
        std::ofstream f(g_addon_dir + "\\HairStudioAddon.log", std::ios::app);
        if (f) f << line << "\n";
    }
}

// Persistent non-freed memory (2 MB bump-arena, 16-byte aligned; survives hot-reload while game holds pointers)
static std::mutex g_alloc_mtx;
static uint8_t*   g_arena_cur = nullptr;
static size_t     g_arena_rem = 0;

static uint8_t* AllocPersistent(size_t bytes) {
    if (bytes == 0) bytes = 16;
    size_t aligned = (bytes + 15u) & ~size_t(15u);
    if (aligned > 512u * 1024u) {
        return reinterpret_cast<uint8_t*>(VirtualAlloc(nullptr, (aligned + 4095u) & ~size_t(4095u), MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
    }
    std::lock_guard<std::mutex> lk(g_alloc_mtx);
    if (aligned > g_arena_rem) {
        constexpr size_t kChunk = 2u * 1024u * 1024u;
        uint8_t* chunk = reinterpret_cast<uint8_t*>(VirtualAlloc(nullptr, kChunk, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
        if (!chunk) return nullptr;
        g_arena_cur = chunk;
        g_arena_rem = kChunk;
    }
    uint8_t* out = g_arena_cur;
    g_arena_cur += aligned;
    g_arena_rem -= aligned;
    return out;
}

// Allocate RWX memory within +-1.5 GB of target so 5-byte E9 jumps & RIP-relative disp32 always fit!
static uint8_t* AllocNear(uintptr_t near_addr, size_t size) {
    const uintptr_t step = 0x10000;
    for (int64_t delta = 0x100000; delta < 0x60000000LL; delta += step) {
        for (int sign : { -1, 1 }) {
            uintptr_t cand = (near_addr + sign * delta) & ~(step - 1);
            if (cand < 0x10000000ULL) continue;
            void* p = VirtualAlloc(reinterpret_cast<void*>(cand), size, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE);
            if (p) return reinterpret_cast<uint8_t*>(p);
        }
    }
    return nullptr;
}

// ── Safe x64 Near-Jump Detour with Exact RIP-Relative disp32 Relocation ──────
struct Hook {
    uint8_t* target = nullptr;
    uint8_t* tramp  = nullptr;
    uint8_t  saved[32]{};
    size_t   len = 0;
    bool     active = false;
};

static bool InstallHook(
    Hook& h,
    uint32_t rva,
    const uint8_t* expect,
    size_t expect_len,
    size_t steal_len,
    int rip_disp_off,   // byte offset of RIP-relative disp32 inside stolen bytes, or -1 if none
    int rip_instr_end,  // byte offset of end of that RIP-relative instruction
    void* detour,
    const char* name)
{
    if (!g_base || steal_len < 5 || steal_len > 28) return false;
    uint8_t* addr = reinterpret_cast<uint8_t*>(g_base + rva);
    if (expect && expect_len > 0 && std::memcmp(addr, expect, expect_len) != 0) {
        Log("SKIP hook %s at +0x%X: prologue mismatch (%02X %02X %02X %02X)",
            name, rva, addr[0], addr[1], addr[2], addr[3]);
        return false;
    }
    // Layout of near page: [0..47] trampoline (stolen bytes + abs jmp back), [48..63] abs jmp to detour
    uint8_t* mem = AllocNear(reinterpret_cast<uintptr_t>(addr), 4096);
    if (!mem) {
        Log("SKIP hook %s: AllocNear failed", name);
        return false;
    }
    uint8_t* tr    = mem;
    uint8_t* relay = mem + 48;

    std::memcpy(h.saved, addr, steal_len);
    std::memcpy(tr, addr, steal_len);

    // Relocate RIP-relative disp32 if present
    if (rip_disp_off >= 0 && rip_disp_off + 4 <= (int)steal_len) {
        int32_t old_disp = 0;
        std::memcpy(&old_disp, addr + rip_disp_off, 4);
        intptr_t target_va = reinterpret_cast<intptr_t>(addr + rip_instr_end) + old_disp;
        intptr_t new_disp  = target_va - reinterpret_cast<intptr_t>(tr + rip_instr_end);
        if (new_disp < INT32_MIN || new_disp > INT32_MAX) {
            Log("SKIP hook %s: RIP relocation out of 32-bit range", name);
            VirtualFree(mem, 0, MEM_RELEASE);
            return false;
        }
        int32_t d32 = static_cast<int32_t>(new_disp);
        std::memcpy(tr + rip_disp_off, &d32, 4);
    }

    // Trampoline tail: FF 25 [0] <addr + steal_len>
    tr[steal_len + 0] = 0xFF; tr[steal_len + 1] = 0x25;
    std::memset(tr + steal_len + 2, 0, 4);
    uint64_t ret_addr = reinterpret_cast<uint64_t>(addr + steal_len);
    std::memcpy(tr + steal_len + 6, &ret_addr, 8);

    // Relay: FF 25 [0] <detour>
    relay[0] = 0xFF; relay[1] = 0x25;
    std::memset(relay + 2, 0, 4);
    uint64_t dst = reinterpret_cast<uint64_t>(detour);
    std::memcpy(relay + 6, &dst, 8);

    // Patch target with 5-byte relative E9 jump to near relay
    intptr_t rel5 = reinterpret_cast<intptr_t>(relay) - reinterpret_cast<intptr_t>(addr + 5);
    if (rel5 < INT32_MIN || rel5 > INT32_MAX) {
        VirtualFree(mem, 0, MEM_RELEASE);
        return false;
    }
    DWORD oldProt = 0;
    if (!VirtualProtect(addr, steal_len, PAGE_EXECUTE_READWRITE, &oldProt)) {
        VirtualFree(mem, 0, MEM_RELEASE);
        return false;
    }
    addr[0] = 0xE9;
    int32_t r32 = static_cast<int32_t>(rel5);
    std::memcpy(addr + 1, &r32, 4);
    for (size_t i = 5; i < steal_len; ++i) addr[i] = 0x90;
    VirtualProtect(addr, steal_len, oldProt, &oldProt);
    FlushInstructionCache(GetCurrentProcess(), addr, steal_len);

    h.target = addr;
    h.tramp  = tr;
    h.len    = steal_len;
    h.active = true;
    Log("Hooked %s at +0x%X (steal=%zu, near_tramp=0x%llX)", name, rva, steal_len, (unsigned long long)tr);
    return true;
}

static void RemoveHook(Hook& h) {
    if (!h.active || !h.target) return;
    DWORD oldProt = 0;
    if (VirtualProtect(h.target, h.len, PAGE_EXECUTE_READWRITE, &oldProt)) {
        std::memcpy(h.target, h.saved, h.len);
        VirtualProtect(h.target, h.len, oldProt, &oldProt);
        FlushInstructionCache(GetCurrentProcess(), h.target, h.len);
    }
    h.active = false;
}

// ── AK Sharp Add-On Hair Definitions (from addon_barbershop.json) ────────────
struct HairAddon {
    const char* name;
    const char* display_name;
    uint32_t    kit_hash;         // New KitName JOAAT
    uint32_t    template_kit;     // Stock template KitName (Jason Spiky / Lucia Pixie)
    uint32_t    shop_type;        // 0x50D3744E Jason / 0x1546FB62 Lucia
    uint32_t    category_node;    // 0x9D468CD0 Standard
    uint32_t    label_hash;       // Text label hash
    uint64_t    strands_hash[4];   // MurmurHash3 x64 for Piece 0 (Dense Base) LOD0..LOD3
    const char* strands_rel[4];    // Relative paths for Piece 0
    uint64_t    strands_hash2[4];  // Optional Piece 1 (Outer Spikes) LOD0..LOD3
    const char* strands_rel2[4];   // Relative paths for Piece 1
    uint64_t*   lod_list_mem;      // Persistent 3-element array [LOD1, LOD2, LOD3] for Piece 0
    uint64_t*   lod_list_mem2;     // Persistent 3-element array [LOD1, LOD2, LOD3] for Piece 1
    uint8_t*    kit_record_mem;    // Persistent 0x58-byte cloned Kit record
    uint8_t*    asset_entry_mem;   // Unused (carrier .zdd resolves natively in AssetRegistry)
    uint8_t*    model_data_mem;    // Persistent 24-byte cloned ModelDataEntry + packed strand list (1 or 2 pieces)
    uint8_t*    binding_list_mem;  // Persistent 24-byte/entry cloned StrandBindings (+0x2BD18B0) array
    uint32_t    binding_count;     // Entry count for binding_list_mem
    uint64_t    orig_drawable_hash; // Unused stock carrier .zdd Asset.Drawable hash (hasMD=1, native DrawableStore/type30)
    uint64_t    orig_strand_hash[4]; // Carrier's original stock strand LOD0..LOD3 hashes (redirected in SecMotionFindSlot!)
    uint32_t    carrier_kit_hash;   // KitRecord that owns orig_drawable_hash
    bool        strands_loaded;
    bool        has_piece2;
};

static HairAddon g_addons[2] = {
    {
        "ak_sharp_jason", "AK Sharp",
        0xC8387E65u, 0xB54C9127u, 0x50D3744Eu, 0x1EEA4FDBu, 0x7A4B1101u,
        { 0x0ULL, 0x0ULL, 0x0ULL, 0x0ULL },
        {
            "ak_sharp_jason\\ak_sharp_jason.strands",
            "ak_sharp_jason\\ak_sharp_jason_lod1.strands",
            "ak_sharp_jason\\ak_sharp_jason_lod2.strands",
            "ak_sharp_jason\\ak_sharp_jason_lod3.strands",
        },
        { 0x0ULL, 0x0ULL, 0x0ULL, 0x0ULL },
        {
            "ak_sharp_jason\\ak_sharp_jason_spikes.strands",
            "ak_sharp_jason\\ak_sharp_jason_spikes_lod1.strands",
            "ak_sharp_jason\\ak_sharp_jason_spikes_lod2.strands",
            "ak_sharp_jason\\ak_sharp_jason_spikes_lod3.strands",
        },
        nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, 0u, 0ULL, { 0ULL, 0ULL, 0ULL, 0ULL }, 0x39C62993u, false, false
    },
    {
        "ak_sharp_lucia", "AK Sharp",
        0xB1D49A60u, 0x359A836Eu, 0x1546FB62u, 0x1EEA4FDBu, 0x7A4B1102u,
        { 0x0ULL, 0x0ULL, 0x0ULL, 0x0ULL },
        {
            "ak_sharp_lucia\\ak_sharp_lucia.strands",
            "ak_sharp_lucia\\ak_sharp_lucia_lod1.strands",
            "ak_sharp_lucia\\ak_sharp_lucia_lod2.strands",
            "ak_sharp_lucia\\ak_sharp_lucia_lod3.strands",
        },
        { 0x0ULL, 0x0ULL, 0x0ULL, 0x0ULL },
        {
            "ak_sharp_lucia\\ak_sharp_lucia_spikes.strands",
            "ak_sharp_lucia\\ak_sharp_lucia_spikes_lod1.strands",
            "ak_sharp_lucia\\ak_sharp_lucia_spikes_lod2.strands",
            "ak_sharp_lucia\\ak_sharp_lucia_spikes_lod3.strands",
        },
        nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, 0u, 0ULL, { 0ULL, 0ULL, 0ULL, 0ULL }, 0x359A836Eu, false, false
    }
};

// MurmurHash3 x64_128 h1 (seed 0, lowercase) — matches GTA VI resource hashing
static uint64_t Murmur64(const char* s) {
    std::string low(s);
    for (char& c : low) if (c >= 'A' && c <= 'Z') c = char(c - 'A' + 'a');
    const uint8_t* data = reinterpret_cast<const uint8_t*>(low.data());
    const size_t len = low.size();
    const size_t nblocks = len / 16;
    const uint64_t c1 = 0x87c37b91114253d5ULL;
    const uint64_t c2 = 0x4cf5ad432745937fULL;
    auto rotl64 = [](uint64_t x, int r) { return (x << r) | (x >> (64 - r)); };
    auto fmix64 = [](uint64_t k) {
        k ^= k >> 33; k *= 0xff51afd7ed558ccdULL;
        k ^= k >> 33; k *= 0xc4ceb9fe1a85ec53ULL;
        k ^= k >> 33; return k;
    };
    uint64_t h1 = 0, h2 = 0;
    const uint64_t* blocks = reinterpret_cast<const uint64_t*>(data);
    for (size_t i = 0; i < nblocks; ++i) {
        uint64_t k1 = blocks[i * 2 + 0], k2 = blocks[i * 2 + 1];
        k1 *= c1; k1 = rotl64(k1, 31); k1 *= c2; h1 ^= k1;
        h1 = rotl64(h1, 27); h1 += h2; h1 = h1 * 5 + 0x52dce729;
        k2 *= c2; k2 = rotl64(k2, 33); k2 *= c1; h2 ^= k2;
        h2 = rotl64(h2, 31); h2 += h1; h2 = h2 * 5 + 0x38495ab5;
    }
    const uint8_t* tail = data + nblocks * 16;
    uint64_t k1 = 0, k2 = 0;
    switch (len & 15) {
        case 15: k2 ^= uint64_t(tail[14]) << 48; [[fallthrough]];
        case 14: k2 ^= uint64_t(tail[13]) << 40; [[fallthrough]];
        case 13: k2 ^= uint64_t(tail[12]) << 32; [[fallthrough]];
        case 12: k2 ^= uint64_t(tail[11]) << 24; [[fallthrough]];
        case 11: k2 ^= uint64_t(tail[10]) << 16; [[fallthrough]];
        case 10: k2 ^= uint64_t(tail[9])  << 8;  [[fallthrough]];
        case 9:  k2 ^= uint64_t(tail[8]); k2 *= c2; k2 = rotl64(k2, 33); k2 *= c1; h2 ^= k2; [[fallthrough]];
        case 8:  k1 ^= uint64_t(tail[7])  << 56; [[fallthrough]];
        case 7:  k1 ^= uint64_t(tail[6])  << 48; [[fallthrough]];
        case 6:  k1 ^= uint64_t(tail[5])  << 40; [[fallthrough]];
        case 5:  k1 ^= uint64_t(tail[4])  << 32; [[fallthrough]];
        case 4:  k1 ^= uint64_t(tail[3])  << 24; [[fallthrough]];
        case 3:  k1 ^= uint64_t(tail[2])  << 16; [[fallthrough]];
        case 2:  k1 ^= uint64_t(tail[1])  << 8;  [[fallthrough]];
        case 1:  k1 ^= uint64_t(tail[0]); k1 *= c1; k1 = rotl64(k1, 31); k1 *= c2; h1 ^= k1;
    }
    h1 ^= len; h2 ^= len; h1 += h2; h2 += h1;
    h1 = fmix64(h1); h2 = fmix64(h2); h1 += h2;
    return h1;
}

// ── 1.0.2.1 Engine Hooks ─────────────────────────────────────────────────────
struct StrandLodList { uint64_t* items; uint32_t count; uint32_t pad; };
struct PlainTextEntry { uint64_t vtable; const char* text; };
struct ShopSpan { uint8_t* ptr; uint32_t count; uint32_t stride; };
struct ShopInvOut { uint32_t key; uint32_t pad; uint8_t* ptr; uint32_t count; uint32_t stride; };
struct ShopInvOvrOut { uint64_t key; uint8_t* inc_ptr; uint32_t inc_cnt; uint32_t inc_stride; uint8_t* exc_ptr; uint32_t exc_cnt; uint32_t exc_stride; };
using fn_StrandLods     = void (*)(StrandLodList*, uint64_t);
using fn_KitLookup      = uint8_t* (*)(uint32_t, uint32_t);
using fn_UnlockFlagTest = bool (*)(void*, uint32_t, uint8_t);
using fn_TxUnlockCheck  = bool (*)(uint32_t, uint8_t*, void*);
using fn_TextLookup     = void* (*)(void*, uint32_t, uint64_t, void*);
using fn_IsItemInShop   = bool (*)(uint32_t, uint32_t, uint32_t, uint32_t, uint32_t);
using fn_GetNodeItems   = ShopSpan* (*)(ShopSpan*, uint32_t, const uint8_t*, uint32_t);
using fn_GetCatItems    = ShopSpan* (*)(ShopSpan*, uint32_t, uint32_t);
using fn_FilloutInfo    = bool (*)(uint32_t, void*, uint32_t);
using fn_GetShopInv     = bool (*)(uint32_t, ShopInvOut*);
using fn_GetShopInvOvr  = bool (*)(uint32_t, ShopInvOvrOut*);
using fn_UiDataLookup    = uint32_t (*)(uint32_t, uint32_t, uint32_t);
using fn_IsUnlockedCtx   = bool (*)(uint32_t, uint8_t);
using fn_ModelData       = uint8_t* (*)(uint64_t, uint8_t);
using fn_SecMotionSlot   = void (*)(uint32_t*, uint64_t);
using fn_RegisterRawFile = void (*)(uint32_t*, const char*);
using fn_GetModule       = uint8_t* (*)(int);
using fn_UnlockQuery     = bool (*)(uint32_t, uint32_t);
using fn_AssetRegistry   = void* (*)(uint32_t, void*, uint64_t);

static Hook g_hk_strand_lods;
static Hook g_hk_strand_bindings;
static Hook g_hk_kit_lookup;
static Hook g_hk_unlock_flag;
static Hook g_hk_tx_unlock;
static Hook g_hk_text_lookup;
static Hook g_hk_is_in_shop;
static Hook g_hk_get_node_items;
static Hook g_hk_get_cat_items;
static Hook g_hk_fillout_info;
static Hook g_hk_get_shop_inv;
static Hook g_hk_get_shop_inv_ovr;
static Hook g_hk_ui_data_lookup;
static Hook g_hk_is_unlocked_ctx;
static Hook g_hk_model_data;
static Hook g_hk_secmotion_slot;
static Hook g_hk_item_visible;
static Hook g_hk_item_unlocked;
static Hook g_hk_item_enabled;
static Hook g_hk_unlock_set_flag;
static Hook g_hk_asset_registry;
static bool g_hooks_installed = false;
static bool g_strands_registered = false;
static bool g_templates_done = false;
static bool g_tables_done = false;
static bool g_shops_done = false;
static std::recursive_mutex g_boot_mtx;
static HANDLE g_early_thread = nullptr;
static PlainTextEntry* g_ak_text_entry = nullptr;
static PlainTextEntry* g_npc_tab_text_entry = nullptr;
static std::vector<uint32_t> g_hair_item_keys; // All stock item keys in 0x1EEA4FDB (Jason + Lucia)

// ── Validated Runtime NPC Hairstyles ("NPC" Barbershop Category Tab) ─────────
static constexpr uint32_t kNpcCatNodeKey    = 0x4E504348u; // 'NPCH' — 5th Barbershop tab
static constexpr uint32_t kNpcCatLabelHash  = 0x7A4B1103u; // "NPC" tab label
static constexpr uint32_t kNpcItemLabelBase = 0x7A4B2000u; // Per-NPC item label hash base

struct NpcHairRuntime {
    uint32_t        kit_hash;
    uint32_t        shop_type;
    uint32_t        template_kit;
    uint32_t        label_hash;
    uint64_t        drawable_hash;
    const char*     display_name;
    PlainTextEntry* text_entry;
    uint8_t*        kit_record_mem;
};

struct NpcKitIndex {
    uint32_t kit_hash;
    uint32_t idx;
};

static std::vector<NpcHairRuntime> g_npc_hairs;
static std::vector<NpcKitIndex>    g_npc_by_kit;
static std::atomic<bool>           g_npc_ready{false};

static PlainTextEntry* AllocTextEntry(const char* s) {
    if (!s) s = "";
    size_t len = std::strlen(s) + 1;
    uint8_t* mem = AllocPersistent(sizeof(PlainTextEntry) + len);
    if (!mem) return nullptr;
    auto* entry = reinterpret_cast<PlainTextEntry*>(mem);
    char* s_mem = reinterpret_cast<char*>(entry + 1);
    std::memcpy(s_mem, s, len);
    entry->vtable = g_base + 0x06501A20ULL;
    entry->text   = s_mem;
    return entry;
}

static NpcHairRuntime* FindNpcHair(uint32_t kit) {
    if (!g_npc_ready.load(std::memory_order_acquire) || g_npc_by_kit.empty()) return nullptr;
    size_t lo = 0, hi = g_npc_by_kit.size();
    while (lo < hi) {
        size_t mid = (lo + hi) / 2;
        uint32_t k = g_npc_by_kit[mid].kit_hash;
        if (k == kit) return &g_npc_hairs[g_npc_by_kit[mid].idx];
        if (k < kit) lo = mid + 1; else hi = mid;
    }
    return nullptr;
}

static bool IsDefinedNpcKit(uint32_t kit) {
    for (size_t i = 0; i < kNpcHairDefCount; ++i) {
        if (kNpcHairDefs[i].kit_hash == kit) return true;
    }
    return false;
}

static void RunBootstrapStep();

static bool IsKnownHairItem(uint32_t key) {
    for (uint32_t k : g_hair_item_keys) if (k == key) return true;
    return false;
}

static void Detour_StrandLods(StrandLodList* out, uint64_t hash) {
    for (auto& a : g_addons) {
        if (a.lod_list_mem && hash == a.strands_hash[0]) {
            static uint64_t seen_sl = 0;
            if (seen_sl != hash) {
                seen_sl = hash;
                Log("StrandLods(+0x2BD1980) HIT %s P0 (0x%016llX) -> 3 LODs", a.name, (unsigned long long)hash);
            }
            out->items = a.lod_list_mem;
            out->count = 3;
            out->pad   = 0;
            return;
        }
        if (a.has_piece2 && a.lod_list_mem2 && hash == a.strands_hash2[0]) {
            static uint64_t seen_sl2 = 0;
            if (seen_sl2 != hash) {
                seen_sl2 = hash;
                Log("StrandLods(+0x2BD1980) HIT %s P1_SPIKES (0x%016llX) -> 3 LODs", a.name, (unsigned long long)hash);
            }
            out->items = a.lod_list_mem2;
            out->count = 3;
            out->pad   = 0;
            return;
        }
    }
    reinterpret_cast<fn_StrandLods>(g_hk_strand_lods.tramp)(out, hash);
}

static void Detour_StrandBindings(StrandLodList* out, uint64_t modelHash) {
    reinterpret_cast<fn_StrandLods>(g_hk_strand_bindings.tramp)(out, modelHash);
    for (auto& a : g_addons) {
        if (a.orig_drawable_hash && modelHash == a.orig_drawable_hash && out && out->items && out->count > 0) {
            if (!a.binding_list_mem) {
                uint8_t* bcopy = AllocPersistent(size_t(out->count) * 24);
                if (bcopy) {
                    std::memcpy(bcopy, out->items, size_t(out->count) * 24);
                    int rebound = 0;
                    for (uint32_t i = 0; i < out->count; ++i) {
                        uint64_t* sh = reinterpret_cast<uint64_t*>(bcopy + i * 24);
                        if (i == 0 || *sh == a.orig_strand_hash[0]) {
                            *sh = a.strands_hash[0];
                            rebound++;
                        } else if (i == 1 && a.has_piece2) {
                            *sh = a.strands_hash2[0];
                            rebound++;
                        }
                    }
                    a.binding_list_mem = bcopy;
                    a.binding_count    = out->count;
                    Log("StrandBindings(+0x2BD18B0) CLONED %s (model=0x%016llX): count=%u rebound=%d p0=0x%016llX p1=0x%016llX",
                        a.name, (unsigned long long)modelHash, out->count, rebound,
                        (unsigned long long)a.strands_hash[0],
                        (unsigned long long)(a.has_piece2 ? a.strands_hash2[0] : 0ULL));
                }
            }
            if (a.binding_list_mem) {
                out->items = reinterpret_cast<uint64_t*>(a.binding_list_mem);
                out->count = a.binding_count;
            }
            return;
        }
    }
}

static uint8_t* Detour_KitLookup(uint32_t store, uint32_t kit) {
    static int kit_log_n = 0;
    if (kit_log_n < 15) {
        kit_log_n++;
        Log("KitLookup call #%d: store=%u kit=0x%08X", kit_log_n, store, kit);
    }
    for (auto& a : g_addons) {
        if (kit == a.kit_hash) {
            // Ensure Store 88 + Carrier + IDB are bootstrapped BEFORE savegame ped spawn resolves AK Sharp!
            if (!g_strands_registered || !g_templates_done) {
                RunBootstrapStep();
            }
            if (!a.kit_record_mem) {
                auto fnKit = reinterpret_cast<fn_KitLookup>(g_hk_kit_lookup.tramp);
                uint8_t* tmpl = fnKit(store, a.template_kit);
                if (tmpl) {
                    uint8_t* copy = AllocPersistent(0x58);
                    if (copy) {
                        std::memcpy(copy, tmpl, 0x58);
                        *reinterpret_cast<uint32_t*>(copy + 0x00) = a.kit_hash;

                        // Walk carrier_kit_hash (an unused stock strand kit with native .zdd + type30!) to get KitComponents (stride 0xB8)
                        // while preserving copy's template_kit tags/metadata!
                        uint32_t comp_src_kit = a.carrier_kit_hash ? a.carrier_kit_hash : a.template_kit;
                        struct CompCopy { uint32_t slot; uint8_t data[0xB8]; };
                        std::vector<CompCopy> collected;
                        uint32_t cur_hash = comp_src_kit;
                        uint8_t* cur_rec  = fnKit(store, comp_src_kit);
                        for (int depth = 0; depth < 16 && cur_rec; ++depth) {
                            uint32_t par  = *reinterpret_cast<uint32_t*>(cur_rec + 0x04);
                            int32_t  ccnt = *reinterpret_cast<int32_t*>(cur_rec + 0x0C);
                            uint8_t* carr = *reinterpret_cast<uint8_t**>(cur_rec + 0x10);
                            uint16_t c30  = *reinterpret_cast<uint16_t*>(cur_rec + 0x38);
                            Log("KitChain[%d] (%s, src=0x%08X): kit=0x%08X parent=0x%08X comps=%d arr=0x%llX cnt30=%u",
                                depth, a.name, comp_src_kit, cur_hash, par, ccnt, (unsigned long long)carr, unsigned(c30));
                            if (carr && ccnt > 0 && ccnt <= 64) {
                                for (int32_t ci = 0; ci < ccnt; ++ci) {
                                    const uint8_t* src = carr + ci * 0xB8;
                                    uint32_t slot_h = *reinterpret_cast<const uint32_t*>(src + 0x00);
                                    bool dup = false;
                                    for (const auto& existing : collected) {
                                        if (existing.slot == slot_h) { dup = true; break; }
                                    }
                                    if (!dup) {
                                        CompCopy cc{};
                                        cc.slot = slot_h;
                                        std::memcpy(cc.data, src, 0xB8);
                                        collected.push_back(cc);
                                    }
                                }
                            }
                            if (par == 0 || par == cur_hash) break;
                            cur_hash = par;
                            cur_rec  = fnKit(store, par);
                        }

                        if (!collected.empty()) {
                            uint8_t* ccopy = AllocPersistent(collected.size() * 0xB8);
                            if (ccopy) {
                                auto fnMD = g_hk_model_data.active
                                    ? reinterpret_cast<fn_ModelData>(g_hk_model_data.tramp)
                                    : reinterpret_cast<fn_ModelData>(g_base + 0x00694620u);

                                for (size_t ci = 0; ci < collected.size(); ++ci) {
                                    uint8_t* c = ccopy + ci * 0xB8;
                                    std::memcpy(c, collected[ci].data, 0xB8);
                                    uint32_t slot_h = *reinterpret_cast<uint32_t*>(c + 0x00);
                                    uint64_t drw_h  = *reinterpret_cast<uint64_t*>(c + 0x08); // Asset.Drawable (+0x08)
                                    uint8_t* md_orig = drw_h ? fnMD(drw_h, 1) : nullptr;
                                    uint64_t orig_strand = 0;
                                    if (md_orig) {
                                        uint8_t* mlist = *reinterpret_cast<uint8_t**>(md_orig + 0x10);
                                        if (mlist) {
                                            uint32_t hdr = *reinterpret_cast<uint32_t*>(mlist);
                                            if (hdr >= 8u) {
                                                orig_strand = *reinterpret_cast<uint64_t*>(mlist + (hdr & 7u) * 8u + 4u);
                                            }
                                        }
                                    }
                                    Log("  KitComp[%zu]: slot=0x%08X carrier_drw=0x%016llX hasMD=%d origStrand=0x%016llX",
                                        ci, slot_h, (unsigned long long)drw_h, md_orig ? 1 : 0, (unsigned long long)orig_strand);
                                    // Keep carrier_drw intact so DrawableStore (.zdd) & type30 load 100% natively!
                                    // ModelData(carrier_drw, 1) will redirect the strand list -> AK Sharp's Store-88 .zsm!
                                    if (drw_h && md_orig && !a.orig_drawable_hash) {
                                        a.orig_drawable_hash = drw_h;
                                        if (a.model_data_mem) {
                                            std::memcpy(a.model_data_mem, md_orig, 24);
                                            uint8_t* list = a.model_data_mem + 24;
                                            *reinterpret_cast<uint32_t*>(list + 0) = 8u;
                                            *reinterpret_cast<uint64_t*>(list + 4) = a.strands_hash[0];
                                            *reinterpret_cast<uint8_t**>(a.model_data_mem + 0x10) = list;
                                        }
                                        Log("  Bound carrier_drw 0x%016llX -> ModelData AK Sharp 0x%016llX!",
                                            (unsigned long long)drw_h, (unsigned long long)a.strands_hash[0]);
                                    }
                                }
                                *reinterpret_cast<int32_t*>(copy + 0x0C)  = int32_t(collected.size());
                                *reinterpret_cast<uint8_t**>(copy + 0x10) = ccopy;
                            }
                        } else {
                            Log("  WARNING: KitChain for %s (0x%08X) had 0 components!", a.name, comp_src_kit);
                        }
                        a.kit_record_mem = copy;
                    }
                }
            }
            if (a.kit_record_mem) return a.kit_record_mem;
        }
    }
    // Early save-load guard: if savegame spawns a ped wearing an NPC haircut before bootstrap finished, bootstrap now!
    if (!g_npc_ready.load(std::memory_order_acquire) && IsDefinedNpcKit(kit)) {
        RunBootstrapStep();
    }
    if (NpcHairRuntime* npc = FindNpcHair(kit)) {
        if (!npc->kit_record_mem) {
            std::lock_guard<std::recursive_mutex> lk(g_boot_mtx);
            if (!npc->kit_record_mem) {
                auto fnKit = reinterpret_cast<fn_KitLookup>(g_hk_kit_lookup.tramp);
                uint8_t* tmpl = fnKit(store, npc->template_kit);
                if (tmpl) {
                    uint8_t* copy = AllocPersistent(0x58);
                    if (copy) {
                        std::memcpy(copy, tmpl, 0x58);
                        *reinterpret_cast<uint32_t*>(copy + 0x00) = npc->kit_hash;

                        struct CompCopy { uint32_t slot; uint8_t data[0xB8]; };
                        std::vector<CompCopy> collected;
                        uint32_t cur_hash = npc->template_kit;
                        uint8_t* cur_rec  = tmpl;
                        for (int depth = 0; depth < 16 && cur_rec; ++depth) {
                            uint32_t par  = *reinterpret_cast<uint32_t*>(cur_rec + 0x04);
                            int32_t  ccnt = *reinterpret_cast<int32_t*>(cur_rec + 0x0C);
                            uint8_t* carr = *reinterpret_cast<uint8_t**>(cur_rec + 0x10);
                            if (carr && ccnt > 0 && ccnt <= 64) {
                                for (int32_t ci = 0; ci < ccnt; ++ci) {
                                    const uint8_t* src = carr + ci * 0xB8;
                                    uint32_t slot_h = *reinterpret_cast<const uint32_t*>(src + 0x00);
                                    bool dup = false;
                                    for (const auto& existing : collected) {
                                        if (existing.slot == slot_h) { dup = true; break; }
                                    }
                                    if (!dup) {
                                        CompCopy cc{};
                                        cc.slot = slot_h;
                                        std::memcpy(cc.data, src, 0xB8);
                                        collected.push_back(cc);
                                    }
                                }
                            }
                            if (par == 0 || par == cur_hash) break;
                            cur_hash = par;
                            cur_rec  = fnKit(store, par);
                        }

                        if (!collected.empty()) {
                            uint8_t* ccopy = AllocPersistent(collected.size() * 0xB8);
                            if (ccopy) {
                                auto fnMD = g_hk_model_data.active
                                    ? reinterpret_cast<fn_ModelData>(g_hk_model_data.tramp)
                                    : reinterpret_cast<fn_ModelData>(g_base + 0x00694620u);
                                bool swapped = false;
                                for (size_t ci = 0; ci < collected.size(); ++ci) {
                                    uint8_t* c = ccopy + ci * 0xB8;
                                    std::memcpy(c, collected[ci].data, 0xB8);
                                    uint32_t slot_h = *reinterpret_cast<uint32_t*>(c + 0x00);
                                    uint64_t drw_h  = *reinterpret_cast<uint64_t*>(c + 0x08);
                                    if (!swapped && (slot_h == 0x44E21C90u || (drw_h && fnMD(drw_h, 1) != nullptr))) {
                                        *reinterpret_cast<uint64_t*>(c + 0x08) = npc->drawable_hash;
                                        swapped = true;
                                        static int npc_kit_logs = 0;
                                        if (npc_kit_logs < 16) {
                                            npc_kit_logs++;
                                            Log("NPC KitLookup CLONED \"%s\" (kit=0x%08X): slot=0x%08X drw 0x%016llX -> 0x%016llX (comps=%zu)",
                                                npc->display_name, npc->kit_hash, slot_h,
                                                (unsigned long long)drw_h, (unsigned long long)npc->drawable_hash, collected.size());
                                        }
                                    }
                                }
                                *reinterpret_cast<int32_t*>(copy + 0x0C)  = int32_t(collected.size());
                                *reinterpret_cast<uint8_t**>(copy + 0x10) = ccopy;
                            }
                        }
                        MemoryBarrier();
                        npc->kit_record_mem = copy;
                    }
                }
            }
        }
        if (npc->kit_record_mem) return npc->kit_record_mem;
    }
    return reinterpret_cast<fn_KitLookup>(g_hk_kit_lookup.tramp)(store, kit);
}

static bool Detour_UnlockFlagTest(void* set, uint32_t id, uint8_t flags) {
    for (const auto& a : g_addons) {
        if (id == a.kit_hash) {
            static uint32_t seen_u = 0;
            if (seen_u != id) { seen_u = id; Log("UnlockFlagTest HIT for %s (0x%08X, flags=0x%02X) -> true", a.name, id, flags); }
            return true;
        }
    }
    if (id == kNpcCatNodeKey) return reinterpret_cast<fn_UnlockFlagTest>(g_hk_unlock_flag.tramp)(set, 0x5DF17709u, flags);
    if (FindNpcHair(id)) return true;
    bool r = reinterpret_cast<fn_UnlockFlagTest>(g_hk_unlock_flag.tramp)(set, id, flags);
    static int ulog_n = 0;
    if (ulog_n < 12 && r) {
        ulog_n++;
        Log("UnlockFlagTest sample #%d: id=0x%08X flags=0x%02X -> %d", ulog_n, id, flags, int(r));
    }
    return r;
}

static bool Detour_TxUnlockCheck(uint32_t id, uint8_t* flag, void* ctx) {
    for (const auto& a : g_addons) {
        if (id == a.kit_hash) {
            Log("TxUnlockCheck HIT for %s (0x%08X) -> true", a.name, id);
            if (flag) *flag = 0;
            return true;
        }
    }
    if (id == kNpcCatNodeKey) {
        if (flag) *flag = 0;
        return true;
    }
    if (FindNpcHair(id)) {
        if (flag) *flag = 0;
        return true;
    }
    return reinterpret_cast<fn_TxUnlockCheck>(g_hk_tx_unlock.tramp)(id, flag, ctx);
}

static void* Detour_TextLookup(void* sel, uint32_t label, uint64_t check_only, void* unused) {
    for (const auto& a : g_addons) {
        if (label == a.label_hash && g_ak_text_entry) {
            static uint32_t seen_t = 0;
            if (seen_t != label) { seen_t = label; Log("TextLookup HIT for %s (0x%08X) -> \"AK Sharp\"", a.name, label); }
            return g_ak_text_entry;
        }
    }
    if ((label == kNpcCatLabelHash || label == kNpcCatNodeKey) && g_npc_tab_text_entry) {
        static bool logged_npc_tab = false;
        if (!logged_npc_tab) {
            logged_npc_tab = true;
            Log("TextLookup HIT for NPC category tab (0x%08X) -> \"NPC\"", label);
        }
        return g_npc_tab_text_entry;
    }
    if (label >= kNpcItemLabelBase && g_npc_ready.load(std::memory_order_acquire)) {
        uint32_t idx = label - kNpcItemLabelBase;
        if (idx < g_npc_hairs.size() && g_npc_hairs[idx].text_entry) {
            return g_npc_hairs[idx].text_entry;
        }
    }
    return reinterpret_cast<fn_TextLookup>(g_hk_text_lookup.tramp)(sel, label, check_only, unused);
}

static bool Detour_IsItemInShop(uint32_t itemKey, uint32_t inv1, uint32_t inv2, uint32_t subKey, uint32_t unk5) {
    for (const auto& a : g_addons) {
        if (itemKey == a.kit_hash) {
            static uint32_t seen_s = 0;
            if (seen_s != (itemKey ^ inv1)) {
                seen_s = itemKey ^ inv1;
                Log("IsItemInShop HIT for %s (0x%08X, inv1=0x%08X, inv2=0x%08X, sub=0x%08X) -> true",
                    a.name, itemKey, inv1, inv2, subKey);
            }
            return true;
        }
    }
    if (itemKey == kNpcCatNodeKey) {
        static bool seen_cat_shop = false;
        if (!seen_cat_shop) { seen_cat_shop = true; Log("IsItemInShop HIT for NPC tab (0x%08X) -> true", itemKey); }
        return true;
    }
    if (FindNpcHair(itemKey)) return true;
    return reinterpret_cast<fn_IsItemInShop>(g_hk_is_in_shop.tramp)(itemKey, inv1, inv2, subKey, unk5);
}

static ShopSpan* Detour_GetNodeItems(ShopSpan* out, uint32_t shopType, const uint8_t* path, uint32_t unk) {
    ShopSpan* res = reinterpret_cast<fn_GetNodeItems>(g_hk_get_node_items.tramp)(out, shopType, path, unk);
    if (out && (shopType == 0x50D3744Eu || shopType == 0x1546FB62u || out->count == 9 || out->count == 10)) {
        uint32_t leaf = 0;
        if (path) {
            uint32_t n = *reinterpret_cast<const uint32_t*>(path + 8);
            uint32_t stride = *reinterpret_cast<const uint32_t*>(path + 16);
            if (n > 0 && n <= 8 && stride <= 64) {
                leaf = *reinterpret_cast<const uint32_t*>(path + 0x28 + (n - 1) * stride);
            }
        }
        static uint32_t last_sig = 0;
        uint32_t sig = shopType ^ leaf ^ (out->count << 16);
        if (sig != last_sig) {
            last_sig = sig;
            Log("GetNodeItems: shop=0x%08X leaf=0x%08X -> count=%u", shopType, leaf, out->count);
        }
    }
    return res;
}

static ShopSpan* Detour_GetCatItems(ShopSpan* out, uint32_t shopType, uint32_t catKey) {
    ShopSpan* res = reinterpret_cast<fn_GetCatItems>(g_hk_get_cat_items.tramp)(out, shopType, catKey);
    if (out) {
        static uint32_t last_c = 0;
        uint32_t sig = shopType ^ catKey ^ (out->count << 16);
        if (sig != last_c) {
            last_c = sig;
            Log("GetCatItems: shop=0x%08X cat=0x%08X -> count=%u", shopType, catKey, out->count);
        }
    }
    return res;
}

static bool Detour_FilloutInfo(uint32_t key, void* outInfo, uint32_t flags) {
    bool ok = reinterpret_cast<fn_FilloutInfo>(g_hk_fillout_info.tramp)(key, outInfo, flags);
    for (const auto& a : g_addons) {
        if (key == a.kit_hash) {
            static uint32_t seen_fi = 0;
            if (seen_fi != key) {
                seen_fi = key;
                const uint32_t* w = reinterpret_cast<const uint32_t*>(outInfo);
                Log("FilloutItemInfo HIT %s (0x%08X) -> ok=%d out=[%08X %08X %08X %08X]",
                    a.name, key, int(ok), w ? w[0] : 0, w ? w[1] : 0, w ? w[2] : 0, w ? w[3] : 0);
            }
            return ok;
        }
    }
    static uint32_t logged_fi[16]{};
    static int logged_fi_n = 0;
    if (logged_fi_n < 16 && IsKnownHairItem(key)) {
        bool dup = false;
        for (int i = 0; i < logged_fi_n; ++i) if (logged_fi[i] == key) { dup = true; break; }
        if (!dup) {
            logged_fi[logged_fi_n++] = key;
            const uint32_t* w = reinterpret_cast<const uint32_t*>(outInfo);
            Log("FilloutItemInfo HAIR #%d: key=0x%08X ok=%d cat=0x%08X grp=0x%08X",
                logged_fi_n, key, int(ok), w ? w[2] : 0, w ? w[3] : 0);
        }
    }
    return ok;
}

static bool Detour_GetShopInv(uint32_t invKey, ShopInvOut* out) {
    bool ok = reinterpret_cast<fn_GetShopInv>(g_hk_get_shop_inv.tramp)(invKey, out);
    static uint32_t last_inv = 0;
    if (invKey != last_inv) {
        last_inv = invKey;
        Log("GetShopInv(cat+0x20): inv=0x%08X -> ok=%d count=%u", invKey, int(ok), (ok && out) ? out->count : 0);
    }
    return ok;
}

static bool Detour_GetShopInvOvr(uint32_t invKey, ShopInvOvrOut* out) {
    bool ok = reinterpret_cast<fn_GetShopInvOvr>(g_hk_get_shop_inv_ovr.tramp)(invKey, out);
    static uint32_t last_ovr = 0;
    if (invKey != last_ovr) {
        last_ovr = invKey;
        Log("GetShopInvOvr(cat+0x30): inv=0x%08X -> ok=%d inc=%u exc=%u",
            invKey, int(ok), (ok && out) ? out->inc_cnt : 0, (ok && out) ? out->exc_cnt : 0);
    }
    return ok;
}

static uint32_t Detour_UiDataLookup(uint32_t key, uint32_t fieldType, uint32_t idx) {
    uint32_t r = reinterpret_cast<fn_UiDataLookup>(g_hk_ui_data_lookup.tramp)(key, fieldType, idx);
    for (const auto& a : g_addons) {
        if (key == a.kit_hash) {
            static uint32_t seen_ui = 0;
            if (seen_ui != (key ^ fieldType)) {
                seen_ui = key ^ fieldType;
                Log("UiDataLookup HIT %s (0x%08X, type=0x%08X) -> 0x%08X", a.name, key, fieldType, r);
            }
            return r;
        }
    }
    static uint32_t logged_ui[16]{};
    static int logged_ui_n = 0;
    if (logged_ui_n < 16 && fieldType == 0x1E32A1BBu && IsKnownHairItem(key)) {
        bool dup = false;
        for (int i = 0; i < logged_ui_n; ++i) if (logged_ui[i] == key) { dup = true; break; }
        if (!dup) {
            logged_ui[logged_ui_n++] = key;
            Log("UiDataLookup VISIBLE HAIR #%d: key=0x%08X -> label=0x%08X", logged_ui_n, key, r);
        }
    }
    return r;
}

static bool Detour_IsUnlockedCtx(uint32_t itemKey, uint8_t flag) {
    for (const auto& a : g_addons) {
        if (itemKey == a.kit_hash) {
            bool r = reinterpret_cast<fn_IsUnlockedCtx>(g_hk_is_unlocked_ctx.tramp)(a.template_kit, flag);
            static uint32_t seen_uc = 0;
            if (seen_uc != (itemKey ^ (uint32_t(flag) << 1))) {
                seen_uc = itemKey ^ (uint32_t(flag) << 1);
                Log("IsItemUnlockedCtx(+0x4C18780) HIT %s (0x%08X -> tmpl 0x%08X, flag=%u) -> %d",
                    a.name, itemKey, a.template_kit, unsigned(flag), int(r));
            }
            return r;
        }
    }
    if (itemKey == kNpcCatNodeKey) {
        return reinterpret_cast<fn_IsUnlockedCtx>(g_hk_is_unlocked_ctx.tramp)(0x5DF17709u, flag);
    }
    if (const NpcHairRuntime* npc = FindNpcHair(itemKey)) {
        return reinterpret_cast<fn_IsUnlockedCtx>(g_hk_is_unlocked_ctx.tramp)(npc->template_kit, flag);
    }
    return reinterpret_cast<fn_IsUnlockedCtx>(g_hk_is_unlocked_ctx.tramp)(itemKey, flag);
}

static uint8_t* Detour_ModelData(uint64_t modelHash, uint8_t includeEmpty) {
    for (const auto& a : g_addons) {
        if (a.model_data_mem && ((a.orig_drawable_hash && modelHash == a.orig_drawable_hash) || modelHash == a.strands_hash[0])) {
            static uint64_t seen_md = 0;
            if (seen_md != modelHash) {
                seen_md = modelHash;
                Log("ModelData(+0x694620) HIT %s (model=0x%016llX -> AK Sharp strand0=0x%016llX)",
                    a.name, (unsigned long long)modelHash, (unsigned long long)a.strands_hash[0]);
            }
            return a.model_data_mem;
        }
    }
    uint8_t* r = reinterpret_cast<fn_ModelData>(g_hk_model_data.tramp)(modelHash, includeEmpty);
    if (r) {
        static uint64_t md_seen[10]{};
        static int md_seen_n = 0;
        if (md_seen_n < 10) {
            bool dup = false;
            for (int i = 0; i < md_seen_n; ++i) if (md_seen[i] == modelHash) { dup = true; break; }
            if (!dup) {
                uint8_t* mlist = *reinterpret_cast<uint8_t**>(r + 0x10);
                uint32_t hdr = mlist ? *reinterpret_cast<uint32_t*>(mlist) : 0;
                if (hdr >= 8u) {
                    md_seen[md_seen_n++] = modelHash;
                    uint64_t sh = *reinterpret_cast<uint64_t*>(mlist + (hdr & 7u) * 8u + 4u);
                    Log("ModelData LIVE #%d: model=0x%016llX hdr=0x%X strand0=0x%016llX",
                        md_seen_n, (unsigned long long)modelHash, hdr, (unsigned long long)sh);
                }
            }
        }
    }
    return r;
}

static void Detour_SecMotionSlot(uint32_t* outSlot, uint64_t strandHash) {
    // Redirect carrier's embedded stock strand hashes (LOD0..LOD3) -> AK Sharp's Store-88 registered .zsm hashes!
    for (const auto& a : g_addons) {
        for (int l = 0; l < 4; ++l) {
            if (a.orig_strand_hash[l] && strandHash == a.orig_strand_hash[l]) {
                reinterpret_cast<fn_SecMotionSlot>(g_hk_secmotion_slot.tramp)(outSlot, a.strands_hash[l]);
                static uint64_t seen_redir = 0;
                if (seen_redir != strandHash) {
                    seen_redir = strandHash;
                    Log("SecMotionFindSlot REDIRECT %s orig LOD%d (0x%016llX -> AK Sharp 0x%016llX) -> slot=0x%08X",
                        a.name, l, (unsigned long long)strandHash, (unsigned long long)a.strands_hash[l],
                        outSlot ? *outSlot : 0);
                }
                return;
            }
        }
    }
    reinterpret_cast<fn_SecMotionSlot>(g_hk_secmotion_slot.tramp)(outSlot, strandHash);
    for (const auto& a : g_addons) {
        for (int l = 0; l < 4; ++l) {
            if (strandHash == a.strands_hash[l]) {
                static uint64_t seen_sm[8]{};
                int idx = (&a == &g_addons[0] ? 0 : 4) + l;
                if (seen_sm[idx] != strandHash) {
                    seen_sm[idx] = strandHash;
                    Log("SecMotionFindSlot(+0x2B9FF20) HIT %s P0 LOD%d (0x%016llX) -> slot=0x%08X",
                        a.name, l, (unsigned long long)strandHash, outSlot ? *outSlot : 0);
                }
                return;
            }
            if (a.has_piece2 && strandHash == a.strands_hash2[l]) {
                static uint64_t seen_sm2[8]{};
                int idx = (&a == &g_addons[0] ? 0 : 4) + l;
                if (seen_sm2[idx] != strandHash) {
                    seen_sm2[idx] = strandHash;
                    Log("SecMotionFindSlot(+0x2B9FF20) HIT %s P1_SPIKES LOD%d (0x%016llX) -> slot=0x%08X",
                        a.name, l, (unsigned long long)strandHash, outSlot ? *outSlot : 0);
                }
                return;
            }
        }
    }
}

static bool Detour_ItemVisible(uint32_t itemKey, uint32_t unk) {
    for (const auto& a : g_addons) {
        if (itemKey == a.kit_hash) {
            bool r = reinterpret_cast<fn_UnlockQuery>(g_hk_item_visible.tramp)(a.template_kit, unk);
            static uint32_t seen_vis = 0;
            if (seen_vis != itemKey) {
                seen_vis = itemKey;
                Log("IsItemVisible(+0x20F4290) HIT %s (0x%08X -> tmpl 0x%08X) -> %d", a.name, itemKey, a.template_kit, int(r));
            }
            return r;
        }
    }
    if (itemKey == kNpcCatNodeKey) {
        bool r = reinterpret_cast<fn_UnlockQuery>(g_hk_item_visible.tramp)(0x5DF17709u, unk);
        static bool seen_cat_v = false;
        if (!seen_cat_v) { seen_cat_v = true; Log("IsItemVisible HIT NPC tab (0x4E504348 -> 0x5DF17709) -> %d", int(r)); }
        return r;
    }
    if (const NpcHairRuntime* npc = FindNpcHair(itemKey)) {
        return reinterpret_cast<fn_UnlockQuery>(g_hk_item_visible.tramp)(npc->template_kit, unk);
    }
    return reinterpret_cast<fn_UnlockQuery>(g_hk_item_visible.tramp)(itemKey, unk);
}

static bool Detour_ItemUnlocked(uint32_t itemKey, uint32_t unk) {
    for (const auto& a : g_addons) {
        if (itemKey == a.kit_hash) {
            bool r = reinterpret_cast<fn_UnlockQuery>(g_hk_item_unlocked.tramp)(a.template_kit, unk);
            static uint32_t seen_unl = 0;
            if (seen_unl != itemKey) {
                seen_unl = itemKey;
                Log("IsItemUnlocked(+0x44D2510) HIT %s (0x%08X -> tmpl 0x%08X) -> %d", a.name, itemKey, a.template_kit, int(r));
            }
            return r;
        }
    }
    if (itemKey == kNpcCatNodeKey) {
        return reinterpret_cast<fn_UnlockQuery>(g_hk_item_unlocked.tramp)(0x5DF17709u, unk);
    }
    if (const NpcHairRuntime* npc = FindNpcHair(itemKey)) {
        return reinterpret_cast<fn_UnlockQuery>(g_hk_item_unlocked.tramp)(npc->template_kit, unk);
    }
    return reinterpret_cast<fn_UnlockQuery>(g_hk_item_unlocked.tramp)(itemKey, unk);
}

static bool Detour_ItemEnabled(uint32_t itemKey, uint32_t unk) {
    for (const auto& a : g_addons) {
        if (itemKey == a.kit_hash) {
            bool r = reinterpret_cast<fn_UnlockQuery>(g_hk_item_enabled.tramp)(a.template_kit, unk);
            static uint32_t seen_ena = 0;
            if (seen_ena != itemKey) {
                seen_ena = itemKey;
                Log("IsItemEnabled(+0x1500390) HIT %s (0x%08X -> tmpl 0x%08X) -> %d", a.name, itemKey, a.template_kit, int(r));
            }
            return r;
        }
    }
    if (itemKey == kNpcCatNodeKey) {
        return reinterpret_cast<fn_UnlockQuery>(g_hk_item_enabled.tramp)(0x5DF17709u, unk);
    }
    if (const NpcHairRuntime* npc = FindNpcHair(itemKey)) {
        return reinterpret_cast<fn_UnlockQuery>(g_hk_item_enabled.tramp)(npc->template_kit, unk);
    }
    return reinterpret_cast<fn_UnlockQuery>(g_hk_item_enabled.tramp)(itemKey, unk);
}

static bool Detour_UnlockSetFlag(void* set, uint32_t id, uint8_t flags) {
    for (const auto& a : g_addons) {
        if (id == a.kit_hash) {
            return reinterpret_cast<fn_UnlockFlagTest>(g_hk_unlock_set_flag.tramp)(set, a.template_kit, flags);
        }
    }
    if (id == kNpcCatNodeKey) {
        return reinterpret_cast<fn_UnlockFlagTest>(g_hk_unlock_set_flag.tramp)(set, 0x5DF17709u, flags);
    }
    if (const NpcHairRuntime* npc = FindNpcHair(id)) {
        return reinterpret_cast<fn_UnlockFlagTest>(g_hk_unlock_set_flag.tramp)(set, npc->template_kit, flags);
    }
    return reinterpret_cast<fn_UnlockFlagTest>(g_hk_unlock_set_flag.tramp)(set, id, flags);
}

static void* Detour_AssetRegistry(uint32_t cap, void* table, uint64_t hash64) {
    for (auto& a : g_addons) {
        if (a.orig_drawable_hash && hash64 == a.strands_hash[0]) {
            void* orig = reinterpret_cast<fn_AssetRegistry>(g_hk_asset_registry.tramp)(cap, table, a.orig_drawable_hash);
            if (!orig) return nullptr;
            if (!a.asset_entry_mem) {
                uint8_t* copy = AllocPersistent(32);
                if (copy) {
                    std::memcpy(copy, orig, 32);
                    // Replace AR[0] (modelHash64 passed to ModelData) with AK Sharp's hash while keeping AR[1..3] (scalp .zdr streaming handle)!
                    *reinterpret_cast<uint64_t*>(copy + 0x00) = a.strands_hash[0];
                    a.asset_entry_mem = copy;
                    Log("AssetRegistry(+0x257FE90) CLONED %s: AR[0]=0x%016llX (was 0x%016llX) AR[3]=0x%016llX",
                        a.name, (unsigned long long)a.strands_hash[0], (unsigned long long)a.orig_drawable_hash,
                        (unsigned long long)(*reinterpret_cast<uint64_t*>(copy + 0x18)));
                }
            }
            return a.asset_entry_mem ? static_cast<void*>(a.asset_entry_mem) : orig;
        }
    }
    return reinterpret_cast<fn_AssetRegistry>(g_hk_asset_registry.tramp)(cap, table, hash64);
}

// ── Sorted Item Database Table Extension (all 15 verified tables) ────────────
struct IdTableSpec { uint32_t global_rva; size_t ptr_off; size_t cnt_off; size_t stride; const char* name; };
static constexpr IdTableSpec kTables[] = {
    { 0x0ABB9AA8u, 0x18,  0x20,  64,   "A.items" },
    { 0x0ABB9AA8u, 0x30,  0x38,  40,   "A.extras" },
    { 0x0ABB9AA8u, 0x48,  0x50,  40,   "A.table48" },
    { 0x0ABB9AA8u, 0x60,  0x68,  40,   "A.table60" },
    { 0x0ABB9AA8u, 0x78,  0x80,  72,   "A.table78" },
    { 0x0ABB9AA8u, 0x90,  0x98,  32,   "A.table90" },
    { 0x0ABB9AA8u, 0xA8,  0xB0,  32,   "A.tableA8" },
    { 0x0ABB9AA8u, 0xC0,  0xC8,  32,   "A.tableC0" },
    { 0x0ABB9AA8u, 0xF0,  0xF8,  24,   "A.tableF0" },
    { 0x0ABB75A0u, 0x20,  0x28,  32,   "B.table20" },
    { 0x0ABB75A0u, 0x58,  0x60,  0x68, "B.definitions" },
    { 0x0ABB75A0u, 0xC8,  0xD0,  12,   "B.tableC8" },
    { 0x0ABB75A0u, 0x110, 0x118, 48,   "B.ui_data" },
    { 0x0ABB81F8u, 0x18,  0x20,  112,  "C.table18" },
    { 0x0ABB81F8u, 0x48,  0x50,  24,   "C.table48" },
};

static const uint8_t* FindSorted(const uint8_t* arr, size_t n, size_t stride, uint32_t key) {
    size_t lo = 0, hi = n;
    while (lo < hi) {
        size_t mid = (lo + hi) / 2;
        uint32_t k = *reinterpret_cast<const uint32_t*>(arr + mid * stride);
        if (k == key) return arr + mid * stride;
        if (k < key) lo = mid + 1; else hi = mid;
    }
    return nullptr;
}

// Find a node in the shop tree by key
static uint8_t* FindNodeRecursive(uint8_t* node, uint32_t target_node_key, int depth) {
    if (!node || depth > 10) return nullptr;
    if (*reinterpret_cast<uint32_t*>(node + 0x00) == target_node_key) return node;
    uint8_t** children = *reinterpret_cast<uint8_t***>(node + 0x18);
    uint16_t  ccount   = *reinterpret_cast<uint16_t*>(node + 0x20);
    if (children && ccount > 0 && ccount < 512) {
        for (uint16_t i = 0; i < ccount; ++i) {
            if (uint8_t* hit = FindNodeRecursive(children[i], target_node_key, depth + 1)) return hit;
        }
    }
    return nullptr;
}

// Find the parent node whose children[] directly contains target_node_key
static uint8_t* FindParentOfNode(uint8_t* node, uint32_t target_node_key, int depth) {
    if (!node || depth > 10) return nullptr;
    uint8_t** children = *reinterpret_cast<uint8_t***>(node + 0x18);
    uint16_t  ccount   = *reinterpret_cast<uint16_t*>(node + 0x20);
    if (children && ccount > 0 && ccount < 512) {
        for (uint16_t i = 0; i < ccount; ++i) {
            if (children[i] && *reinterpret_cast<uint32_t*>(children[i] + 0x00) == target_node_key) {
                return node;
            }
        }
        for (uint16_t i = 0; i < ccount; ++i) {
            if (uint8_t* hit = FindParentOfNode(children[i], target_node_key, depth + 1)) return hit;
        }
    }
    return nullptr;
}

// Probe a KitRecord (+ its parent chain) to check if any component's drawable has a ModelData strand entry
static bool ProbeKitForStrand(uint32_t kit_hash, uint64_t* out_drw, uint64_t* out_strand, bool verbose) {
    auto fnKit = g_hk_kit_lookup.active
        ? reinterpret_cast<fn_KitLookup>(g_hk_kit_lookup.tramp)
        : reinterpret_cast<fn_KitLookup>(g_base + 0x00065FB0u);
    auto fnMD = g_hk_model_data.active
        ? reinterpret_cast<fn_ModelData>(g_hk_model_data.tramp)
        : reinterpret_cast<fn_ModelData>(g_base + 0x00694620u);
    auto fnAR = g_hk_asset_registry.active
        ? reinterpret_cast<fn_AssetRegistry>(g_hk_asset_registry.tramp)
        : reinterpret_cast<fn_AssetRegistry>(g_base + 0x0257FE90u);
    uint8_t* ar_obj = *reinterpret_cast<uint8_t**>(g_base + 0x09DC62C8u);

    uint32_t cur_h = kit_hash;
    for (int d = 0; d < 12 && cur_h; ++d) {
        uint8_t* rec = fnKit(0, cur_h);
        if (!rec) break;
        int32_t  ccnt = *reinterpret_cast<int32_t*>(rec + 0x0C);
        uint8_t* carr = *reinterpret_cast<uint8_t**>(rec + 0x10);
        if (carr && ccnt > 0 && ccnt <= 64) {
            for (int32_t ci = 0; ci < ccnt; ++ci) {
                const uint8_t* c = carr + ci * 0xB8;
                uint64_t drw = *reinterpret_cast<const uint64_t*>(c + 0x08); // Asset.Drawable (+0x08)
                uint8_t* md  = drw ? fnMD(drw, 1) : nullptr;
                uint64_t sh  = 0;
                if (md) {
                    uint8_t* ml = *reinterpret_cast<uint8_t**>(md + 0x10);
                    if (ml && *reinterpret_cast<uint32_t*>(ml) >= 8u) {
                        uint32_t hdr = *reinterpret_cast<uint32_t*>(ml);
                        sh = *reinterpret_cast<uint64_t*>(ml + (hdr & 7u) * 8u + 4u);
                    }
                }
                if (verbose) {
                    uint64_t ar0 = 0, ar1 = 0, ar2 = 0, ar3 = 0;
                    if (ar_obj && drw) {
                        uint32_t cap = *reinterpret_cast<uint32_t*>(ar_obj);
                        void*    tbl = *reinterpret_cast<void**>(ar_obj + 8);
                        uint64_t* e  = reinterpret_cast<uint64_t*>(fnAR(cap, tbl, drw));
                        if (e) { ar0 = e[0]; ar1 = e[1]; ar2 = e[2]; ar3 = e[3]; }
                    }
                    Log("  Probe kit=0x%08X (hop %d->0x%08X) c[%d]: slot=0x%08X drw=0x%016llX hasMD=%d sh=0x%016llX AR=[%016llX %016llX %016llX %016llX]",
                        kit_hash, d, cur_h, ci, *reinterpret_cast<const uint32_t*>(c),
                        (unsigned long long)drw, md ? 1 : 0, (unsigned long long)sh,
                        (unsigned long long)ar0, (unsigned long long)ar1, (unsigned long long)ar2, (unsigned long long)ar3);
                }
                if (md && sh) {
                    if (out_drw) *out_drw = drw;
                    if (out_strand) *out_strand = sh;
                    return true;
                }
            }
        }
        uint32_t par = *reinterpret_cast<uint32_t*>(rec + 0x04);
        if (par == 0 || par == cur_h) break;
        cur_h = par;
    }
    return false;
}

// Discover real purchasable Standard haircut template keys directly from the live Barbershop tree!
static bool DiscoverTemplatesFromShopTree() {
    uint8_t* cat = *reinterpret_cast<uint8_t**>(g_base + 0x0ABB8E50u);
    if (!cat) return false;
    uint8_t* shops = *reinterpret_cast<uint8_t**>(cat + 0x10);
    uint16_t scnt  = *reinterpret_cast<uint16_t*>(cat + 0x18);
    if (!shops || scnt == 0 || scnt > 256) return false;

    static bool logged_once = false;
    if (!logged_once) {
        logged_once = true;
        Log("Shop tree ready: cat=0x%llX shops=0x%llX scnt=%u", (unsigned long long)cat, (unsigned long long)shops, scnt);
        // Diagnostic probe on known Jason Spiky master kit 0x39C62993 & asset_guid 0x3AC7A7F57ECEAC07
        auto fnMD = g_hk_model_data.active
            ? reinterpret_cast<fn_ModelData>(g_hk_model_data.tramp)
            : reinterpret_cast<fn_ModelData>(g_base + 0x00694620u);
        uint8_t* sp_md = fnMD(0x3AC7A7F57ECEAC07ULL, 1);
        uint64_t sp_sh = 0;
        if (sp_md) {
            uint8_t* ml = *reinterpret_cast<uint8_t**>(sp_md + 0x10);
            if (ml && *reinterpret_cast<uint32_t*>(ml) >= 8u) {
                uint32_t hdr = *reinterpret_cast<uint32_t*>(ml);
                sp_sh = *reinterpret_cast<uint64_t*>(ml + (hdr & 7u) * 8u + 4u);
            }
        }
        Log("Known Jason Spiky Probe: ModelData(0x3AC7A7F57ECEAC07,1)=%d strand0=0x%016llX",
            sp_md ? 1 : 0, (unsigned long long)sp_sh);
        ProbeKitForStrand(0x39C62993u, nullptr, nullptr, true);
    }

    int found = 0;
    for (auto& a : g_addons) {
        for (uint16_t i = 0; i < scnt; ++i) {
            uint8_t* st = shops + i * 40;
            if (*reinterpret_cast<uint32_t*>(st + 0x00) != a.shop_type) continue;
            uint8_t** roots = *reinterpret_cast<uint8_t***>(st + 0x08);
            uint16_t  rcnt  = *reinterpret_cast<uint16_t*>(st + 0x10);
            if (!roots || rcnt == 0 || rcnt > 256) continue;
            for (uint16_t r = 0; r < rcnt; ++r) {
                uint8_t* std_node = FindNodeRecursive(roots[r], 0x5DF17709u, 0);
                uint8_t* node = FindNodeRecursive(roots[r], a.category_node, 0);
                if (!node) continue;
                uint8_t* items = *reinterpret_cast<uint8_t**>(node + 0x28);
                uint16_t count = *reinterpret_cast<uint16_t*>(node + 0x30);
                if (items && count > 0) {
                    // Record ALL stock hair items in 0x1EEA4FDB for live diagnostic hooks
                    for (uint16_t k = 0; k < count; ++k) {
                        uint32_t key = *reinterpret_cast<uint32_t*>(items + k * 24);
                        if (key && key != a.kit_hash && !IsKnownHairItem(key)) g_hair_item_keys.push_back(key);
                    }
                    // Probe the Standard Hairstyles node (0x5DF17709) first to pick a proven-visible STRAND template
                    // AND collect all Standard drawable hashes so our carrier kit doesn't collide with any stock Standard haircut!
                    uint32_t chosen = 0;
                    std::vector<uint64_t> std_drws;
                    if (std_node) {
                        uint8_t* sitems = *reinterpret_cast<uint8_t**>(std_node + 0x28);
                        uint16_t scount = *reinterpret_cast<uint16_t*>(std_node + 0x30);
                        if (sitems && scount > 0) {
                            for (uint16_t k = 0; k < scount; ++k) {
                                uint32_t skey = *reinterpret_cast<uint32_t*>(sitems + k * 24);
                                if (skey == 0 || skey == a.kit_hash) continue;
                                uint64_t drw = 0, sh = 0;
                                if (ProbeKitForStrand(skey, &drw, &sh, k == 0)) {
                                    std_drws.push_back(drw);
                                    if (!chosen) {
                                        chosen = skey;
                                        Log("Found STRAND template in 0x5DF17709 for %s: 0x%08X (drw=0x%016llX strand=0x%016llX)",
                                            a.name, skey, (unsigned long long)drw, (unsigned long long)sh);
                                    }
                                }
                            }
                        }
                    }
                    // Pick an unused strand carrier kit from 0x1EEA4FDB (not in Standard 0x5DF17709) so stock haircuts stay 100% intact!
                    bool carrier_picked = false;
                    for (uint16_t k = 0; k < count; ++k) {
                        uint32_t ckey = *reinterpret_cast<uint32_t*>(items + k * 24);
                        if (ckey == 0 || ckey == a.kit_hash) continue;
                        uint64_t cdrw = 0, csh = 0;
                        if (ProbeKitForStrand(ckey, &cdrw, &csh, false)) {
                            bool used_in_std = false;
                            for (uint64_t sd : std_drws) if (sd == cdrw) { used_in_std = true; break; }
                            if (!used_in_std) {
                                a.carrier_kit_hash   = ckey;
                                a.orig_drawable_hash = cdrw;
                                carrier_picked = true;
                                Log("Selected unused carrier kit for %s: kit=0x%08X drw=0x%016llX (origStrand=0x%016llX)",
                                    a.name, ckey, (unsigned long long)cdrw, (unsigned long long)csh);
                                break;
                            }
                        }
                    }
                    if (!carrier_picked && a.carrier_kit_hash) {
                        uint64_t cdrw = 0, csh = 0;
                        if (ProbeKitForStrand(a.carrier_kit_hash, &cdrw, &csh, false)) {
                            a.orig_drawable_hash = cdrw;
                            Log("Using fallback carrier kit for %s: kit=0x%08X drw=0x%016llX (origStrand=0x%016llX)",
                                a.name, a.carrier_kit_hash, (unsigned long long)cdrw, (unsigned long long)csh);
                        }
                    }
                    // Pre-build a.model_data_mem AND capture carrier's original stock strand LOD0..LOD3 hashes for SecMotionFindSlot redirect!
                    if (a.orig_drawable_hash && a.model_data_mem) {
                        auto fnMD = g_hk_model_data.active
                            ? reinterpret_cast<fn_ModelData>(g_hk_model_data.tramp)
                            : reinterpret_cast<fn_ModelData>(g_base + 0x00694620u);
                        auto fnSL = g_hk_strand_lods.active
                            ? reinterpret_cast<fn_StrandLods>(g_hk_strand_lods.tramp)
                            : reinterpret_cast<fn_StrandLods>(g_base + 0x02BD1980u);
                        if (uint8_t* md_orig = fnMD(a.orig_drawable_hash, 1)) {
                            std::memcpy(a.model_data_mem, md_orig, 24);
                            uint8_t* mlist = *reinterpret_cast<uint8_t**>(md_orig + 0x10);
                            if (mlist) {
                                uint32_t hdr = *reinterpret_cast<uint32_t*>(mlist);
                                if (hdr >= 8u) {
                                    uint64_t sh0 = *reinterpret_cast<uint64_t*>(mlist + (hdr & 7u) * 8u + 4u);
                                    a.orig_strand_hash[0] = sh0;
                                    StrandLodList sl{};
                                    fnSL(&sl, sh0);
                                    for (uint32_t li = 0; li < sl.count && li < 3 && sl.items; ++li) {
                                        a.orig_strand_hash[li + 1] = sl.items[li];
                                    }
                                    Log("  Carrier %s orig strands: hdr=0x%X lod0=0x%016llX lod1=0x%016llX lod2=0x%016llX lod3=0x%016llX",
                                        a.name, hdr,
                                        (unsigned long long)a.orig_strand_hash[0],
                                        (unsigned long long)a.orig_strand_hash[1],
                                        (unsigned long long)a.orig_strand_hash[2],
                                        (unsigned long long)a.orig_strand_hash[3]);
                                }
                            }
                            uint8_t* list = a.model_data_mem + 24;
                            if (a.has_piece2) {
                                *reinterpret_cast<uint32_t*>(list + 0)  = 16u; // 2 strand pieces (P0 spikes + P1 inner base)
                                *reinterpret_cast<uint64_t*>(list + 4)  = a.strands_hash[0];
                                *reinterpret_cast<uint64_t*>(list + 12) = a.strands_hash2[0];
                            } else {
                                *reinterpret_cast<uint32_t*>(list + 0)  = 8u;
                                *reinterpret_cast<uint64_t*>(list + 4)  = a.strands_hash[0];
                            }
                            *reinterpret_cast<uint8_t**>(a.model_data_mem + 0x10) = list;
                        }
                    }
                    // No DAZ hair installed for this slot -> never hijack the carrier stock haircut (NPC-only mode).
                    if (!a.strands_loaded) {
                        a.orig_drawable_hash = 0;
                        a.carrier_kit_hash   = 0;
                        for (int ol = 0; ol < 4; ++ol) a.orig_strand_hash[ol] = 0;
                    }
                    // Fallback: check pinned template_kit in 0x1EEA4FDB
                    for (uint16_t k = 0; k < count && !chosen; ++k) {
                        if (*reinterpret_cast<uint32_t*>(items + k * 24) == a.template_kit) {
                            chosen = a.template_kit;
                            break;
                        }
                    }
                    // Score every stock item in 0x1EEA4FDB: MASSIVE priority (+1000) if present in THIS shop_type's cat+0x20!
                    uint8_t* inv20 = *reinterpret_cast<uint8_t**>(cat + 0x20);
                    uint16_t cnt20 = *reinterpret_cast<uint16_t*>(cat + 0x28);
                    uint8_t* inv30 = *reinterpret_cast<uint8_t**>(cat + 0x30);
                    uint16_t cnt30 = *reinterpret_cast<uint16_t*>(cat + 0x38);
                    int best_score = -1;
                    int in_own_shop = 0;
                    for (uint16_t k = 0; k < count && !chosen; ++k) {
                        uint32_t key = *reinterpret_cast<uint32_t*>(items + k * 24);
                        if (key == 0 || key == a.kit_hash) continue;
                        int score = 0;
                        if (inv20 && cnt20 < 4096) {
                            for (uint16_t ii = 0; ii < cnt20; ++ii) {
                                uint32_t ikey = *reinterpret_cast<uint32_t*>(inv20 + ii * 24);
                                uint8_t* ps   = *reinterpret_cast<uint8_t**>(inv20 + ii * 24 + 8);
                                uint16_t pc   = *reinterpret_cast<uint16_t*>(inv20 + ii * 24 + 16);
                                if (!ps || pc > 8192) continue;
                                for (uint16_t p = 0; p < pc; ++p) {
                                    if (*reinterpret_cast<uint32_t*>(ps + p * 8) == key) {
                                        if (ikey == a.shop_type) { score += 1000; in_own_shop++; }
                                        else score += 10;
                                        break;
                                    }
                                }
                            }
                        }
                        if (inv30 && cnt30 < 4096) {
                            for (uint16_t ii = 0; ii < cnt30; ++ii) {
                                uint8_t* ps = *reinterpret_cast<uint8_t**>(inv30 + ii * 40 + 8);
                                uint16_t pc = *reinterpret_cast<uint16_t*>(inv30 + ii * 40 + 16);
                                if (!ps || pc > 8192) continue;
                                for (uint16_t p = 0; p < pc; ++p) {
                                    if (*reinterpret_cast<uint32_t*>(ps + p * 8) == key) { score += 1; break; }
                                }
                            }
                        }
                        if (score > best_score) {
                            best_score = score;
                            chosen = key;
                        }
                    }
                    if (chosen) {
                        a.template_kit = chosen;
                        Log("Discovered Story Barbershop template for %s: 0x%08X (score=%d, own_shop_matches=%d, node 0x%08X has %u items)",
                            a.name, chosen, best_score, in_own_shop, a.category_node, count);
                        found++;
                    }
                    break;
                }
            }
        }
    }
    if (found == 0) return false;

    // Validate & register ALL native NPC mr1 (Jason) + fr1 (Lucia) hairstyles against live ModelData + AssetRegistry!
    if (!g_npc_ready.load(std::memory_order_acquire)) {
        uint8_t* ar_obj = *reinterpret_cast<uint8_t**>(g_base + 0x09DC62C8u);
        if (!ar_obj) return false; // Wait a tick until AssetRegistry is ready

        uint32_t ar_cap = *reinterpret_cast<uint32_t*>(ar_obj);
        void*    ar_tbl = *reinterpret_cast<void**>(ar_obj + 8);
        auto fnMD = g_hk_model_data.active
            ? reinterpret_cast<fn_ModelData>(g_hk_model_data.tramp)
            : reinterpret_cast<fn_ModelData>(g_base + 0x00694620u);
        auto fnAR = g_hk_asset_registry.active
            ? reinterpret_cast<fn_AssetRegistry>(g_hk_asset_registry.tramp)
            : reinterpret_cast<fn_AssetRegistry>(g_base + 0x0257FE90u);

        // Exclude stock Barbershop drawables AND AK Sharp's carrier drawables so nothing collides or duplicates!
        std::vector<uint64_t> excluded_drws;
        excluded_drws.reserve(g_hair_item_keys.size() + 4);
        for (const auto& a : g_addons) {
            if (a.orig_drawable_hash) excluded_drws.push_back(a.orig_drawable_hash);
        }
        for (uint32_t stock_kit : g_hair_item_keys) {
            uint64_t drw = 0;
            if (ProbeKitForStrand(stock_kit, &drw, nullptr, false) && drw) {
                excluded_drws.push_back(drw);
            }
        }
        std::sort(excluded_drws.begin(), excluded_drws.end());
        excluded_drws.erase(std::unique(excluded_drws.begin(), excluded_drws.end()), excluded_drws.end());

        g_npc_hairs.clear();
        g_npc_hairs.reserve(kNpcHairDefCount);
        g_npc_by_kit.clear();
        g_npc_by_kit.reserve(kNpcHairDefCount);

        int j_ok = 0, j_skip_dup = 0, j_skip_md = 0, j_skip_ar = 0;
        int l_ok = 0, l_skip_dup = 0, l_skip_md = 0, l_skip_ar = 0;
        for (size_t i = 0; i < kNpcHairDefCount; ++i) {
            const NpcHairDef& d = kNpcHairDefs[i];
            const bool is_jason = (d.shop_type == 0x50D3744Eu);
            if (std::binary_search(excluded_drws.begin(), excluded_drws.end(), d.drawable_hash)) {
                if (is_jason) j_skip_dup++; else l_skip_dup++;
                continue;
            }
            uint8_t* md = fnMD(d.drawable_hash, 1);
            if (!md) {
                if (is_jason) j_skip_md++; else l_skip_md++;
                continue;
            }
            if (!fnAR(ar_cap, ar_tbl, d.drawable_hash)) {
                if (is_jason) j_skip_ar++; else l_skip_ar++;
                continue;
            }
            uint32_t idx = static_cast<uint32_t>(g_npc_hairs.size());
            NpcHairRuntime rt{};
            rt.kit_hash       = d.kit_hash;
            rt.shop_type      = d.shop_type;
            rt.template_kit   = is_jason ? g_addons[0].template_kit : g_addons[1].template_kit;
            rt.label_hash     = kNpcItemLabelBase + idx;
            rt.drawable_hash  = d.drawable_hash;
            rt.display_name   = d.display_name;
            rt.text_entry     = AllocTextEntry(d.display_name);
            rt.kit_record_mem = nullptr;
            g_npc_hairs.push_back(rt);
            g_npc_by_kit.push_back({ d.kit_hash, idx });
            if (is_jason) j_ok++; else l_ok++;
        }
        std::sort(g_npc_by_kit.begin(), g_npc_by_kit.end(), [](const NpcKitIndex& x, const NpcKitIndex& y) {
            return x.kit_hash < y.kit_hash;
        });
        g_npc_ready.store(true, std::memory_order_release);
        Log("Validated NPC Hairstyles: Jason(mr1)=%d (skip dup=%d noMD=%d noAR=%d), Lucia(fr1)=%d (skip dup=%d noMD=%d noAR=%d), total=%zu",
            j_ok, j_skip_dup, j_skip_md, j_skip_ar,
            l_ok, l_skip_dup, l_skip_md, l_skip_ar,
            g_npc_hairs.size());
    }
    return true;
}

static bool ExtendItemTablesOnce() {
    uint8_t* objA = *reinterpret_cast<uint8_t**>(g_base + 0x0ABB9AA8u);
    uint8_t* objB = *reinterpret_cast<uint8_t**>(g_base + 0x0ABB75A0u);
    if (!objA || !objB) return false;
    uint16_t cntB = *reinterpret_cast<uint16_t*>(objB + 0x60);
    if (cntB < 1000) return false;

    static bool logged_db = false;
    if (!logged_db) {
        logged_db = true;
        Log("IDB ready: objA=0x%llX objB=0x%llX B.defs=%u", (unsigned long long)objA, (unsigned long long)objB, cntB);
    }

    // Build unified list of all custom items (AK Sharp + all validated NPC hairs) to clone into each IDB table in 1 pass
    struct CloneItemSpec {
        uint32_t kit_hash;
        uint32_t template_kit;
        uint32_t label_hash;
    };
    std::vector<CloneItemSpec> specs;
    specs.reserve(3 + g_npc_hairs.size());
    for (const auto& a : g_addons) {
        // Optional bundled DAZ hair (AK Sharp): only register it when its strand files are actually installed.
        if (!a.strands_loaded) continue;
        specs.push_back({ a.kit_hash, a.template_kit, a.label_hash });
    }
    // Clone category 0x5DF17709 ("Signature") -> 0x4E504348 ("NPC") in any IDB table that holds categories (e.g. B.tableC8, B.ui_data)!
    specs.push_back({ kNpcCatNodeKey, 0x5DF17709u, kNpcCatLabelHash });
    if (g_npc_ready.load(std::memory_order_acquire)) {
        for (const auto& n : g_npc_hairs) {
            specs.push_back({ n.kit_hash, n.template_kit, n.label_hash });
        }
    }

    int extended = 0;
    int already_present = 0;
    for (const auto& tb : kTables) {
        uint8_t* obj = *reinterpret_cast<uint8_t**>(g_base + tb.global_rva);
        if (!obj) continue;
        const uint8_t* old_arr = *reinterpret_cast<const uint8_t**>(obj + tb.ptr_off);
        uint16_t old_cnt = *reinterpret_cast<uint16_t*>(obj + tb.cnt_off);
        if (!old_arr || old_cnt == 0) continue;

        // Pre-resolve Jason, Lucia & Category 0x5DF17709 template rows once per table
        const uint8_t* tmpl_j   = FindSorted(old_arr, old_cnt, tb.stride, g_addons[0].template_kit);
        const uint8_t* tmpl_l   = FindSorted(old_arr, old_cnt, tb.stride, g_addons[1].template_kit);
        const uint8_t* tmpl_cat = FindSorted(old_arr, old_cnt, tb.stride, 0x5DF17709u);
        if (tmpl_cat) {
            Log("  %s: FOUND category template 0x5DF17709 (cnt=%u) -> cloning to 0x4E504348 (NPC)!", tb.name, old_cnt);
        }
        if (!tmpl_j && !tmpl_l && !tmpl_cat) {
            Log("  %s: neither template (0x%08X / 0x%08X / 0x5DF17709) found (cnt=%u)",
                tb.name, g_addons[0].template_kit, g_addons[1].template_kit, old_cnt);
            continue;
        }

        // Collect all keys we will insert/replace in this table
        std::vector<const CloneItemSpec*> active_specs;
        active_specs.reserve(specs.size());
        std::vector<uint32_t> replace_keys;
        replace_keys.reserve(specs.size());
        for (const auto& sp : specs) {
            const uint8_t* tmpl = (sp.template_kit == g_addons[0].template_kit) ? tmpl_j :
                                  (sp.template_kit == g_addons[1].template_kit) ? tmpl_l :
                                  (sp.template_kit == 0x5DF17709u)              ? tmpl_cat :
                                  FindSorted(old_arr, old_cnt, tb.stride, sp.template_kit);
            if (!tmpl) continue;
            active_specs.push_back(&sp);
            replace_keys.push_back(sp.kit_hash);
        }
        if (active_specs.empty()) continue;
        std::sort(replace_keys.begin(), replace_keys.end());

        // Count kept original rows & enforce uint16_t table limit (<= 65000)
        size_t kept_old = 0;
        for (uint16_t i = 0; i < old_cnt; ++i) {
            uint32_t k = *reinterpret_cast<const uint32_t*>(old_arr + i * tb.stride);
            if (!std::binary_search(replace_keys.begin(), replace_keys.end(), k)) kept_old++;
        }
        size_t max_add = (kept_old < 65000u) ? (65000u - kept_old) : 0u;
        size_t add_cnt = std::min(active_specs.size(), max_add);
        if (add_cnt == 0) {
            Log("  WARNING: %s full (kept=%zu), skipping extension", tb.name, kept_old);
            continue;
        }
        if (add_cnt < active_specs.size()) {
            Log("  WARNING: %s capped at 65000 rows (adding %zu of %zu)", tb.name, add_cnt, active_specs.size());
        }

        size_t total_cnt = kept_old + add_cnt;
        std::vector<uint8_t> flat;
        flat.resize(total_cnt * tb.stride);
        size_t dst_idx = 0;

        // Copy all non-replaced stock rows
        for (uint16_t i = 0; i < old_cnt; ++i) {
            const uint8_t* src = old_arr + i * tb.stride;
            uint32_t k = *reinterpret_cast<const uint32_t*>(src);
            if (!std::binary_search(replace_keys.begin(), replace_keys.end(), k)) {
                std::memcpy(flat.data() + dst_idx * tb.stride, src, tb.stride);
                dst_idx++;
            }
        }

        // Clone & patch all custom + NPC rows
        const bool is_ui_data = (tb.stride == 48 && tb.ptr_off == 0x110);
        for (size_t si = 0; si < add_cnt; ++si) {
            const CloneItemSpec* sp = active_specs[si];
            const uint8_t* tmpl = (sp->template_kit == g_addons[0].template_kit) ? tmpl_j :
                                  (sp->template_kit == g_addons[1].template_kit) ? tmpl_l :
                                  (sp->template_kit == 0x5DF17709u)              ? tmpl_cat :
                                  FindSorted(old_arr, old_cnt, tb.stride, sp->template_kit);
            uint8_t* rec = flat.data() + dst_idx * tb.stride;
            std::memcpy(rec, tmpl, tb.stride);
            for (size_t off = 0; off + 4 <= tb.stride; off += 4) {
                uint32_t* w = reinterpret_cast<uint32_t*>(rec + off);
                if (*w == sp->template_kit) *w = sp->kit_hash;
            }
            // For B.ui_data (48-byte entry), patch the display name label (0x73186832 & 0x1E32A1BB) to our custom label!
            if (is_ui_data) {
                uint8_t* labels = *reinterpret_cast<uint8_t**>(rec + 0x10);
                uint16_t lcnt   = *reinterpret_cast<uint16_t*>(rec + 0x18);
                if (labels && lcnt > 0 && lcnt < 32) {
                    uint8_t* lcopy = AllocPersistent(lcnt * 24 + 16);
                    if (lcopy) {
                        std::memcpy(lcopy, labels, lcnt * 24);
                        uint32_t* val_slot = reinterpret_cast<uint32_t*>(lcopy + lcnt * 24);
                        *val_slot = sp->label_hash;
                        for (uint16_t li = 0; li < lcnt; ++li) {
                            uint32_t ltype = *reinterpret_cast<uint32_t*>(lcopy + li * 24);
                            if (ltype == 0x73186832u || ltype == 0x1E32A1BBu) {
                                *reinterpret_cast<uint32_t**>(lcopy + li * 24 + 8) = val_slot;
                                *reinterpret_cast<uint16_t*>(lcopy + li * 24 + 16) = 1;
                                *reinterpret_cast<uint16_t*>(lcopy + li * 24 + 18) = 1;
                            }
                        }
                        *reinterpret_cast<uint8_t**>(rec + 0x10) = lcopy;
                    }
                }
            }
            dst_idx++;
        }

        // Sort row indices by leading uint32_t key and scatter into persistent table
        std::vector<uint32_t> order(total_cnt);
        for (size_t i = 0; i < total_cnt; ++i) order[i] = static_cast<uint32_t>(i);
        const uint8_t* flat_ptr = flat.data();
        const size_t stride = tb.stride;
        std::sort(order.begin(), order.end(), [flat_ptr, stride](uint32_t a, uint32_t b) {
            return *reinterpret_cast<const uint32_t*>(flat_ptr + size_t(a) * stride)
                 < *reinterpret_cast<const uint32_t*>(flat_ptr + size_t(b) * stride);
        });

        uint8_t* new_arr = AllocPersistent(total_cnt * tb.stride);
        if (!new_arr) continue;
        for (size_t i = 0; i < total_cnt; ++i) {
            std::memcpy(new_arr + i * tb.stride, flat_ptr + size_t(order[i]) * tb.stride, tb.stride);
        }
        *reinterpret_cast<uint8_t**>(obj + tb.ptr_off) = new_arr;
        MemoryBarrier();
        *reinterpret_cast<uint16_t*>(obj + tb.cnt_off) = static_cast<uint16_t>(total_cnt);
        Log("Extended %s: %u -> %zu entries (+%zu custom/NPC)", tb.name, old_cnt, total_cnt, add_cnt);
        extended++;
    }
    return (extended > 0) || (already_present >= 4);
}

// ── Inject Into Barbershop Category in Shop Tree ─────────────────────────────
static bool InjectNodeRecursive(uint8_t* node, uint32_t target_node_key, uint32_t new_kit_key, uint32_t tmpl_key, int depth) {
    if (!node || depth > 8) return false;
    uint32_t key = *reinterpret_cast<uint32_t*>(node + 0x00);
    if (key == target_node_key) {
        uint8_t* items = *reinterpret_cast<uint8_t**>(node + 0x28);
        uint16_t count = *reinterpret_cast<uint16_t*>(node + 0x30);
        if (!items || count == 0) return false;

        // Find template record in this node (fallback to items[0])
        const uint8_t* src_rec = items;
        for (uint16_t i = 0; i < count; ++i) {
            if (*reinterpret_cast<uint32_t*>(items + i * 24) == tmpl_key) {
                src_rec = items + i * 24;
                break;
            }
        }
        if (target_node_key == 0x1EEA4FDBu) {
            const uint32_t* w = reinterpret_cast<const uint32_t*>(src_rec);
            Log("  node 0x1EEA4FDB tmpl raw: %08X %08X %08X %08X %08X %08X (cnt=%u)",
                w[0], w[1], w[2], w[3], w[4], w[5], count);
        }
        // If already present, update its 24-byte metadata in-place from src_rec!
        for (uint16_t i = 0; i < count; ++i) {
            if (*reinterpret_cast<uint32_t*>(items + i * 24) == new_kit_key) {
                std::memcpy(items + i * 24 + 4, src_rec + 4, 20);
                return true;
            }
        }
        uint8_t* new_items = AllocPersistent((count + 1) * 24);
        if (!new_items) return false;
        // Put our new hairstyle at index 0 (right at the top!) followed by all stock entries
        std::memcpy(new_items, src_rec, 24);
        *reinterpret_cast<uint32_t*>(new_items) = new_kit_key;
        std::memcpy(new_items + 24, items, count * 24);
        *reinterpret_cast<uint8_t**>(node + 0x28) = new_items;
        MemoryBarrier();
        *reinterpret_cast<uint16_t*>(node + 0x30) = static_cast<uint16_t>(count + 1);
        Log("Injected 0x%08X at index 0 of Barbershop node 0x%08X (%u -> %u items)", new_kit_key, target_node_key, count, count + 1);
        return true;
    }
    uint8_t** children = *reinterpret_cast<uint8_t***>(node + 0x18);
    uint16_t  ccount   = *reinterpret_cast<uint16_t*>(node + 0x20);
    if (children && ccount > 0 && ccount < 512) {
        for (uint16_t i = 0; i < ccount; ++i) {
            if (InjectNodeRecursive(children[i], target_node_key, new_kit_key, tmpl_key, depth + 1)) return true;
        }
    }
    return false;
}

static void DumpShopTree(uint8_t* node, int depth, uint32_t shop_type) {
    if (!node || depth > 5) return;
    uint32_t key = *reinterpret_cast<uint32_t*>(node + 0x00);
    uint16_t cc  = *reinterpret_cast<uint16_t*>(node + 0x20);
    uint16_t ic  = *reinterpret_cast<uint16_t*>(node + 0x30);
    if (ic > 0 || depth <= 2) {
        Log("  shop 0x%08X d=%d node=0x%08X children=%u items=%u", shop_type, depth, key, cc, ic);
    }
    uint8_t** children = *reinterpret_cast<uint8_t***>(node + 0x18);
    if (children && cc > 0 && cc < 256) {
        for (uint16_t i = 0; i < cc; ++i) DumpShopTree(children[i], depth + 1, shop_type);
    }
}

static void InjectBarbershopNpcCategory(uint8_t* shops, uint16_t scnt) {
    if (!g_npc_ready.load(std::memory_order_acquire) || g_npc_hairs.empty()) return;

    for (int ai = 0; ai < 2; ++ai) {
        const auto& a = g_addons[ai];
        std::vector<const NpcHairRuntime*> npc_list;
        for (const auto& n : g_npc_hairs) {
            if (n.shop_type == a.shop_type) npc_list.push_back(&n);
        }
        if (npc_list.empty()) continue;

        for (uint16_t i = 0; i < scnt; ++i) {
            uint8_t* st = shops + i * 40;
            if (*reinterpret_cast<uint32_t*>(st + 0x00) != a.shop_type) continue;
            uint8_t** roots = *reinterpret_cast<uint8_t***>(st + 0x08);
            uint16_t  rcnt  = *reinterpret_cast<uint16_t*>(st + 0x10);
            if (!roots || rcnt == 0 || rcnt > 256) continue;

            uint8_t* sig_node    = nullptr;
            uint8_t* parent_node = nullptr;
            bool     sig_is_root = false;
            for (uint16_t r = 0; r < rcnt; ++r) {
                if (roots[r] && *reinterpret_cast<uint32_t*>(roots[r] + 0x00) == 0x5DF17709u) {
                    sig_node = roots[r];
                    sig_is_root = true;
                    break;
                }
                if (uint8_t* hit = FindNodeRecursive(roots[r], 0x5DF17709u, 0)) {
                    sig_node    = hit;
                    parent_node = FindParentOfNode(roots[r], 0x5DF17709u, 0);
                    break;
                }
            }
            if (!sig_node) {
                Log("NPC Tab WARNING: sibling 0x5DF17709 not found in shop 0x%08X", a.shop_type);
                continue;
            }

            // Log sibling 0x5DF17709 raw header for diagnostics
            const uint32_t* w = reinterpret_cast<const uint32_t*>(sig_node);
            Log("NPC Tab (%s): sibling 0x5DF17709 parent=0x%08X isRoot=%d hdr=[%08X %08X %08X %08X | %08X %08X %08X %08X]",
                a.name, parent_node ? *reinterpret_cast<uint32_t*>(parent_node) : 0u, int(sig_is_root),
                w[0], w[1], w[2], w[3], w[4], w[5], w[8], w[12]);

            // Build persistent 24-byte/entry item array cloned from sibling's template record
            uint8_t* sitems = *reinterpret_cast<uint8_t**>(sig_node + 0x28);
            uint16_t scount = *reinterpret_cast<uint16_t*>(sig_node + 0x30);
            if (!sitems || scount == 0) continue;
            const uint8_t* src_rec = sitems;
            for (uint16_t k = 0; k < scount; ++k) {
                if (*reinterpret_cast<uint32_t*>(sitems + k * 24) == a.template_kit) {
                    src_rec = sitems + k * 24;
                    break;
                }
            }

            uint8_t* npc_items = AllocPersistent(npc_list.size() * 24);
            if (!npc_items) continue;
            for (size_t idx = 0; idx < npc_list.size(); ++idx) {
                std::memcpy(npc_items + idx * 24, src_rec, 24);
                *reinterpret_cast<uint32_t*>(npc_items + idx * 24) = npc_list[idx]->kit_hash;
            }

            // Clone 0x48-byte SHOP_MENU_CAT node from sibling 0x5DF17709 (preserves +0x08..+0x17 flags verbatim!)
            uint8_t* npc_node = AllocPersistent(0x48);
            if (!npc_node) continue;
            std::memcpy(npc_node, sig_node, 0x48);
            *reinterpret_cast<uint32_t*>(npc_node + 0x00) = kNpcCatNodeKey;
            *reinterpret_cast<uint32_t*>(npc_node + 0x04) = kNpcCatLabelHash;
            *reinterpret_cast<uint8_t***>(npc_node + 0x18) = nullptr;
            *reinterpret_cast<uint16_t*>(npc_node + 0x20) = 0;
            *reinterpret_cast<uint16_t*>(npc_node + 0x22) = 0;
            *reinterpret_cast<uint8_t**>(npc_node + 0x28) = npc_items;
            *reinterpret_cast<uint16_t*>(npc_node + 0x30) = static_cast<uint16_t>(npc_list.size());
            *reinterpret_cast<uint16_t*>(npc_node + 0x32) = static_cast<uint16_t>(npc_list.size());

            // Attach npc_node to parent_node->children (or st->roots if 0x5DF17709 is a root)
            if (parent_node) {
                uint8_t** old_ch = *reinterpret_cast<uint8_t***>(parent_node + 0x18);
                uint16_t  old_cc = *reinterpret_cast<uint16_t*>(parent_node + 0x20);
                int existing = -1;
                for (uint16_t c = 0; c < old_cc; ++c) {
                    if (old_ch[c] && *reinterpret_cast<uint32_t*>(old_ch[c] + 0x00) == kNpcCatNodeKey) {
                        existing = int(c);
                        break;
                    }
                }
                if (existing >= 0) {
                    old_ch[existing] = npc_node;
                    Log("NPC Tab UPDATED in-place on parent 0x%08X (%s, %zu NPC hairs)",
                        *reinterpret_cast<uint32_t*>(parent_node), a.name, npc_list.size());
                } else {
                    uint8_t** new_ch = reinterpret_cast<uint8_t**>(AllocPersistent(size_t(old_cc + 1) * sizeof(uint8_t*)));
                    if (new_ch) {
                        std::memcpy(new_ch, old_ch, size_t(old_cc) * sizeof(uint8_t*));
                        new_ch[old_cc] = npc_node;
                        *reinterpret_cast<uint8_t***>(parent_node + 0x18) = new_ch;
                        MemoryBarrier();
                        *reinterpret_cast<uint16_t*>(parent_node + 0x20) = static_cast<uint16_t>(old_cc + 1);
                        *reinterpret_cast<uint16_t*>(parent_node + 0x22) = static_cast<uint16_t>(old_cc + 1);
                        Log("NPC Tab ATTACHED to parent 0x%08X (%s): tabs %u -> %u (%zu NPC hairs)",
                            *reinterpret_cast<uint32_t*>(parent_node), a.name, old_cc, old_cc + 1, npc_list.size());
                        for (uint16_t ci = 0; ci <= old_cc; ++ci) {
                            uint8_t* ch = new_ch[ci];
                            if (ch) {
                                Log("  parent 0x%08X child[%u]: id=0x%08X label=0x%08X items=%u children=%u",
                                    *reinterpret_cast<uint32_t*>(parent_node), ci,
                                    *reinterpret_cast<uint32_t*>(ch + 0x00),
                                    *reinterpret_cast<uint32_t*>(ch + 0x04),
                                    *reinterpret_cast<uint16_t*>(ch + 0x30),
                                    *reinterpret_cast<uint16_t*>(ch + 0x20));
                            }
                        }
                    }
                }
            } else if (sig_is_root) {
                int existing = -1;
                for (uint16_t r = 0; r < rcnt; ++r) {
                    if (roots[r] && *reinterpret_cast<uint32_t*>(roots[r] + 0x00) == kNpcCatNodeKey) {
                        existing = int(r);
                        break;
                    }
                }
                if (existing >= 0) {
                    roots[existing] = npc_node;
                    Log("NPC Tab UPDATED in-place in roots of shop 0x%08X (%zu NPC hairs)", a.shop_type, npc_list.size());
                } else {
                    uint8_t** new_roots = reinterpret_cast<uint8_t**>(AllocPersistent(size_t(rcnt + 1) * sizeof(uint8_t*)));
                    if (new_roots) {
                        std::memcpy(new_roots, roots, size_t(rcnt) * sizeof(uint8_t*));
                        new_roots[rcnt] = npc_node;
                        *reinterpret_cast<uint8_t***>(st + 0x08) = new_roots;
                        MemoryBarrier();
                        *reinterpret_cast<uint16_t*>(st + 0x10) = static_cast<uint16_t>(rcnt + 1);
                        *reinterpret_cast<uint16_t*>(st + 0x12) = static_cast<uint16_t>(rcnt + 1);
                        Log("NPC Tab ATTACHED to roots of shop 0x%08X: roots %u -> %u (%zu NPC hairs)",
                            a.shop_type, rcnt, rcnt + 1, npc_list.size());
                    }
                }
            }

            // Also append all validated NPC hairs to master Hairstyles pool (0x1EEA4FDB) so any pool intersection passes!
            for (uint16_t r = 0; r < rcnt; ++r) {
                uint8_t* master = FindNodeRecursive(roots[r], 0x1EEA4FDBu, 0);
                if (!master) continue;
                uint8_t* mitems = *reinterpret_cast<uint8_t**>(master + 0x28);
                uint16_t mcnt   = *reinterpret_cast<uint16_t*>(master + 0x30);
                if (!mitems || mcnt == 0) continue;
                std::vector<const NpcHairRuntime*> missing_in_master;
                for (const NpcHairRuntime* n : npc_list) {
                    bool exists = false;
                    for (uint16_t k = 0; k < mcnt; ++k) {
                        if (*reinterpret_cast<uint32_t*>(mitems + k * 24) == n->kit_hash) { exists = true; break; }
                    }
                    if (!exists) missing_in_master.push_back(n);
                }
                if (!missing_in_master.empty() && mcnt + missing_in_master.size() <= 65000u) {
                    uint8_t* new_m = AllocPersistent((mcnt + missing_in_master.size()) * 24);
                    if (new_m) {
                        std::memcpy(new_m, mitems, mcnt * 24);
                        for (size_t idx = 0; idx < missing_in_master.size(); ++idx) {
                            std::memcpy(new_m + (mcnt + idx) * 24, mitems, 24);
                            *reinterpret_cast<uint32_t*>(new_m + (mcnt + idx) * 24) = missing_in_master[idx]->kit_hash;
                        }
                        *reinterpret_cast<uint8_t**>(master + 0x28) = new_m;
                        MemoryBarrier();
                        *reinterpret_cast<uint16_t*>(master + 0x30) = static_cast<uint16_t>(mcnt + missing_in_master.size());
                        *reinterpret_cast<uint16_t*>(master + 0x32) = static_cast<uint16_t>(mcnt + missing_in_master.size());
                        Log("Appended %zu NPC hairs to master 0x1EEA4FDB (%s): %u -> %zu items",
                            missing_in_master.size(), a.name, mcnt, mcnt + missing_in_master.size());
                    }
                }
                break;
            }
        }
    }
}

static bool InjectBarbershopStandardMenus() {
    uint8_t* cat = *reinterpret_cast<uint8_t**>(g_base + 0x0ABB8E50u);
    if (!cat) return false;
    uint8_t* shops = *reinterpret_cast<uint8_t**>(cat + 0x10);
    uint16_t scnt  = *reinterpret_cast<uint16_t*>(cat + 0x18);
    if (!shops || scnt == 0 || scnt > 256) return false;

    static const uint32_t kTargetNodes[] = { 0x5DF17709u, 0x1EEA4FDBu, 0x361E0515u, 0x7A9FF002u };
    int ok = 0;
    for (const auto& a : g_addons) {
        for (uint16_t i = 0; i < scnt; ++i) {
            uint8_t* st = shops + i * 40;
            uint32_t st_key = *reinterpret_cast<uint32_t*>(st + 0x00);
            if (st_key != a.shop_type) continue;
            uint8_t** roots = *reinterpret_cast<uint8_t***>(st + 0x08);
            uint16_t  rcnt  = *reinterpret_cast<uint16_t*>(st + 0x10);
            if (!roots || rcnt == 0 || rcnt > 256) continue;
            for (uint16_t r = 0; r < rcnt; ++r) {
                for (uint32_t nkey : kTargetNodes) {
                    if (!a.strands_loaded) { ok++; continue; } // optional DAZ hair not installed -> NPC-only mode
                    if (InjectNodeRecursive(roots[r], nkey, a.kit_hash, a.template_kit, 0)) ok++;
                }
            }
        }
    }
    InjectBarbershopNpcCategory(shops, scnt);
    return ok > 0;
}

// ── Inject Into Per-Shop Stock / Inventory Lists ([cat+0x20] stride 24 & [cat+0x30] stride 40) ──
static void InjectShopInventories() {
    uint8_t* cat = *reinterpret_cast<uint8_t**>(g_base + 0x0ABB8E50u);
    if (!cat) return;

    // Collect ALL stock hairstyle keys from 0x1EEA4FDB for each addon so EVERY barbershop inventory on the map gets AK Sharp!
    std::vector<uint32_t> hair_keys[2];
    uint8_t* shops = *reinterpret_cast<uint8_t**>(cat + 0x10);
    uint16_t scnt  = *reinterpret_cast<uint16_t*>(cat + 0x18);
    if (shops && scnt > 0 && scnt < 256) {
        for (int ai = 0; ai < 2; ++ai) {
            for (uint16_t i = 0; i < scnt; ++i) {
                uint8_t* st = shops + i * 40;
                if (*reinterpret_cast<uint32_t*>(st + 0x00) != g_addons[ai].shop_type) continue;
                uint8_t** roots = *reinterpret_cast<uint8_t***>(st + 0x08);
                uint16_t  rcnt  = *reinterpret_cast<uint16_t*>(st + 0x10);
                if (!roots || rcnt == 0 || rcnt > 256) continue;
                for (uint16_t r = 0; r < rcnt; ++r) {
                    uint8_t* node = FindNodeRecursive(roots[r], 0x1EEA4FDBu, 0);
                    if (!node) continue;
                    uint8_t* items = *reinterpret_cast<uint8_t**>(node + 0x28);
                    uint16_t count = *reinterpret_cast<uint16_t*>(node + 0x30);
                    for (uint16_t k = 0; k < count; ++k) {
                        uint32_t key = *reinterpret_cast<uint32_t*>(items + k * 24);
                        if (key && key != g_addons[ai].kit_hash) hair_keys[ai].push_back(key);
                    }
                }
            }
        }
    }

    auto patch_table = [&](uint8_t* arr, uint16_t cnt, size_t stride, const char* label) {
        if (!arr || cnt == 0 || cnt > 4096) return;
        int patched_lists = 0;
        for (uint16_t i = 0; i < cnt; ++i) {
            uint8_t* rec = arr + i * stride;
            uint8_t* pairs = *reinterpret_cast<uint8_t**>(rec + 0x08);
            uint16_t pcnt  = *reinterpret_cast<uint16_t*>(rec + 0x10);
            if (!pairs || pcnt == 0 || pcnt > 60000) continue;

            // Detect which protagonists' stock haircuts are present in this shop inventory
            bool has_protag[2] = { false, false };
            uint32_t sub_keys[2] = { 0, 0 };
            for (uint16_t j = 0; j < pcnt; ++j) {
                uint32_t k = *reinterpret_cast<uint32_t*>(pairs + j * 8);
                for (int ai = 0; ai < 2; ++ai) {
                    if (!has_protag[ai]) {
                        for (uint32_t hk : hair_keys[ai]) {
                            if (k == hk) {
                                has_protag[ai] = true;
                                sub_keys[ai] = *reinterpret_cast<uint32_t*>(pairs + j * 8 + 4);
                                break;
                            }
                        }
                    }
                }
                if (has_protag[0] && has_protag[1]) break;
            }
            if (!has_protag[0] && !has_protag[1]) continue;

            // Index existing keys in this inventory so we update sub_key in-place or append without duplicates
            std::vector<std::pair<uint32_t, uint16_t>> existing_map;
            existing_map.reserve(pcnt);
            for (uint16_t j = 0; j < pcnt; ++j) {
                existing_map.push_back({ *reinterpret_cast<uint32_t*>(pairs + j * 8), j });
            }
            std::sort(existing_map.begin(), existing_map.end(), [](const auto& x, const auto& y) {
                return x.first < y.first;
            });
            auto find_existing = [&](uint32_t key) -> int {
                auto it = std::lower_bound(existing_map.begin(), existing_map.end(), key,
                    [](const auto& p, uint32_t v) { return p.first < v; });
                return (it != existing_map.end() && it->first == key) ? int(it->second) : -1;
            };

            std::vector<uint64_t> to_add;
            auto enqueue_key = [&](uint32_t key, uint32_t sub_key) {
                int idx = find_existing(key);
                if (idx >= 0) {
                    *reinterpret_cast<uint32_t*>(pairs + idx * 8 + 4) = sub_key;
                } else {
                    to_add.push_back(uint64_t(key) | (uint64_t(sub_key) << 32));
                }
            };

            for (int ai = 0; ai < 2; ++ai) {
                if (!has_protag[ai]) continue;
                if (g_addons[ai].strands_loaded) enqueue_key(g_addons[ai].kit_hash, sub_keys[ai]);
                if (g_npc_ready.load(std::memory_order_acquire)) {
                    for (const auto& npc : g_npc_hairs) {
                        if (npc.shop_type == g_addons[ai].shop_type) {
                            enqueue_key(npc.kit_hash, sub_keys[ai]);
                        }
                    }
                }
            }
            if (to_add.empty()) continue;
            if (pcnt + to_add.size() > 65000u) continue;

            uint8_t* new_pairs = AllocPersistent((pcnt + to_add.size()) * 8);
            if (!new_pairs) continue;
            std::memcpy(new_pairs, pairs, pcnt * 8);
            for (size_t k = 0; k < to_add.size(); ++k) {
                std::memcpy(new_pairs + (pcnt + k) * 8, &to_add[k], 8);
            }
            *reinterpret_cast<uint8_t**>(rec + 0x08) = new_pairs;
            MemoryBarrier();
            *reinterpret_cast<uint16_t*>(rec + 0x10) = static_cast<uint16_t>(pcnt + to_add.size());
            patched_lists++;
        }
        Log("Scanned %s (%u entries), patched %d shop inventories (AK Sharp + NPC hairs)", label, cnt, patched_lists);
    };

    patch_table(*reinterpret_cast<uint8_t**>(cat + 0x20), *reinterpret_cast<uint16_t*>(cat + 0x28), 24, "cat+0x20");
    patch_table(*reinterpret_cast<uint8_t**>(cat + 0x30), *reinterpret_cast<uint16_t*>(cat + 0x38), 40, "cat+0x30");
}

static void StageAddonsAndInstallHooks() {
    std::lock_guard<std::recursive_mutex> lk(g_boot_mtx);
    if (g_hooks_installed) return;

    Log("Early stage + hook install (base=0x%llX, dir=%s)", (unsigned long long)g_base, g_addon_dir.c_str());

    // 1. Stage .strands -> .zsm and compute Murmur64 hashes + custom 1- or 2-piece ModelDataEntry
    const char* sfx[4] = { "", "_lod1", "_lod2", "_lod3" };
    for (auto& a : g_addons) {
        if (!a.lod_list_mem)  a.lod_list_mem  = reinterpret_cast<uint64_t*>(AllocPersistent(3 * sizeof(uint64_t)));
        if (!a.lod_list_mem2) a.lod_list_mem2 = reinterpret_cast<uint64_t*>(AllocPersistent(3 * sizeof(uint64_t)));

        auto stage_piece = [&](const std::string& pfx, const char* rels[4], uint64_t hashes[4], uint64_t* lod_mem) -> bool {
            bool ok = true;
            for (int l = 0; l < 4; ++l) {
                std::string asset_name = pfx + sfx[l];
                hashes[l] = Murmur64(asset_name.c_str());
                std::string full = g_addon_dir + "\\" + rels[l];
                std::string zsm  = full.substr(0, full.size() - 8) + ".zsm";
                DWORD attr_s = GetFileAttributesA(full.c_str());
                DWORD attr_z = GetFileAttributesA(zsm.c_str());
                if (attr_s == INVALID_FILE_ATTRIBUTES && attr_z == INVALID_FILE_ATTRIBUTES) {
                    ok = false;
                } else if (attr_s != INVALID_FILE_ATTRIBUTES && attr_z == INVALID_FILE_ATTRIBUTES) {
                    CopyFileA(full.c_str(), zsm.c_str(), FALSE);
                }
            }
            if (ok && lod_mem) {
                lod_mem[0] = hashes[1];
                lod_mem[1] = hashes[2];
                lod_mem[2] = hashes[3];
            }
            return ok;
        };

        a.strands_loaded = stage_piece(a.name, a.strands_rel, a.strands_hash, a.lod_list_mem);
        a.has_piece2     = stage_piece(std::string(a.name) + "_spikes", a.strands_rel2, a.strands_hash2, a.lod_list_mem2);

        if (!a.model_data_mem) {
            // 24-byte ModelDataEntry (+0x10 = ptr to packed strand list: hdr=8 (1 piece) or hdr=16 (2 pieces))
            uint8_t* md = AllocPersistent(64);
            if (md) {
                uint8_t* list = md + 24;
                if (a.has_piece2) {
                    *reinterpret_cast<uint32_t*>(list + 0)  = 16u; // 2 strand pieces (16 bytes)
                    *reinterpret_cast<uint64_t*>(list + 4)  = a.strands_hash[0];
                    *reinterpret_cast<uint64_t*>(list + 12) = a.strands_hash2[0];
                } else {
                    *reinterpret_cast<uint32_t*>(list + 0)  = 8u;  // 1 strand piece (8 bytes)
                    *reinterpret_cast<uint64_t*>(list + 4)  = a.strands_hash[0];
                }
                *reinterpret_cast<uint8_t**>(md + 0x10) = list;
                a.model_data_mem = md;
            }
        }
        Log("Staged %s: kit=0x%08X p0=0x%016llX(%s) p1_spikes=0x%016llX(%s)",
            a.name, a.kit_hash,
            (unsigned long long)a.strands_hash[0], a.strands_loaded ? "OK" : "MISSING",
            (unsigned long long)a.strands_hash2[0], a.has_piece2 ? "OK" : "NONE");
    }

    // 2. Allocate persistent "AK Sharp" & "NPC" text entries + install all byte-verified hooks immediately (BEFORE save load!)
    if (!g_ak_text_entry) {
        // Optional user DAZ hair slot label: HairStudioAddon\daz_hair_name.txt (first line, <= 40 chars)
        std::string daz_name = "Custom DAZ Hair";
        {
            std::ifstream nf(g_addon_dir + "\\daz_hair_name.txt");
            std::string line;
            if (nf && std::getline(nf, line)) {
                while (!line.empty() && (line.back() == '\r' || line.back() == '\n' || line.back() == ' ')) line.pop_back();
                if (line.size() >= 3 && (unsigned char)line[0] == 0xEF) line.erase(0, 3); // UTF-8 BOM
                if (!line.empty() && line.size() <= 40) daz_name = line;
            }
        }
        g_ak_text_entry = AllocTextEntry(daz_name.c_str());
    }
    if (!g_npc_tab_text_entry) {
        g_npc_tab_text_entry = AllocTextEntry("NPC");
    }

    static const uint8_t kStrandLodsPro[]    = { 0x56, 0x57, 0x44, 0x8B, 0x0D };
    static const uint8_t kKitLookupPro[]     = { 0x0F, 0xB6, 0xC1, 0x48, 0x8D, 0x0C, 0x40, 0xC1, 0xE1, 0x04, 0x48, 0x03, 0x0D };
    static const uint8_t kUnlockFlagPro[]    = { 0x53, 0x48, 0x83, 0xEC, 0x20 };
    static const uint8_t kTxUnlockPro[]      = { 0x41, 0x56, 0x56, 0x57, 0x53 };
    static const uint8_t kTextLookupPro[]    = { 0x41, 0x57, 0x41, 0x56, 0x41, 0x55 };
    static const uint8_t kIsItemInShopPro[]  = { 0x41, 0x56, 0x56, 0x57, 0x55, 0x53 };
    static const uint8_t kGetNodeItemsPro[]  = { 0x56, 0x57, 0x48, 0x83, 0xEC, 0x28 };
    static const uint8_t kGetCatItemsPro[]   = { 0x41, 0x57, 0x41, 0x56, 0x56, 0x57 };
    static const uint8_t kFilloutInfoPro[]   = { 0x56, 0x48, 0x83, 0xEC, 0x20 };
    static const uint8_t kGetShopInvPro[]    = { 0x56, 0x48, 0x83, 0xEC, 0x20 };
    static const uint8_t kGetShopInvOvrPro[] = { 0x56, 0x48, 0x83, 0xEC, 0x20 };
    static const uint8_t kUiDataLookupPro[]  = { 0x56, 0x57, 0x53, 0x48, 0x83, 0xEC, 0x20 };
    static const uint8_t kIsUnlockedCtxPro[] = { 0x56, 0x57, 0x53, 0x48, 0x83, 0xEC, 0x30 };
    static const uint8_t kModelDataPro[]     = { 0x41, 0x57, 0x41, 0x56, 0x56, 0x57, 0x55, 0x53 };
    static const uint8_t kSecMotionSlotPro[] = { 0x41, 0xB9, 0xFF, 0xFF, 0x3F, 0x00 };
    static const uint8_t kUnlockQueryPro[]   = { 0x56, 0x57, 0x48, 0x83, 0xEC, 0x28 };
    static const uint8_t kUnlockSetFlagPro[] = { 0x53, 0x48, 0x83, 0xEC, 0x20 };
    static const uint8_t kAssetRegPro[]      = { 0x48, 0x89, 0xD0, 0x89, 0xCA };
    InstallHook(g_hk_strand_lods,      0x02BD1980u, kStrandLodsPro,    sizeof(kStrandLodsPro),    9,  5,  9, &Detour_StrandLods,     "StrandLods");
    InstallHook(g_hk_strand_bindings,  0x02BD18B0u, kStrandLodsPro,    sizeof(kStrandLodsPro),    9,  5,  9, &Detour_StrandBindings, "StrandBindings");
    InstallHook(g_hk_kit_lookup,       0x00065FB0u, kKitLookupPro,     sizeof(kKitLookupPro),    17, 13, 17, &Detour_KitLookup,      "KitLookup");
    InstallHook(g_hk_unlock_flag,      0x006132B0u, kUnlockFlagPro,    sizeof(kUnlockFlagPro),    5, -1, -1, &Detour_UnlockFlagTest, "UnlockFlagTest");
    InstallHook(g_hk_tx_unlock,        0x02EC3CA0u, kTxUnlockPro,      sizeof(kTxUnlockPro),      5, -1, -1, &Detour_TxUnlockCheck,  "TxUnlockCheck");
    InstallHook(g_hk_text_lookup,      0x037580D0u, kTextLookupPro,    sizeof(kTextLookupPro),    6, -1, -1, &Detour_TextLookup,     "TextLookup");
    InstallHook(g_hk_is_in_shop,       0x03E9B220u, kIsItemInShopPro,  sizeof(kIsItemInShopPro),  6, -1, -1, &Detour_IsItemInShop,   "IsItemInShop");
    InstallHook(g_hk_get_node_items,   0x03E9B7A0u, kGetNodeItemsPro,  sizeof(kGetNodeItemsPro),  6, -1, -1, &Detour_GetNodeItems,   "GetNodeItems");
    InstallHook(g_hk_get_cat_items,    0x03E9BF10u, kGetCatItemsPro,   sizeof(kGetCatItemsPro),   6, -1, -1, &Detour_GetCatItems,    "GetCatItems");
    InstallHook(g_hk_fillout_info,     0x020A0750u, kFilloutInfoPro,   sizeof(kFilloutInfoPro),   5, -1, -1, &Detour_FilloutInfo,    "FilloutItemInfo");
    InstallHook(g_hk_get_shop_inv,     0x03E9B900u, kGetShopInvPro,    sizeof(kGetShopInvPro),    5, -1, -1, &Detour_GetShopInv,     "GetShopInv");
    InstallHook(g_hk_get_shop_inv_ovr, 0x03E9B890u, kGetShopInvOvrPro, sizeof(kGetShopInvOvrPro), 5, -1, -1, &Detour_GetShopInvOvr,  "GetShopInvOvr");
    InstallHook(g_hk_ui_data_lookup,   0x03E9AF60u, kUiDataLookupPro,  sizeof(kUiDataLookupPro),  7, -1, -1, &Detour_UiDataLookup,   "UiDataLookup");
    InstallHook(g_hk_is_unlocked_ctx,  0x04C18780u, kIsUnlockedCtxPro, sizeof(kIsUnlockedCtxPro), 7, -1, -1, &Detour_IsUnlockedCtx,  "IsItemUnlockedCtx");
    InstallHook(g_hk_model_data,       0x00694620u, kModelDataPro,     sizeof(kModelDataPro),     8, -1, -1, &Detour_ModelData,      "ModelData");
    InstallHook(g_hk_secmotion_slot,   0x02B9FF20u, kSecMotionSlotPro, sizeof(kSecMotionSlotPro), 6, -1, -1, &Detour_SecMotionSlot,  "SecMotionFindSlot");
    InstallHook(g_hk_item_visible,     0x020F4290u, kUnlockQueryPro,   sizeof(kUnlockQueryPro),   6, -1, -1, &Detour_ItemVisible,    "IsItemVisible");
    InstallHook(g_hk_item_unlocked,    0x044D2510u, kUnlockQueryPro,   sizeof(kUnlockQueryPro),   6, -1, -1, &Detour_ItemUnlocked,   "IsItemUnlocked");
    InstallHook(g_hk_item_enabled,     0x01500390u, kUnlockQueryPro,   sizeof(kUnlockQueryPro),   6, -1, -1, &Detour_ItemEnabled,    "IsItemEnabled");
    InstallHook(g_hk_unlock_set_flag,  0x0093E920u, kUnlockSetFlagPro, sizeof(kUnlockSetFlagPro), 5, -1, -1, &Detour_UnlockSetFlag,  "UnlockSetTestFlag");
    InstallHook(g_hk_asset_registry,   0x0257FE90u, kAssetRegPro,      sizeof(kAssetRegPro),      5, -1, -1, &Detour_AssetRegistry,  "AssetRegistry");
    g_hooks_installed = true;
}

static void RunBootstrapStep() {
    std::lock_guard<std::recursive_mutex> lk(g_boot_mtx);
    if (!g_hooks_installed) return;

    if (!g_strands_registered) {
        auto fnGetMod = reinterpret_cast<fn_GetModule>(g_base + 0x055AEC90u);
        auto fnRegRaw = reinterpret_cast<fn_RegisterRawFile>(g_base + 0x0258E470u);
        auto fnFindSm = g_hk_secmotion_slot.active
            ? reinterpret_cast<fn_SecMotionSlot>(g_hk_secmotion_slot.tramp)
            : reinterpret_cast<fn_SecMotionSlot>(g_base + 0x02B9FF20u);
        uint8_t* store88 = fnGetMod(88);
        if (store88) {
            uint32_t ver = *reinterpret_cast<uint32_t*>(store88 + 0x2C);
            uint32_t mid = *reinterpret_cast<uint32_t*>(store88 + 0x30);
            if (ver == 0x6Au && mid == 88u) {
                Log("Store 88 (SecMotionStore) ready EARLY: ptr=0x%llX ver=0x%X id=%u", (unsigned long long)store88, ver, mid);
                auto reg_piece = [&](const char* label, const char* const rels[4], const uint64_t hashes[4]) {
                    for (int l = 0; l < 4; ++l) {
                        uint32_t slot = 0x3FFFFFu;
                        fnFindSm(&slot, hashes[l]);
                        if ((slot & 0x3FFFFFu) != 0x3FFFFFu) {
                            Log("  Already in Store 88: %s LOD%d -> slot=0x%08X hash=0x%016llX",
                                label, l, slot, (unsigned long long)hashes[l]);
                            continue;
                        }
                        std::string full = g_addon_dir + "\\" + rels[l];
                        std::string zsm  = full.substr(0, full.size() - 8) + ".zsm";
                        uint32_t gidx = 0x0FFFFFFFu;
                        fnRegRaw(&gidx, zsm.c_str());
                        if (gidx == 0x0FFFFFFFu) {
                            std::string fwd = zsm;
                            for (char& c : fwd) if (c == '\\') c = '/';
                            fnRegRaw(&gidx, fwd.c_str());
                        }
                        slot = 0x3FFFFFu;
                        fnFindSm(&slot, hashes[l]);
                        Log("  RegisterRaw %s LOD%d -> gidx=0x%08X slot=0x%08X hash=0x%016llX",
                            label, l, gidx, slot, (unsigned long long)hashes[l]);
                    }
                };
                for (const auto& a : g_addons) {
                    if (a.strands_loaded) reg_piece(a.name, a.strands_rel, a.strands_hash);
                    if (a.has_piece2)     reg_piece((std::string(a.name) + "_spikes").c_str(), a.strands_rel2, a.strands_hash2);
                }
                g_strands_registered = true;
            }
        }
    }
    if (!g_templates_done) {
        g_templates_done = DiscoverTemplatesFromShopTree();
    }
    if (g_templates_done && !g_tables_done) {
        g_tables_done = ExtendItemTablesOnce();
        if (g_tables_done) {
            Log("Item Database tables extended EARLY for AK Sharp (Jason & Lucia)");
        }
    }
    if (g_tables_done && !g_shops_done) {
        g_shops_done = InjectBarbershopStandardMenus();
        if (g_shops_done) {
            InjectShopInventories();
            Log("AK Sharp injected EARLY into Barbershop Hairstyles (pre-save-load ready!)");
        }
    }
}

// Early native bootstrap thread — starts immediately on DLL_PROCESS_ATTACH so Store 88,
// KitLookup, ModelData & IDB are ready BEFORE GTA VI loads the savegame & spawns Jason!
static DWORD WINAPI EarlyBootstrapThread(LPVOID) {
    StageAddonsAndInstallHooks();
    while (!g_stop.load()) {
        RunBootstrapStep();
        if (g_strands_registered && g_templates_done && g_tables_done && g_shops_done) {
            break;
        }
        Sleep(20);
    }
    return 0;
}

// ── Main Script Entry Point (Runs on ViceHook Script Thread once world is up) ─
static void ScriptMain() {
    Log("ScriptMain started (early_done: sm=%d tmpl=%d tbl=%d shop=%d)",
        int(g_strands_registered), int(g_templates_done), int(g_tables_done), int(g_shops_done));
    bool notified = false;
    while (!g_stop.load()) {
        if (!(g_strands_registered && g_templates_done && g_tables_done && g_shops_done)) {
            RunBootstrapStep();
        } else if (!notified) {
            notified = true;
            if (vh_notify) {
                char msg[128];
                const bool any_daz = g_addons[0].strands_loaded || g_addons[1].strands_loaded;
                snprintf(msg, sizeof(msg), any_daz ? "HairStudioAddon: custom DAZ hair + %zu NPC haircuts ready" : "HairStudioAddon: %zu NPC haircuts ready", g_npc_hairs.size());
                vh_notify(msg);
            }
        }
        if (vh_wait) vh_wait(500); else Sleep(500);
    }
}

BOOL APIENTRY DllMain(HMODULE hMod, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(hMod);
        g_self = hMod;

        char path[MAX_PATH]{};
        GetModuleFileNameA(hMod, path, MAX_PATH);
        std::string sp(path);
        size_t sl = sp.find_last_of("\\/");
        g_addon_dir = (sl != std::string::npos ? sp.substr(0, sl) : ".") + "\\HairStudioAddon";

        HMODULE vh = GetModuleHandleA("ViceHook.dll");
        if (!vh) return TRUE;
        vh_gameBase = reinterpret_cast<fn_getGameBase>(GetProcAddress(vh, "getGameBase"));
        vh_reg      = reinterpret_cast<fn_scriptRegister>(GetProcAddress(vh, "scriptRegister"));
        vh_unreg    = reinterpret_cast<fn_scriptUnregister>(GetProcAddress(vh, "scriptUnregister"));
        vh_wait     = reinterpret_cast<fn_scriptWait>(GetProcAddress(vh, "scriptWait"));
        vh_log      = reinterpret_cast<fn_logLine>(GetProcAddress(vh, "logLine"));
        vh_notify   = reinterpret_cast<fn_showNotification>(GetProcAddress(vh, "showNotification"));

        if (vh_gameBase) g_base = vh_gameBase();
        if (g_base) {
            // Launch immediate pre-save bootstrap thread BEFORE ViceHook waits for world/script startup!
            g_early_thread = CreateThread(nullptr, 0, &EarlyBootstrapThread, nullptr, 0, nullptr);
            if (vh_reg) vh_reg(hMod, &ScriptMain);
        }
    } else if (reason == DLL_PROCESS_DETACH) {
        g_stop.store(true);
        if (g_early_thread) {
            WaitForSingleObject(g_early_thread, 1500);
            CloseHandle(g_early_thread);
            g_early_thread = nullptr;
        }
        RemoveHook(g_hk_strand_lods);
        RemoveHook(g_hk_strand_bindings);
        RemoveHook(g_hk_kit_lookup);
        RemoveHook(g_hk_unlock_flag);
        RemoveHook(g_hk_tx_unlock);
        RemoveHook(g_hk_text_lookup);
        RemoveHook(g_hk_is_in_shop);
        RemoveHook(g_hk_get_node_items);
        RemoveHook(g_hk_get_cat_items);
        RemoveHook(g_hk_fillout_info);
        RemoveHook(g_hk_get_shop_inv);
        RemoveHook(g_hk_get_shop_inv_ovr);
        RemoveHook(g_hk_ui_data_lookup);
        RemoveHook(g_hk_is_unlocked_ctx);
        RemoveHook(g_hk_model_data);
        RemoveHook(g_hk_secmotion_slot);
        RemoveHook(g_hk_item_visible);
        RemoveHook(g_hk_item_unlocked);
        RemoveHook(g_hk_item_enabled);
        RemoveHook(g_hk_unlock_set_flag);
        RemoveHook(g_hk_asset_registry);
        if (vh_unreg) vh_unreg(hMod);
    }
    return TRUE;
}
