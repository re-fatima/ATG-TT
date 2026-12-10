"""World state: per-map player + NPC registry with AOI broadcast helpers.

The original game used interest-management pushes (aoi_add / aoi_remove /
aoi_update_move ...). This revival keeps it simple: every player in the same
map + line sees every other player and every NPC in that map + line, and
movement/chat/combat are broadcast to the map.

NPCs are server-simulated: they stand at their spawn point, take damage from
player attacks, die, drop loot + exp + gold, and respawn after a delay.
"""

import random
import struct
from pathlib import Path

from . import economy
from . import game_data as GD
from . import protocol as P
from . import sproto


class WorldPlayer:
    __slots__ = ("conn", "char_id", "name", "level", "sex", "profession",
                 "map_id", "line_index", "pos", "moving", "walk", "dead",
                 "weapon_item_id")

    def __init__(self, conn, char_id: int, name: str, level: int = 1,
                 sex: int = 0, profession: int = 0) -> None:
        self.conn = conn
        self.char_id = char_id
        self.name = name
        self.level = level
        self.sex = sex
        self.profession = profession
        self.map_id = economy.MAIN_CITY_MAP
        self.line_index = 0
        self.pos = {"x": 0, "y": 0, "z": 0, "o": 0}
        self.moving = False
        self.walk = True
        self.dead = False
        self.weapon_item_id = None

    def movement_blob(self) -> bytes:
        return P._enc.encode_object({
            0: P.encode_position(**self.pos),
        })


class WorldNpc:
    __slots__ = ("npc_id", "kind", "map_id", "pos", "hp", "max_hp",
                 "dead", "level", "name")

    _next_id = [9000]

    def __init__(self, kind: int, map_id: str, pos: dict) -> None:
        WorldNpc._next_id[0] += 1
        self.npc_id = WorldNpc._next_id[0]
        kind_def = economy.NPC_KINDS[kind]
        self.kind = kind
        self.name = kind_def["name"]
        self.level = kind_def["level"]
        self.map_id = map_id
        self.pos = dict(pos)
        self.max_hp = kind_def["max_hp"]
        self.hp = self.max_hp
        self.dead = False

    def blob(self) -> bytes:
        return P.encode_npc(self.npc_id, self.kind, self.level, self.hp,
                            self.max_hp, self.pos)


class World:
    def __init__(self) -> None:
        # map_id -> {char_id: WorldPlayer}
        self.maps: dict = {}
        # map_id -> {npc_id: WorldNpc}
        self.npcs: dict = {}
        # map_id -> the live wild boss (raid boss) WorldNpc, if spawned
        self.bosses: dict = {}
        self._spawn_npcs()

    def _spawn_npcs(self) -> None:
        for map_id, spawns in economy.NPC_SPAWNS.items():
            for kind, x, y, z in spawns:
                npc = WorldNpc(kind, map_id, {"x": x, "y": y, "z": z, "o": 0})
                self.npcs.setdefault(map_id, {})[npc.npc_id] = npc

    # -- players --------------------------------------------------------
    def join(self, player: WorldPlayer) -> None:
        self.maps.setdefault(player.map_id, {})[player.char_id] = player

    def leave(self, player: WorldPlayer) -> None:
        m = self.maps.get(player.map_id)
        if m and player.char_id in m:
            del m[player.char_id]
            if not m:
                del self.maps[player.map_id]
        # notify everyone else
        self.broadcast(player.map_id, P.AOI_REMOVE,
                       {0: _encode_aoi_remove(player.char_id)},
                       exclude=player.char_id)

    def others(self, map_id: str, exclude_char_id: int):
        return [p for p in self.maps.get(map_id, {}).values()
                if p.char_id != exclude_char_id]

    def get(self, map_id: str, char_id: int):
        return self.maps.get(map_id, {}).get(char_id)

    def get_player_anywhere(self, char_id: int):
        for m in self.maps.values():
            if char_id in m:
                return m[char_id]
        return None

    def npcs_in(self, map_id: str):
        return list(self.npcs.get(map_id, {}).values())

    def get_npc(self, map_id: str, npc_id: int):
        return self.npcs.get(map_id, {}).get(npc_id)

    # -- messaging ------------------------------------------------------
    def broadcast(self, map_id: str, tag: int, body: dict,
                  exclude: int = None, session: int = None) -> None:
        frame = P.encode_frame(tag, session, body)
        for p in self.maps.get(map_id, {}).values():
            if exclude is not None and p.char_id == exclude:
                continue
            p.conn.send_raw(frame)

    def broadcast_all(self, tag: int, body: dict,
                      exclude: int = None, session: int = None) -> None:
        """Send a frame to every online player across all maps/lines."""
        frame = P.encode_frame(tag, session, body)
        for m in self.maps.values():
            for p in m.values():
                if exclude is not None and p.char_id == exclude:
                    continue
                p.conn.send_raw(frame)

    def players(self) -> list:
        """All online WorldPlayers across every map/line."""
        out = []
        for m in self.maps.values():
            out.extend(m.values())
        return out

    # -- combat -----------------------------------------------------------
    def player_attack(self, player: WorldPlayer, attack: int) -> int:
        return max(1, attack + random.randint(-2, 2))

    def npc_attack(self, npc: WorldNpc) -> int:
        kind_def = economy.NPC_KINDS[npc.kind]
        return max(1, kind_def["damage"] + random.randint(-1, 1))

    def kill_npc(self, npc: WorldNpc, char_id: int, char_name: str):
        """Kill an NPC; returns (exp, gold, drops {item_id: count})."""
        kind_def = economy.NPC_KINDS[npc.kind]
        npc.dead = True
        npc.hp = 0
        rng = random.Random()
        drops = {}
        for item_id, (chance, count) in kind_def["loot"].items():
            if rng.random() < chance:
                drops[item_id] = drops.get(item_id, 0) + count
        return kind_def["exp"], kind_def["gold"], drops

    def respawn_npc(self, npc: WorldNpc) -> None:
        npc.dead = False
        npc.hp = npc.max_hp


# --- wire blob helpers shared by handlers -----------------------------------

def _encode_aoi_remove(char_id: int) -> bytes:
    # SprotoType.aoi_remove.request {characterId(0)}
    return P._enc.encode_object({0: char_id})


# --- wire schemas, straight from the decompiled Assembly-CSharp.dll ----------
#
# The client's sproto types are distinguished ONLY by tag order, so every
# blob must use the exact wire tags of the matching SprotoType.* class.
# WARNING: the has_field bitset indices in the decompiled classes are NOT
# the wire tags — always read the decode() switch.
#
# SprotoType.character (main_player_create): id(0) general(1)
#   attribute_other(2) property(5) visual(6) movement(7) skills(8)
#   runtime(13) download(15) skill_index(16)
# SprotoType.character_aoi (aoi_add): id(0) visual(1) general(2)
#   attribute_other(3) movement(5) runtime(6)
# SprotoType.character_overview (character_list / character_create resp):
#   id(0) general(1) attribute_other(2, attribute_overview) visual(3)
#   createtime(4) forbidden(5)
#
# Sub-schemas (tags the client hard-dereferences in ObjInitPlayerData /
# main_player_create_handler / CreateMainPlayer — a missing OBJECT crashes
# the handler and the loading widget hangs forever):
#   general:            name(0) profession(1) lineIndex(2) mapInfoId(3)
#                       tutorial(4)
#   attribute_other:    hp(0) exp(1) level(2) combValue(3) camp(15)
#                       pkMode(16) dance_state(17) dance_id(18)
#   attribute_overview: level(0) combValue(1)
#   property:           money1(13)..money6(18)
#   visual:             name(0) ModeId(1) HeadId(2) BodyId(3) LegId(4)
#                       WeaponId(5) showType(10) MountId(12) mount_state(13)
#                       mount_color(14)
#   runtime_agent:      attribute(6) attribute_all(7)  (both SprotoType.attribute)
#   attribute:          max_hp(0) exp(1) atk(2) def(3) hit(4) eva(5) cri(6)
#                       res(7) mov(13) rec(14)

# CharacterModelData row ids (from the APK's Data.bundle): 100=XD_A
# (Batfighter), 104=QJ_A (Boxer), 105=NQS_A (Gunner). Body parts live in
# the ModelData table: *_WQ weapon / *_T head / *_S body / *_X legs
# (their ModelType ints map onto the client's MODEL_TYPE enum 0..3).
PROFESSION_MODELS = {
    0: ("100", "XD_A"),
    1: ("104", "QJ_A"),
    2: ("105", "NQS_A"),
}


# Default movement speed the client derives as attribute_all.mov / 100.
_DEFAULT_MOV = 500
_DEFAULT_HP = 120


_EQUIP_VISUAL_TAG = {0: 5, 1: 2, 2: 3, 3: 4}   # slot -> visual part tag


def _equip_visual_parts(equip, profession: int) -> dict:
    """characterVisual part tags (2 head, 3 body, 4 leg, 5 weapon) from the
    worn set's EquipData.ModelId so the in-world character shows the equipped
    gear. Belt/necklace (slots 4/5) have no mesh and keep the base part."""
    model_id, base = PROFESSION_MODELS.get(profession, PROFESSION_MODELS[0])
    parts = {2: base + "_T", 3: base + "_S", 4: base + "_X", 5: base + "_WQ"}
    for slot, item_id, _q in (equip or []):
        row = GD.equip_row(item_id)
        model = (row or {}).get("model")
        if not model:
            continue
        tag = _EQUIP_VISUAL_TAG.get(int(slot))
        if tag is not None:
            parts[tag] = model
    return parts


def _general_blob(name: str, profession: int, line_index: int = 0,
                  map_id: str = economy.MAIN_CITY_MAP,
                  tutorial: int = 0) -> bytes:
    return P._enc.encode_object({
        0: name, 1: profession, 2: line_index, 3: map_id, 4: tutorial,
    })


def _visual_blob(profession: int, name: str, weapon_item_id: str = None) -> bytes:
    """characterVisual blob. The client loads the weapon mesh from the EquipData
    row of the equipped weapon ITEM id (visual.WeaponId / WeaponItemId), so we
    send the equipped weapon's item id when known (the captured working-server
    template carries e.g. "30001"), falling back to the base model id."""
    model_id, base = PROFESSION_MODELS.get(profession, PROFESSION_MODELS[0])
    weapon = str(weapon_item_id) if weapon_item_id else base + "_WQ"
    return P._enc.encode_object({
        0: name,
        1: model_id,          # ModeId -> CharacterModelData row
        2: base + "_T",       # HeadId
        3: base + "_S",       # BodyId
        4: base + "_X",       # LegId
        5: weapon,            # WeaponId (item id or model id)
        10: 0,                # showType: 0 = normal parts, not fashion
        12: "",               # MountId
        13: 0,                # mount_state
        14: weapon,           # WeaponItemId
    })


def _attribute_blob(hp: int, exp: int, atk: int = 10) -> bytes:
    return P._enc.encode_object({
        0: hp,                # max_hp
        1: exp,
        2: atk,
        3: 2,                 # def
        4: 10,                # hit
        5: 5,                 # eva
        13: _DEFAULT_MOV,     # mov -> client speed = mov / 100
        14: 0,                # rec
    })


def _runtime_blob(hp: int, exp: int) -> bytes:
    attr = _attribute_blob(hp, exp)
    return P._enc.encode_object({6: attr, 7: attr})


def _attribute_other_blob(hp: int, exp: int, level: int,
                          comb_value: int = 0, refine: dict = None,
                          guild_id: int = 0, guild_job: int = 0,
                          guild_name: str = "") -> bytes:
    """SprotoType.attribute_other blob.

    Field tags follow analysis/SprotoType/attribute_other.cs:
    0 hp, 1 exp, 2 level, 3 combValue, 4 title_level, 5 title_exp,
    6 guildId, 7 guild_job, 8 guildName, 9..12 refineNeck/Ring1/Ring2/Belt,
    13 refineLevel (star total), 14 vip, 15 camp, 16 pkMode,
    17 dance_state, 18 dance_id.
    """
    refine = refine or {}
    try:
        part_levels = [int(refine.get(str(k), 0)) for k in (1, 2, 3, 4)]
    except (TypeError, ValueError):
        part_levels = [0, 0, 0, 0]
    return P._enc.encode_object({
        0: hp, 1: exp, 2: level,
        3: comb_value,        # combValue
        4: 0, 5: 0,           # title_level / title_exp
        6: guild_id, 7: guild_job, 8: guild_name or "",
        9: part_levels[0],    # refineNeck
        10: part_levels[1],   # refineRing1
        11: part_levels[2],   # refineRing2
        12: part_levels[3],   # refineBelt
        13: sum(part_levels), # refineLevel (total stars)
        14: 0,                # vip
        15: 0,                # camp
        16: 0,                # pkMode
        17: 0,                # dance_state
        18: "",               # dance_id
    })


def _property_blob(gold: int = 0, diamond: int = 0) -> bytes:
    return P._enc.encode_object({13: gold, 14: diamond, 15: 0, 16: 0,
                                 17: 0, 18: 0})


def _attribute_overview_blob(level: int, power: int = 32866) -> bytes:
    return P._enc.encode_object({0: level, 1: power})


def _default_hp(level: int) -> int:
    return _DEFAULT_HP + 20 * max(0, level - 1)


def _char_stats(level: int, exp: int = 0):
    """(hp, exp) pair used by the character blobs."""
    return _default_hp(level), exp


# v235 `my_player` extra fields. The 212+ client's ObjInitPlayerData.InitData
# dereferences tag 9 (equipment) and 14 (extra object) and expects tags 10/11
# (empty arrays) and 12 (a scalar id) to be present; omitting any of them makes
# the spawn handler throw and the loading screen hangs at ~5%. These blobs are
# the known-good template captured from the working repack server's
# main_player_create(504) (character 105 / map 11), reused verbatim.
_EQUIP_TEMPLATE_HEX = (
    "890000000a000c00000004000200020004000200000004000000050000003330303031410000000800000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000210000001d0000000500040003000200000000000500000033303030310400000031303031820000000a00224e0000040002000200040002000000040000000500000033303030324100000008000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000001a0000001600000006000400dc0728000200010000000400000031303031820000000a00244e0000040002000200040002000000040000000500000033303030334100000008000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000001a0000001600000006000400de07f2000200010000000400000031303031820000000a00264e0000040002000200040002000000040000000500000033303030344100000008000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000001a0000001600000006000400ec0732000200010000000400000031303031820000000a00284e0000040002000200040002000000040000000500000033303030354100000008000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000001a0000001600000006000400e00716000200010000000400000031303031820000000a002a4e0000040002000200040002000000040000000500000033303030364100000008000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000001a0000001600000006000400da07be020200010000000400000031303031"
)
_TAG14_TEMPLATE_HEX = (
    "0600000002000200020006000000020002000400060000000200020006000600000002000200080006000000020002000a0006000000020002000c00"
)


def encode_character_blob(char_id: int, name: str, level: int,
                          pos_blob: bytes, profession: int = 0,
                          line_index: int = 0,
                          map_id: str = economy.MAIN_CITY_MAP,
                          exp: int = 0, gold: int = 0, diamond: int = 0,
                          hp: int = None, skills: list = None) -> bytes:
    """Full SprotoType.character blob for main_player_create.

    The client's ObjInitPlayerData.InitData(character) hard-dereferences
    general, attribute_other, property (money1..6), visual, movement and
    runtime.attribute_all — every one of those objects must be present at
    its exact wire tag or the handler throws and the main player never
    spawns (eternal loading). download=2 also marks the client as fully
    downloaded (main_player_create_handler sets IsFinishDownload).

    `skills` is an optional [(skill_id, level)] list encoded at tag 8 as
    map<string, skill_info>; skillId is decoded with read_string, so the id
    MUST be a string ("101"), never an integer.
    """
    if hp is None:
        hp, _ = _char_stats(level, exp)
    fields = {
        0: char_id,
        1: _general_blob(name, profession, line_index, map_id),
        2: _attribute_other_blob(hp, exp, level),
        5: _property_blob(gold, diamond),
        6: _visual_blob(profession, name),
        7: pos_blob,
        9: bytes.fromhex(_EQUIP_TEMPLATE_HEX),   # equipment (v235 template)
        10: b"",                                 # empty array (present)
        11: b"",                                 # empty array (present)
        12: 10007,                               # scalar id (v235)
        13: _runtime_blob(hp, exp),
        14: bytes.fromhex(_TAG14_TEMPLATE_HEX),  # extra object (v235)
        15: 2,                # download = 2 -> IsFinishDownload = true
    }
    if skills:
        skill_blobs = [P.encode_skill_info(sid, lvl) for sid, lvl in skills]
        fields[8] = P._enc.encode_object_array(skill_blobs)
        fields[16] = 0        # skill_index: hard-dereferenced by InitData
    return P._enc.encode_object(fields)


def encode_character_aoi_blob(char_id: int, name: str, level: int,
                              pos_blob: bytes, profession: int = 0,
                              line_index: int = 0,
                              map_id: str = economy.MAIN_CITY_MAP,
                              exp: int = 0, hp: int = None,
                              comb_value: int = 0,
                              weapon_item_id: str = None,
                              refine: dict = None) -> bytes:
    """SprotoType.character_aoi blob for aoi_add (NOT SprotoType.character!).

    aoi_add_handler calls ObjInitPlayerData.InitData(character_aoi), which
    hard-dereferences visual, general, attribute_other, movement and
    runtime.attribute_all — at character_aoi's own wire tags. `weapon_item_id`
    (the equipped weapon's item id) makes the visual blob render the real
    equipped weapon mesh on the in-world character, not the base model weapon.
    """
    if hp is None:
        hp, _ = _char_stats(level, exp)
    return P._enc.encode_object({
        0: char_id,
        1: _visual_blob(profession, name, weapon_item_id),
        2: _general_blob(name, profession, line_index, map_id),
        3: _attribute_other_blob(hp, exp, level, comb_value, refine=refine),
        5: pos_blob,
        6: _runtime_blob(hp, exp),
    })


def encode_character_overview(row, visual_profession: int = None,
                              tutorial: int = 0, power: int = None) -> bytes:
    """SprotoType.character_overview for character_list / character_create.

    The client dereferences .general.profession, .attribute_other.level,
    .visual and .createtime on this type (CreateRoleRootLogic /
    ChooseRoleRootLogic), so all four sub-objects must be present.
    """
    profession = row["profession"] if visual_profession is None \
        else visual_profession
    return P._enc.encode_object({
        0: row["id"],
        1: _general_blob(row["name"], profession, tutorial=tutorial),
        2: _attribute_overview_blob(
            row["level"], power if power is not None else 32866),
        3: _visual_blob(profession, row["name"]),
        4: row["created_at"],
        5: 0,                 # forbidden
    })


def encode_aoi_add(player: WorldPlayer) -> bytes:
    """SprotoType.aoi_add.request {character(0)} — a character_aoi blob."""
    character = encode_character_aoi_blob(
        player.char_id, player.name, player.level, player.movement_blob(),
        profession=player.profession, line_index=player.line_index,
        map_id=player.map_id, weapon_item_id=player.weapon_item_id)
    return P._enc.encode_object({0: character})


def encode_aoi_update_move(player: WorldPlayer) -> bytes:
    move = P.encode_character_aoi_move(player.char_id, player.movement_blob(),
                                       player.walk)
    return P._enc.encode_object({0: move})


_TEMPLATE_DIR = Path(__file__).resolve().parent / "data"
_MY_PLAYER_TEMPLATE = (_TEMPLATE_DIR / "my_player_template.bin").read_bytes()
_MY_PLAYER_MOVEMENT = (_TEMPLATE_DIR / "my_player_movement.bin").read_bytes()


_QUALITY_POWER_BONUS = 0.15   # each quality point adds 15% of an item's power


QUALITY_SCORES = [0, 546, 3282, 19698, 118194, 709170]  # QualityData white..red


def compute_power(level: int, equip=None, profession: int = 0,
                  attrs: dict = None, refine: dict = None) -> tuple:
    """Return (combValue, hp) for a character.

    combValue is the sum of the equipped items' client-side combat values
    (GameItem.GetItemCombatVal replica in game_data.item_combat_value), so the
    character's total matches exactly the per-item power numbers the client
    shows in the equip window. hp is the real BaseLvData base plus the
    equipment's flat HP contributions. `attrs` maps item_id -> {quality,
    level, appraise, random_attri}; when absent the triples' quality field is
    used. `refine` maps REFINE_PART -> level (added to the combat attributes).
    """
    _attrs, comb = GD.character_attributes(level, profession, equip, attrs,
                                           refine=refine)
    return comb, _attrs["hp"]


def _split_object_array(blob: bytes) -> list:
    """Split a sproto object-array blob (u32 len + object, repeated) into elements."""
    out = []
    pos = 0
    while pos + 4 <= len(blob):
        n = struct.unpack_from("<I", blob, pos)[0]
        pos += 4
        out.append(blob[pos:pos + n])
        pos += n
    return out


def _patch_template_equip(template_arr: bytes, equip, attrs: dict) -> bytes:
    """Build character.equip (map<indexId, gameitem>) from the ACTUAL worn set.

    One gameitem element per worn slot — no phantom template leftovers for
    empty slots (those made the client think gear was worn that we don't have,
    so unequip hit the wrong item and the model showed stale parts).

    Each element clones the template element layout so every field the client
    dereferences stays valid (tags 2 bindflag, 4 flags, 7 parm), and rewrites
    the fields that matter:
      tag 0 indexId     = 10000 + slot  (the id the client echoes back on
                                        unequip_item; must match get_item_by_index)
      tag 1 itemId      = item id string (drives EquipData.ModelId -> model)
      tag 3 level       = enhance level
      tag 5 stack       = 1
      tag 6 quality     = quality tier
      tag 8 appraise    = 1  (so clicking a worn item shows take-off, not the
                             appraise prompt)
      tag 9 random_attri= the item's real random attributes (so the client's
                          GetItemCombatVal / appraised quality match the server)
    """
    elements = _split_object_array(template_arr)
    proto = elements[0] if elements else b""

    def _decode(obj: bytes) -> dict:
        f = {}
        if not obj:
            return f
        d = sproto.Decoder(obj)
        while True:
            t = d.next_tag()
            if t is None:
                break
            f[t] = d.value if d.value >= 0 else d.read_raw()
        return f

    base = _decode(proto)
    out = []
    for slot, item_id, q in equip:
        a = attrs.get(item_id, {})
        f = dict(base)
        f[0] = 10000 + int(slot)
        f[1] = str(item_id)
        f[2] = 1
        f[3] = int(a.get("level", 0))
        f[5] = 1
        f[6] = int(a.get("quality", q))
        f[8] = 1
        f[9] = P.encode_random_attri_map(a.get("random_attri") or [])
        out.append(P._enc.encode_object(f))
    return sproto.encode_object_array(out)


def _template_my_player(char_id: int, name: str, profession: int = 0,
                        pos: dict = None, level: int = None, power: int = None,
                        hp: int = None, equip=None, equip_attrs=None,
                        skills=None, download: int = None,
                        refine: dict = None,
                        guild_id: int = 0, guild_job: int = 0,
                        guild_name: str = "",
                        skill_positions: dict = None,
                        skill_index: int = 0) -> bytes:
    """v235 `my_player` blob from the captured working-server template.

    The client's ObjInitPlayerData.InitData dereferences general/visual/
    attribute_other/movement; a partial blob crashes the spawn handler. This
    starts from the repack server's exact 1453-byte blob and patches the
    identity (id, name), the profession (general + visual model/parts), the
    spawn position (movement) and download=2 (so the client marks the data
    download complete and stops re-showing the "Get Luxury Reward" panel).
    """
    import os as _os
    if _os.environ.get("ATG_RAW_TEMPLATE") == "1":
        return _MY_PLAYER_TEMPLATE
    d = sproto.Decoder(_MY_PLAYER_TEMPLATE)
    fields = {}
    while True:
        t = d.next_tag()
        if t is None:
            break
        fields[t] = d.value if d.value >= 0 else d.read_raw()

    def patch_sub(blob: bytes, updates: dict) -> bytes:
        dd = sproto.Decoder(blob)
        subs = {}
        while True:
            tt = dd.next_tag()
            if tt is None:
                break
            subs[tt] = dd.value if dd.value >= 0 else dd.read_raw()
        subs.update(updates)
        return P._enc.encode_object(subs)

    # Field map: 0=id 1=general 2=attribute_other 5=property 6=visual
    # 7=movement 8=skills 9=equip 10=badge 11=fashion 12=potion 13=runtime
    # 14=equip_enhance 15=download 16=skill_index.
    model_id, base = PROFESSION_MODELS.get(profession, PROFESSION_MODELS[0])
    fields[0] = char_id
    fields[1] = patch_sub(fields[1], {0: name, 1: profession})   # general
    # visual fields 5 (WeaponId) and 15 (WeaponItemId) are a MODEL NAME and an
    # item id respectively in the v235 client, and the spawn handler loads the
    # weapon mesh synchronously from the model name — writing a bare item id
    # there makes model loading fail and parks the loader at ~98%. Keep the
    # template's model name; the real equipped weapon id rides in the equip
    # list below and in aoi_update_attribute.
    vis = {0: name, 1: model_id}
    vis.update(_equip_visual_parts(equip, profession))
    fields[6] = patch_sub(fields[6], vis)                         # visual
    if pos is not None:
        p = P.encode_position(**pos)
        fields[7] = P._enc.encode_object({0: p, 1: p})           # movement
    if level is not None or power is not None or hp is not None:
        upd = {}
        if hp is not None:
            upd[0] = hp
        if level is not None:
            upd[2] = level
        if power is not None:
            upd[3] = power
        fields[2] = patch_sub(fields[2], upd)                    # attribute_other
    if skills is not None:
        if skill_positions:
            blobs = [P.encode_skill_info(
                sid, lvl, index_pos=skill_positions[int(sid)][0],
                index_pos2=skill_positions[int(sid)][1])
                for sid, lvl in skills]
        else:
            blobs = [P.encode_skill_info(sid, lvl) for sid, lvl in skills]
        fields[8] = sproto.encode_object_array(blobs)            # skills map
    if skill_index:
        fields[16] = int(skill_index)   # selected skill plan (1 or 2)
    if equip is not None:
        fields[9] = _patch_template_equip(fields[9], equip, equip_attrs or {})
    # attribute_other refine fields (9..12 part levels, 13 total) and guild
    # fields (6..8) are patched in so the client's refine window and guild
    # tag render the real saved state.
    ao = {6: guild_id, 7: guild_job, 8: guild_name or ""}
    if refine:
        try:
            pl = [int(refine.get(str(k), 0)) for k in (1, 2, 3, 4)]
        except (TypeError, ValueError):
            pl = [0, 0, 0, 0]
        ao.update({9: pl[0], 10: pl[1], 11: pl[2], 12: pl[3],
                   13: sum(pl)})
        fields[2] = patch_sub(fields[2], ao)
    elif guild_id or guild_name:
        fields[2] = patch_sub(fields[2], ao)
    fields[15] = 2 if download is None else int(download)  # 2 => IsFinishDownload
    return P._enc.encode_object(fields)


def encode_main_player_create(player: WorldPlayer,
                              skills: list = None, equip: list = None,
                              power: int = None, hp: int = None,
                              download: int = None,
                              equip_attrs: dict = None,
                              refine: dict = None,
                              guild_id: int = 0, guild_job: int = 0,
                              guild_name: str = "",
                              skill_positions: dict = None,
                              skill_index: int = 0) -> bytes:
    """main_player_create.request {character(0), movement(1)}.

    character is a full SprotoType.character blob. A partial one crashes the
    client's spawn handler and hangs the loading screen; this uses the
    captured working-server template patched with our id/name.
    """
    pos = P.encode_position(**player.pos)
    movement = P._enc.encode_object({0: pos, 1: pos})
    return P._enc.encode_object({
        0: _template_my_player(player.char_id, player.name,
                               player.profession, player.pos,
                               level=player.level, power=power, hp=hp,
                               equip=equip, equip_attrs=equip_attrs,
                               skills=skills, download=download,
                               refine=refine, guild_id=guild_id,
                               guild_job=guild_job, guild_name=guild_name,
                               skill_positions=skill_positions,
                               skill_index=skill_index),
        1: movement,
    })
