"""Real game content extracted from the APK's `Bundle/Data/Data.bundle`.

Everything here is recovered data, not invention:

* Cars — `CarData` table (7 buyable vehicles + the guild-boss placeholder
  cars 900101+). Names/descriptions are string-table keys resolved to the
  official English localization (North Star, Bison, Conqueror, Thunder,
  Night Walker, Golden King + the Christmas special).
* Weapons — `EquipData` table rows with Position=0, Job=-1. There are three
  weapon classes (the client's `WeaponType`): 0 = Batfighter (械斗, bat),
  1 = Boxer (拳击, fists), 2 = Gunner (枪手, gun) — one per playable
  profession. Each class has 8 tiers (`Class` column 1..8) plus event
  variants; BaseSkills 101-104/201-204/301-304 are the profession's skill
  set (normal attack x3 + dodge).
* Professions — the client's character create offers exactly three
  (string table 100128-100130): Batfighter, Boxer, Gunner. The profession
  value sent in `character_create.general` field 2 selects the weapon class.
* Items — `ItemData` table subset with prices: health potions (定值-血药),
  percent potions, revive potion (复活药), stamina potions (药剂), car
  exchange vouchers (汽车兑换券), sweep/exp/gold tickets, rename card.

Localizations from the client string table:
  101410 North Star  101411 Bison  101412 Conqueror  101413 Thunder
  101414 Night Walker 101415 Golden King 101428 Christmas car
  100128 Batfighter  100129 Boxer  100130 Gunner
"""

# --- professions -------------------------------------------------------------
# value sent in character_create.general field 2 -> weapon class
PROFESSIONS = {
    0: {"name": "Batfighter", "weapon_type": 0, "model": "XD",
        "skills": [101, 102, 103, 104]},
    1: {"name": "Boxer", "weapon_type": 1, "model": "QJ",
        "skills": [201, 202, 203, 204]},
    2: {"name": "Gunner", "weapon_type": 2, "model": "NQS",
        "skills": [301, 302, 303, 304]},
}

# --- cars (real CarData rows) ------------------------------------------------
# id -> {"name", "item" (voucher item), "hp", "atk", "speed", "accel", "model"}
CARS = {
    1001: {"name": "North Star",  "item": 9301, "hp": 20000, "atk": 2400,
           "speed": 15, "accel": 2400, "model": "DJ_Car_01"},
    1002: {"name": "Thunder",     "item": 9303, "hp": 20000, "atk": 2700,
           "speed": 16, "accel": 2700, "model": "DJ_Car_03"},
    1003: {"name": "Conqueror",   "item": 9304, "hp": 25000, "atk": 3000,
           "speed": 18, "accel": 3000, "model": "DJ_Car_04"},
    1004: {"name": "Bison",       "item": 9302, "hp": 40000, "atk": 3300,
           "speed": 15, "accel": 3300, "model": "DJ_Car_02"},
    1005: {"name": "Night Walker", "item": 9305, "hp": 25000, "atk": 3600,
           "speed": 20, "accel": 3600, "model": "DJ_Car_05"},
    1006: {"name": "Golden King", "item": 9306, "hp": 35000, "atk": 4000,
           "speed": 20, "accel": 4000, "model": "DJ_Car_06"},
    1007: {"name": "Christmas Sleigh", "item": 9307, "hp": 20000,
           "atk": 3150, "speed": 17, "accel": 3150,
           "model": "DJ_Car_shengDanJie_01"},
    1008: {"name": "North Star GT", "item": 9301, "hp": 10000, "atk": 2400,
           "speed": 16, "accel": 2400, "model": "DJ_Car_101"},
}

# --- weapons (real EquipData rows, Position=0 Job=-1) -------------------------
# id -> {"name", "class" (weapon class 0/1/2), "tier" (1..8), "atk", "skills"}
# The BaseSkills column is the tier's skill group; attack uses the BSValue
# (Basestatus 1001 = attack) column.
def _weapons():
    out = {}
    # (wtype, tier, voucher-drop id offset, atk) recovered per class:
    # tier attack values from BSValue: 180, 300, 486, 732, 1044, 1416, 1848, 2340
    tier_atk = {1: 180, 2: 300, 3: 486, 4: 732, 5: 1044, 6: 1416, 7: 1848,
                8: 2340}
    names = {
        0: "Bat",      # LVLn武器 (械斗)
        1: "Fists",    # LVLn武器 (拳击)
        2: "Gun",      # LVLn武器 (枪手)
    }
    for wtype in (0, 1, 2):
        for tier in range(1, 9):
            # real EquipData ids: 10001/10101/.../10701 (wtype 0),
            # 20001/20101/.../20701 (wtype 1), 30001/.../30701 (wtype 2)
            item_id = (wtype + 1) * 10000 + (tier - 1) * 100 + 1
            out[item_id] = {
                "name": "%s Weapon Lv.%d" % (names[wtype], tier),
                "class": wtype, "tier": tier, "atk": tier_atk[tier],
                "skills": [(wtype + 1) * 100 + k for k in (1, 2, 3, 4)],
                "slot": 0,
                "equip_type": 2,       # ItemData type 2 = equipment
            }
    return out


WEAPONS = _weapons()


# --- full EquipData / QualityData / EquipmentUpgradeData tables ---------------
# Extracted verbatim from the v1.19 APK Data.bundle into
# server/data/equip_tables.json (see tools/extract_equip_tables.py).
#   equip:    item_id -> [job, position, basestatus, bsv, status1, es1v,
#                         status2, es2v, exstatus, exv, qualityid]
#   quality:  qualityid -> [[equipQualityScore, modulus*10000] per quality 0..5]
#   upgrade:  position -> {level: [k1..k4 (bat), qj1..4, nq1..4]}
_EQUIP_TABLES = None


def equipment_tables() -> dict:
    """Lazy-load the real EquipData/QualityData/Upgrade tables from JSON."""
    global _EQUIP_TABLES
    if _EQUIP_TABLES is None:
        import json
        from pathlib import Path
        _path = Path(__file__).resolve().parent / "data" / "equip_tables.json"
        _EQUIP_TABLES = json.loads(_path.read_text("utf-8"))
    return _EQUIP_TABLES


def _armor() -> dict:
    """All non-weapon equipment (helmet/chest/leggings/belt/necklace) from the
    real EquipData rows (Position 1..5). Standard numeric ids only; event /
    variant rows with string ids are ignored here (they are still present in
    the raw `equip` table for the combat-value math)."""
    tables = equipment_tables()
    out = {}
    slot_names = {1: "Helmet", 2: "Chest", 3: "Leggings", 4: "Belt", 5: "Necklace"}
    for iid, row in tables["equip"].items():
        if not str(iid).isdigit():
            continue
        iid = int(iid)
        position = row.get("position", 0)
        if position == 0:              # slot 0 is the weapon (WEAPONS)
            continue
        slot = int(position)
        # standard class ids: base (10000/20000/30000) + (tier-1)*100 + slot
        if not (10001 <= iid <= 30706) or (iid % 100) not in (2, 3, 4, 5, 6):
            continue
        tier = ((iid - slot) % 10000) // 100 + 1
        out[iid] = {
            "name": "%s Lv.%d" % (slot_names.get(slot, "Armor"), tier),
            "slot": slot,
            "job": int(row.get("job", -1)),
            "tier": tier,
            "equip_type": 2,           # ItemData type 2 = equipment
        }
    return out


ARMOR = _armor()


# Profession weapon class the character's equipment must live in. Weapons carry
# Job=-1 with WeaponType 0/1/2 as the actual class; armor rows have Job set.
# map from (equip slot) -> slot container type on the client (ITEM_CONTAINER_TYPE)
EQUIP_SLOT_NAMES = {0: "weapon", 1: "helmet", 2: "chest", 3: "leggings",
                    4: "belt", 5: "necklace"}


def combat_weight(profession: int) -> dict:
    """GameDefine.ATTRIBUTE_COMBAT_VAL_DIC_* — per-class weight of each
    attribute id in the item/character combat-value formula."""
    return _COMBAT_WEIGHT.get(profession, _COMBAT_WEIGHT[0])


_COMBAT_WEIGHT = {
    # Batfighter (XD) — GameDefine.ATTRIBUTE_COMBAT_VAL_DIC_XD
    0: {1001: 16.0, 1002: 1.0, 1003: 11.0, 1004: 2.0, 1005: 5.5, 1006: 10.0,
        1007: 10.0, 1008: 5.0, 1009: 5.0, 1012: 5.0, 1013: 5.0,
        2001: 5.0, 2002: 5.0, 2003: 5.0, 2004: 5.0, 2005: 5.0, 2006: 5.0,
        2007: 5.0, 2008: 5.0, 2009: 5.0, 2012: 5.0, 2013: 5.0},
    # Boxer (QJ) — ATTRIBUTE_COMBAT_VAL_DIC_QJ
    1: {1001: 20.0, 1002: 1.0, 1003: 12.0, 1004: 1.0, 1005: 6.0, 1006: 5.0,
        1007: 10.0, 1008: 5.0, 1009: 5.0, 1012: 5.0, 1013: 5.0,
        2001: 5.0, 2002: 5.0, 2003: 5.0, 2004: 5.0, 2005: 5.0, 2006: 5.0,
        2007: 5.0, 2008: 5.0, 2009: 5.0, 2012: 5.0, 2013: 5.0},
    # Gunner (NQS) — ATTRIBUTE_COMBAT_VAL_DIC_NQS
    2: {1001: 7.0, 1002: 1.0, 1003: 7.4, 1004: 3.0, 1005: 3.7, 1006: 15.0,
        1007: 10.0, 1008: 5.0, 1009: 5.0, 1012: 5.0, 1013: 5.0,
        2001: 5.0, 2002: 5.0, 2003: 5.0, 2004: 5.0, 2005: 5.0, 2006: 5.0,
        2007: 5.0, 2008: 5.0, 2009: 5.0, 2012: 5.0, 2013: 5.0},
}

# --- item combat value (replicas of GameItem/EquipData math) ------------------
# The client computes an item's displayed combat value itself
# (GameItem.GetItemCombatVal) from the item's EquipData base attributes,
# the QualityData modulus for its quality and the EquipmentUpgradeData K
# values for its upgrade level. The server mirrors it so the character's
# combValue (attribute_other.combValue) equals the sum of the equipped
# items' combat values the client shows.


def equip_row(item_id):
    """Raw EquipData dict for an item id or None.

    Keys: name, job, position, basestatus, bsv, status1, es1v, status2,
    es2v, exstatus, exv, qualityid, weapon_type, class, upgrade_max.
    """
    return equipment_tables()["equip"].get(str(item_id))


def _quality_rows(quality_id) -> list:
    """The 6 QualityData tiers (white..red) for an EquipData.QualityID."""
    return equipment_tables()["quality"].get(str(quality_id), [])


def _quality_modulus(quality_id, item_quality: int) -> float:
    """QualityData.ModulusVal for a quality tier (white..red)."""
    rows = _quality_rows(quality_id)
    if not rows or item_quality < 0 or item_quality >= len(rows):
        return 1.0
    return rows[item_quality]["Modulus"] / 10000.0


def _attr_class(row) -> int:
    """Class column for EquipmentUpgradeData K values: Job, or WeaponType for
    weapons (weapons carry Job == -1)."""
    job = int(row.get("job", -1))
    return int(row.get("weapon_type", 0)) if job == -1 else job


def _upgrade_k(item_id, row, quality_value_idx: int, item_level: int) -> float:
    """K * itemLevel from EquipmentUpgradeData for the item's class+quality.

    EquipmentUpgradeData.GetEquipKByQuality: job 0 -> ParameterK1..4,
    job 1 -> QJParameterK1..4, job 2 -> NQParameterK1..4 (K is stored /100).
    """
    if item_level <= 0 or not (0 <= quality_value_idx <= 3):
        return 0.0
    lv_rows = equipment_tables()["upgrade"].get(
        str(row.get("position", 0)), {})
    krow = lv_rows.get(str(item_level))
    if not krow:
        return 0.0
    cls = _attr_class(row)
    base_idx = 8 if cls == 2 else (4 if cls == 1 else 0)
    return krow[base_idx + quality_value_idx] / 100.0 * item_level


def attribute_value_by_quality_and_level(item_id, quality_value_idx: int,
                                         item_quality: int,
                                         item_level: int) -> int:
    """EquipData.GetAttrValByQualityAndLevel replica.

    Returns floor(baseValue * qualityModulus + K * itemLevel) — one floor, as
    the client's `Mathf.FloorToInt(base + k * level)`. `quality_value_idx` is
    0..3 for [Basestatus, Status1, Status2, ExStatus].
    """
    row = equip_row(item_id)
    if row is None or not (0 <= quality_value_idx <= 3):
        return 0
    values = [row.get("bsv", 0), row.get("es1v", 0),
              row.get("es2v", 0), row.get("exv", 0)]
    modulus = _quality_modulus(row.get("qualityid", ""), item_quality)
    base = values[quality_value_idx] * modulus
    k = _upgrade_k(item_id, row, quality_value_idx, item_level)
    return int(base + k)


def get_base_attribute_ids(item_id) -> list:
    """List of (qualityValueIdx, attributeId) for [Basestatus, Status1,
    Status2, ExStatus] — EquipData.GetBaseAttCount order."""
    row = equip_row(item_id)
    if row is None:
        return []
    ids = [row.get("basestatus", 0), row.get("status1", 0),
           row.get("status2", 0), row.get("exstatus", 0)]
    return [(i, attid) for i, attid in enumerate(ids) if attid != 0]


def equip_base_attributes(item_id, quality: int, item_level: int = 0) -> list:
    """Flat (attributeId, value) contributions of an item's base attributes."""
    return [(attid, attribute_value_by_quality_and_level(
                item_id, i, quality, item_level))
            for i, attid in get_base_attribute_ids(item_id)]


def item_combat_value(item_id, quality: int, item_level: int,
                      appraise: int = 0, random_attri=None,
                      profession: int = 0) -> int:
    """GameItem.GetItemCombatVal replica for EQUIP items.

    Sums base attribute values * the class combat weight; non-weapons
    (Position != 0) also add their random attributes' values. The item's
    effective quality is the appraised score when IsAppraise, else the raw
    quality field.
    """
    row = equip_row(item_id)
    if row is None:
        return 0
    weights = combat_weight(profession)
    eff_quality = quality
    if appraise == 1:
        eff_quality = _appraised_quality(item_id, random_attri)
    total = 0.0
    for qidx, attid in get_base_attribute_ids(item_id):
        val = attribute_value_by_quality_and_level(
            item_id, qidx, eff_quality, item_level)
        total += val * weights.get(attid, 0.0)
    if random_attri and int(row.get("position", 0)) != 0:   # weapons skip random
        for entry in random_attri:
            total += (int(entry.get("value", 0))
                      * weights.get(int(entry.get("id", 1001)), 0.0))
    return int(total)


def _appraised_quality(item_id, random_attri) -> int:
    """GameItem.GetQualityByScore replica: sum each random attribute's
    AttInitialScore for its quality tier, then bucket against the
    EquipQualityScore thresholds of the item's QualityID."""
    row = equip_row(item_id)
    if row is None:
        return 0
    qrows = _quality_rows(row.get("qualityid", ""))
    if not qrows:
        return 0
    score = 0
    for entry in (random_attri or []):
        q = int(entry.get("quality", 0))
        if 0 <= q < len(qrows):
            score += qrows[q]["AttInitialScore"]
    last = len(qrows) - 1
    for i, qr in enumerate(qrows):
        if score < qr["EquipQualityScore"]:
            return i - 1 if i > 0 else 0
        if i == last:
            return i
    return 0


def get_star_by_score(item_id) -> int:
    """GameItem.GetStarByScore for EQUIP items: Class - 1 (the item tier)."""
    row = equip_row(item_id)
    if row is None:
        return 0
    cls = int(row.get("class", 0))
    return cls - 1 if cls >= 1 else 0


_ATTR_FIELD = {1001: "atk", 1002: "hp", 1003: "def", 1004: "hit",
               1005: "dge", 1006: "cri", 1007: "res"}


def base_stats(level: int, profession: int = 0) -> dict:
    """Real BaseLvData row for a level, keyed by the client attribute ids."""
    base = equipment_tables().get("base", {})
    r = base.get(str(level)) or base.get(str(level - 1)) or base.get("1") or {}
    suffix = {0: "XD", 1: "QJ", 2: "NQ"}.get(profession, "XD")
    return {
        "power": int(r.get("RecomPower", 0)),
        "exp": int(r.get("Exp", 0)),
        "atk": int(r.get("ATK" + suffix, 0)),
        "hp": int(r.get("HP" + suffix, 0)),
        "def": int(r.get("DEF" + suffix, 0)),
        "hit": int(r.get("HIT" + suffix, 0)),
        "dge": int(r.get("DGE" + suffix, 0)),
        "cri": int(r.get("CRI" + suffix, 0)),
        "res": int(r.get("RES" + suffix, 0)),
    }


def character_attributes(level: int, profession: int, equip, attrs: dict,
                         refine: dict = None):
    """Aggregate the character's combat attributes from BaseLvData plus every
    equipped item's base + random attribute contributions and the permanent
    refine (equip-strengthen) bonuses.

    `refine` maps REFINE_PART -> level (accessory parts 1..4); each unlocked
    part adds its RefineData Stat/Value rows (what the client displays in the
    refine window).

    Returns (attrs, comb_value) where attrs holds atk/hp/def/hit/dge/cri/res
    and comb_value equals the sum of the per-item GameItem.GetItemCombatVal
    values (what the client shows as each item's power, and their total).
    """
    s = base_stats(level, profession)
    out = {"atk": s["atk"], "hp": s["hp"], "def": s["def"],
           "hit": s["hit"], "dge": s["dge"], "cri": s["cri"],
           "res": s["res"]}
    comb = 0
    attrs = attrs or {}
    for _slot, item_id, q in (equip or []):
        a = attrs.get(item_id, {})
        qq = int(a.get("quality", q))
        lvl = int(a.get("level", 0))
        ra = a.get("random_attri") or None
        comb += item_combat_value(item_id, qq, lvl,
                                  appraise=int(a.get("appraise", 0)),
                                  random_attri=ra, profession=profession)
        for attid, val in equip_base_attributes(item_id, qq, lvl):
            f = _ATTR_FIELD.get(attid)
            if f:
                out[f] += val
        for entry in (ra or []):
            f = _ATTR_FIELD.get(int(entry.get("id", 0)))
            if f:
                out[f] += int(entry.get("value", 0))
    for rp, rlv in (refine or {}).items():
        rd = refine_data(int(rp), int(rlv), profession)
        if not rd:
            continue
        for i in (1, 2, 3, 4):
            stat, val = rd.get("Stat%d" % i), rd.get("Value%d" % i)
            if not stat:
                continue
            f = _ATTR_FIELD.get(int(stat))
            if f:
                out[f] += int(val or 0)
    return out, comb


def item_level_power(level: int) -> int:
    """BaseLvData.RecomPower — the real recommended combat power per level."""
    base = equipment_tables().get("base", {})
    r = base.get(str(level)) or base.get(str(level - 1)) or base.get("1") or {}
    return int(r.get("RecomPower", 0))


# --- full content tables (game_tables.json) ----------------------------------
# The v1.19 Data.bundle also ships ItemData / RefineData / ShowRewardData /
# LevelRewardData / Localization ... parsed into server/data/game_tables.json
# by tools/extract_data_tables.py (previously generated but never loaded).

_GAME_TABLES = None


def game_tables() -> dict:
    """Lazy-load the real content tables from game_tables.json."""
    global _GAME_TABLES
    if _GAME_TABLES is None:
        import json
        from pathlib import Path
        _path = Path(__file__).resolve().parent / "data" / "game_tables.json"
        _GAME_TABLES = json.loads(_path.read_text("utf-8"))
    return _GAME_TABLES


_LOCALE = None


def _localization() -> dict:
    global _LOCALE
    if _LOCALE is None:
        _LOCALE = game_tables().get("Localization", {})
    return _LOCALE


def localize(text) -> str:
    """Resolve a `#{NNNNN}` localization reference to the real Chinese label.

    ItemData.Name is a dictionary key ("#{401001}" -> "钞票"), so any place we
    surface a real item name must go through this.
    """
    if isinstance(text, str):
        if text.startswith("#{") and text.endswith("}"):
            return _localization().get(text[2:-1], text)
        return text
    return text


_ITEM_TABLE = None


def item_table() -> dict:
    """Indexed ItemData rows: item_id -> real field dict."""
    global _ITEM_TABLE
    if _ITEM_TABLE is None:
        _ITEM_TABLE = {}
        for r in game_tables().get("ItemData", []):
            try:
                iid = int(r.get("ID"))
            except (TypeError, ValueError):
                continue
            _ITEM_TABLE[iid] = r
    return _ITEM_TABLE


def real_item_name(item_id) -> str:
    """Real localized item name ('' when the id is unknown)."""
    r = item_table().get(int(item_id))
    if not r:
        return ""
    return localize(r.get("Name", ""))


_REFINE_BY_KEY = None


def refine_rows() -> dict:
    """(profession, part, refine_level) -> RefineData row.

    The client's GetRefineDataByPartLevelPRO selects by Job == profession and
    Lv == level within one Part (DataManager.cs ~1023)."""
    global _REFINE_BY_KEY
    if _REFINE_BY_KEY is None:
        _REFINE_BY_KEY = {}
        for r in game_tables().get("RefineData", []):
            try:
                key = (int(r.get("Job", -1)),
                       int(r.get("Part", -1)),
                       int(r.get("Lv", -1)))
            except (TypeError, ValueError):
                continue
            _REFINE_BY_KEY[key] = r
    return _REFINE_BY_KEY


def refine_data(part: int, level: int, profession: int = 0):
    """RefineData row for a part at a refine level (None when out of range)."""
    return refine_rows().get((profession, part, level))


_BADGE_BY_ID = None


def badge_rows() -> dict:
    """BadgeData table keyed by badge item id (string-form ids like 50001)."""
    global _BADGE_BY_ID
    if _BADGE_BY_ID is None:
        _BADGE_BY_ID = {}
        for r in game_tables().get("BadgeData", []):
            iid = r.get("ID")
            if iid:
                _BADGE_BY_ID[str(iid)] = r
    return _BADGE_BY_ID


def show_reward(reward_id) -> list:
    """ShowRewardData bundle -> [(item_id, quality, count)] for non-empty rows.

    A reward packet id (e.g. a LevelRewardData reward) expands into the
    item stack list the client displays in its reward-window gameobject."""
    for r in game_tables().get("ShowRewardData", []):
        if str(r.get("ID", "")) != str(reward_id):
            continue
        out = []
        for i in range(1, 9):
            item = r.get("Item%d" % i)
            if not item:
                continue
            try:
                out.append((item, r.get("Quality%d" % i) or "",
                            int(r.get("ItemCount%d" % i) or 0)))
            except (TypeError, ValueError):
                pass
        return out
    return []


# --- consumables & goods (real ItemData rows with prices) ---------------------
# id -> {"name", "type", "heal"/"effect", "price"} (price from ItemData; the
# voucher/kit items were paid with the premium currency in the original shop)
ITEMS = {
    9001: {"name": "Health Potion S", "type": "consumable", "heal": 500,
           "price": 5},
    9002: {"name": "Health Potion M", "type": "consumable", "heal": 1500,
           "price": 10},
    9003: {"name": "Health Potion L", "type": "consumable", "heal": 3000,
           "price": 20},
    9004: {"name": "Percent Health Potion 1", "type": "consumable",
           "heal_pct": 20, "price": 100},
    9005: {"name": "Percent Health Potion 2", "type": "consumable",
           "heal_pct": 40, "price": 100},
    9006: {"name": "Percent Health Potion 3", "type": "consumable",
           "heal_pct": 60, "price": 100},
    9011: {"name": "Revive Potion", "type": "consumable", "revive": 1,
           "price": 100},
    9501: {"name": "Stamina Potion - HP", "type": "consumable", "buff": "hp",
           "price": 1},
    9502: {"name": "Stamina Potion - ATK", "type": "consumable",
           "buff": "atk", "price": 1},
    9503: {"name": "Stamina Potion - DEF", "type": "consumable", "buff": "def",
           "price": 1},
    9201: {"name": "Sweep Ticket", "type": "ticket", "price": 1},
    9202: {"name": "EXP Ticket", "type": "ticket", "price": 1},
    9203: {"name": "Gold Ticket", "type": "ticket", "price": 1},
    9204: {"name": "Equip Ticket", "type": "ticket", "price": 1},
    9205: {"name": "Street Race Ticket", "type": "ticket", "price": 1},
    5024: {"name": "Rename Card", "type": "consumable", "rename": 1,
           "price": 1},
    5026: {"name": "World Chat Mic", "type": "consumable", "chat": 1,
           "price": 1},
    # car exchange vouchers (real items; cars are exchanged from these)
    9301: {"name": "Car Voucher 1 (North Star)", "type": "car_voucher",
           "car": 1001, "price": 1888},
    9302: {"name": "Car Voucher 4 (Bison)", "type": "car_voucher",
           "car": 1004, "price": 1888},
    9303: {"name": "Car Voucher 2 (Thunder)", "type": "car_voucher",
           "car": 1002, "price": 5888},
    9304: {"name": "Car Voucher 3 (Conqueror)", "type": "car_voucher",
           "car": 1003, "price": 5888},
    9305: {"name": "Car Voucher 5 (Night Walker)", "type": "car_voucher",
           "car": 1005, "price": 1888},
    9306: {"name": "Car Voucher 6 (Golden King)", "type": "car_voucher",
           "car": 1006, "price": 0},
    9307: {"name": "Car Voucher 7 (Christmas)", "type": "car_voucher",
           "car": 1007, "price": 0},
}

# --- skills (real SkillData: per-class 3 attacks + 1 dodge) -------------------
SKILLS = {
    101: {"name": "Bat Combo", "class": 0, "damage": 8, "cd": 1.0},
    102: {"name": "Bat Combo", "class": 0, "damage": 8, "cd": 1.0},
    103: {"name": "Bat Combo", "class": 0, "damage": 12, "cd": 1.0},
    104: {"name": "Roll", "class": 0, "damage": 0, "cd": 3.0, "dodge": 1},
    201: {"name": "Straight Punch", "class": 1, "damage": 8, "cd": 1.0},
    202: {"name": "Straight Punch", "class": 1, "damage": 8, "cd": 1.0},
    203: {"name": "Straight Punch", "class": 1, "damage": 12, "cd": 1.0},
    204: {"name": "Sidestep", "class": 1, "damage": 0, "cd": 3.0, "dodge": 1},
    301: {"name": "Snap Shot", "class": 2, "damage": 8, "cd": 1.0},
    302: {"name": "Snap Shot", "class": 2, "damage": 8, "cd": 1.0},
    303: {"name": "Snap Shot", "class": 2, "damage": 12, "cd": 1.0},
    304: {"name": "Backroll", "class": 2, "damage": 0, "cd": 3.0, "dodge": 1},
}

# Weapon signature skills — SkillData rows whose TeamID == 1 are each
# profession's signature weapon attack (旋风斩 / 连拳 / 丢雷). The groups
# progress with weapon tier: the base 105/205/305 set, then the 10001/20001/
# 30001 sets, then the 11xxx/12xxx/13xxx labeled sets. Higher tiers reuse the
# highest observed group.
WEAPON_SKILL_GROUPS = {
    0: [105, 10001, 11001, 12001, 13001],
    1: [205, 20001, 21001, 22001, 23001],
    2: [305, 30001, 31001, 32001, 33001],
}


def weapon_skill_id(weapon_id: int) -> str:
    """Signature SkillData id a weapon carries on its random attributes.

    The item-info panel (ItemInfoSubRootLogicNew.ShowOtherEquipInfo) only
    displays a weapon's skills when random_attri.skillId is non-empty, so
    every weapon needs one such entry (the TeamID-1 attack of its tier).
    """
    w = WEAPONS.get(int(weapon_id))
    if not w:
        return ""
    group = WEAPON_SKILL_GROUPS.get(w["class"]) or WEAPON_SKILL_GROUPS[0]
    tier = max(1, int(w.get("tier", 1)))
    return str(group[min(tier - 1, len(group) - 1)])


# The three base combo attacks (X1/X2/X3) per profession.
_COMBO_SKILLS = {101, 102, 103, 201, 202, 203, 301, 302, 303}
# The profession dodge/roll skill (X4).
_DODGE_SKILLS = {104, 204, 304}


def build_skill_positions(skill_ids, persisted_pos=None) -> dict:
    """Map skill ids to (indexPos, indexPos2) for the skill bar/book.

    Values replicate the captured v235 dev template's `character.skills`
    (field 8): the three combo attacks X1/X2/X3 get indexPos 0 (they never
    occupy a bar slot — the big attack button is the combo chain driven by
    SkillData.NextSkill, not a bar slot; indexPos 0 is also below the
    skill-book threshold so innate combo skills never clutter Chara/Skills),
    the dodge X4 gets indexPos 3 (bar slot 0, the "S" button) and a learned
    weapon signature skill gets indexPos 4 (bar slot 1).

    ObjMainPlayer.UpdateSkillIdList: index 3 -> bar slot 0, 4..6 -> slots
    1..3, 7..9 -> plan-2 slots, everything else is off the bar.
    SkillInfoRootLogic.ResetBtn: index > 3 -> skill-book row (indexPos2 - 5);
    index == 0 -> Chara/Skills use-slot 0. indexPos2 also orders
    CharacterSkillData (first entry starts the combo).
    """
    out = {}
    book_row = 5
    # The client's SkillInfoRootLogic.ResetBtn does
    # SkillBtnLogicList[CharacterSkillData[i].Index2 - 5] for every skill
    # with Index > 3, with no bounds check, and the book grid holds a fixed
    # number of rows. So Index2 MUST stay within [5, 5 + book_size), or the
    # Chara/Skills tab throws IndexOutOfRange and freezes input.
    _BOOK_ROWS = 6
    for raw in skill_ids:
        sid = int(raw)
        if sid in _DODGE_SKILLS:
            out[sid] = (3, 1)
        elif sid in _COMBO_SKILLS:
            out[sid] = (0, 0)
        else:
            # weapon signature skill: bar slot 1, book row (book_row - 5).
            # Beyond the book grid, drop to (0, 0) instead of overflowing.
            out[sid] = (4, book_row) if book_row < 5 + _BOOK_ROWS else (0, 0)
            if book_row < 5 + _BOOK_ROWS:
                book_row += 1
    if persisted_pos:
        for sid, pos in persisted_pos.items():
            s = int(sid)
            if s not in out:
                continue
            p = int(pos)
            if p in (4, 5, 6, 7, 8, 9):
                out[s] = (p, out[s][1])     # dragged onto a bar slot
            elif p == 10 and out[s][0] != 0:
                # pos 10 = "moved off the bar into the skill book". indexPos
                # goes to 10 (off the bar) and the book grid is indexed by
                # (Index2 - 5), so Index2 MUST be a valid book row. Legacy
                # saves carried pos=10 on every skill including the combos;
                # combos keep index 0 (innate, never on bar/book). The DB
                # migration rewrites 10 -> -1; this guards leftover rows.
                if out[s][1] < 5:
                    out[s] = (10, book_row) if book_row < 5 + _BOOK_ROWS \
                        else (10, 5)
                    if book_row < 5 + _BOOK_ROWS:
                        book_row += 1
                else:
                    out[s] = (10, out[s][1])
    return out

# --- guild battle (real GuildBattleData row 1501) ----------------------------
# map 1501, 10 entries per guild, 1800s survival duration, weekly schedule:
# round 1 signup/siege weekday 5, round 2 weekday 6, round 3 (final) weekday 7,
# battle windows start at 70200/73800 minutes-of-week (19:30 UTC-8 style times
# encoded as seconds-of-week in the client's convention).
GUILD_BATTLE = {
    "copy_id": 1501,
    "map_id": "1501",
    "max_members": 10,
    "duration": 1800,
    "wait_close": 10,
    "guess_item": 1002,          # gold-bar betting (guild_battle_guess)
    "guess_amount": 200,
    "guess_win": 500,
    # weekly schedule (client convention: weekday 1..7 = Mon..Sun; the time
    # value is seconds-of-day: 70200 = 19:30, 73800 = 20:30)
    #   signup/filter: weekday 5 at 19:30; battles: weekdays 5/6/7 at 19:30/20:30
    "rounds": [
        {"weekday": 5, "start": 70200},
        {"weekday": 6, "start": 73800},
        {"weekday": 7, "start": 73800},
    ],
    "rewards": {1: 37001, 2: 37002, 3: 37003},   # top-3 reward drop ids
}
