"""Protocol handlers — the revival server's game logic.

Implements the login flow from docs/protocol.md §8:
    update_game_server -> visitor / verfiy -> login -> character_list ->
    character_create -> character_pick -> map_ready -> enter_map ->
    move / chat / heart_beat / leave_game
"""

import asyncio
import json
import logging
import random
import time
from pathlib import Path

from . import config
from . import economy
from . import game_data as GD
from . import protocol as P
from . import sproto
from . import world as W
from .session import Session
from .handlers_pvp import PvpHandlersMixin
from .handlers_wild import WildHandlersMixin
from .handlers_guild_battle import GuildBattleHandlersMixin

log = logging.getLogger("atg.handlers")

# Captured from the working repack server's world-entry burst (type 614/641/
# 692/611/592/... pushes that surround enter_map(503)/main_player_create(504)).
# The v235 client expects these data pushes at world entry; mirroring them
# verbatim keeps our entry byte-compatible. entry = [type, body_hex].
_WORLD_ENTRY_PUSHES = json.loads(
    (Path(__file__).resolve().parent / "data" / "dev_worldentry.json").read_text())

# verfiy response states (observed in client LoginRootLogic)
VERIFY_OK = 0
VERIFY_NEW_ACCOUNT = 2


class Handlers(PvpHandlersMixin, WildHandlersMixin,
               GuildBattleHandlersMixin):
    """Registry of tag -> async handler(session, msg)."""

    def __init__(self, server) -> None:
        self.server = server
        self.map = {
            P.UPDATE_GAME_SERVER: self.h_update_game_server,
            P.VISITOR: self.h_visitor,
            P.FACEBOOK_LINK: self.h_facebook_link,
            P.FACEBOOK_UNLINK: self.h_facebook_unlink,
            P.VERFIY: self.h_verfiy,
            P.LOGIN: self.h_login,
            P.CHARACTER_LIST: self.h_character_list,
            P.CHARACTER_CREATE: self.h_character_create,
            P.CHARACTER_PICK: self.h_character_pick,
            P.MAP_READY: self.h_map_ready,
            P.ENTER_MAP: self.h_enter_map,
            P.MOVE: self.h_move,
            P.CHAT: self.h_chat,
            P.REQ_OFFLINE_CHAT: self.h_req_offline_chat,
            P.HEART_BEAT: self.h_heart_beat,
            P.LEAVE_GAME: self.h_leave_game,
            P.REFRESH_ONLINE_STATE: self.h_refresh_online_state,
            P.UPDATE_CLIENT_STATE: self.h_update_client_state,
            P.GAME_CHECK: self.h_game_check,
            P.RETRIEVE_ACCOUNT: self.h_retrieve_account,
            # missions + items
            P.ACCEPT_MISSION: self.h_accept_mission,
            P.COMPLETE_MISSION: self.h_complete_mission,
            P.ABANDON_MISSION: self.h_abandon_mission,
            P.USE_ITEM: self.h_use_item,
            P.SELL_ITEM: self.h_sell_item,
            # shop
            P.ASK_SHOP_LIST: self.h_ask_shop_list,
            P.BUY_SHOP_ITEM: self.h_buy_shop_item,
            # inventory / equipment
            P.EQUIP_ITEM: self.h_equip_item,
            P.UNEQUIP_ITEM: self.h_unequip_item,
            P.EQUIP_APPRAISE: self.h_equip_appraise,
            P.EQUIP_REFINE: self.h_equip_refine,
            P.EQUIP_BADGE: self.h_equip_badge,
            P.UNEQUIP_BADGE: self.h_unequip_badge,
            P.BADGE_MERGE: self.h_badge_merge,
            P.EQUIP_INHERT: self.h_equip_inhert,
            P.EQUIP_FASHION_ITEM: self.h_equip_fashion,
            P.UNEQUIP_FASHION_ITEM: self.h_unequip_fashion,
            P.OPEN_ITEM_PACKAGE: self.h_open_item_package,
            P.REQUEST_UPDATE_STORAGEPACK: self.h_request_update_storagepack,
            P.PUT_ITEM_STORAGEPACK: self.h_put_item_storagepack,
            P.TAKE_ITEM_STORAGEPACK: self.h_take_item_storagepack,
            P.REQUEST_RANDOM_NAME: self.h_request_random_name,
            P.CHANGE_ITEM_STATE: self.h_change_item_state,
            # combat / npcs
            P.SKILL_USE: self.h_skill_use,
            P.ATTACK_LOCAL_NPC: self.h_attack_local_npc,
            P.LOCAL_NPC_DIE: self.h_local_npc_die,
            P.ACCEPT_DAMGE: self.h_accept_damage,
            P.RELIFE_PLAYER: self.h_relife_player,
            P.SYNC_SKILL_INFO: self.h_sync_skill_info,
            P.SKILL_LEVEL_UP: self.h_skill_level_up,
            P.CHANGE_SKILL_POSITION: self.h_change_skill_position,
            P.CHANGE_SKILL_INDEX: self.h_change_skill_index,
            # guilds
            P.GUILD_CREATE: self.h_guild_create,
            P.GUILD_JOIN: self.h_guild_join,
            P.GUILD_LEAVE: self.h_guild_leave,
            P.GUILD_KICK: self.h_guild_kick,
            P.GUILD_JOB_CHANGE: self.h_guild_job_change,
            P.GUILD_REQ_LIST: self.h_guild_req_list,
            P.GUILD_REQ_INFO: self.h_guild_req_info,
            P.GUILD_APPROVE_RESVERVE: self.h_guild_approve,
            P.REQ_GUILD_NOTICE: self.h_req_guild_notice,
            P.REQ_OPEN_GUILD_SHOP: self.h_req_open_guild_shop,
            P.REQ_BUY_GUILD_GOODS: self.h_req_buy_guild_goods,
            P.GUILD_LOG: self.h_guild_log,
            P.GUILD_DONATE: self.h_guild_donate,
            P.SEARCH_GUILD: self.h_search_guild,
            # friends
            P.ADD_FRIEND: self.h_add_friend,
            P.DEL_FRIEND: self.h_del_friend,
            P.ASK_CHARACTER_INFO: self.h_ask_character_info,
            P.SYN_FRIEND_INFO: self.h_sync_friend_info,
            # mail
            P.SEND_MAIL: self.h_send_mail,
            P.MAIL_OPERATION: self.h_mail_operation,
            P.SEND_MAIL_BOX: self.h_send_mail_box,
            # daily / sign-in
            P.REQUEST_DAILY_MISSION: self.h_request_daily_mission,
            P.SIGN_WEEK: self.h_sign_week,
            P.SIGN_30_DAY: self.h_sign_30_day,
            # mounts / cars
            P.REQUEST_MOUNT_INFO: self.h_request_mount_info,
            P.MOUNT_EQUIP: self.h_mount_equip,
            P.MOUNT_UNEQUIP: self.h_mount_unequip,
            P.USE_MOUNT: self.h_use_mount,
            P.UNUSE_MOUNT: self.h_unuse_mount,
            P.BUY_CAR_SHOP: self.h_buy_car_shop,
            # copy scenes / dungeons
            P.ENTER_COPY_SCENE: self.h_enter_copy_scene,
            P.LEAVE_COPY_SCENE: self.h_leave_copy_scene,
            P.SINGLE_COPY_SCENE_NPC_DIE: self.h_single_copy_scene_npc_die,
            P.ASK_COPYSCENES_INFO: self.h_ask_copyscenes_info,
            P.ENTER_NEW_MAP: self.h_enter_new_map,
            P.CHANGE_SCENE_LINE: self.h_change_scene_line,
            P.REQUEST_LINE_STATE: self.h_request_line_state,
            P.ENTER_TELEPORT_POINT: self.h_enter_teleport_point,
            P.UPDATE_PLAYER_MAP_INFO: self.h_update_player_map_info,
            # rank pvp ladder
            P.REQUEST_RANDOM_RANK_PVP_OPPONENT:
                self.h_request_random_rank_pvp_opponent,
            P.RANK_PVP_PLAYER_ATTACK: self.h_rank_pvp_player_attack,
            P.RANK_PVP_OTHER_PLAYER_DIE: self.h_rank_pvp_other_player_die,
            P.REQUEST_TOP_RANK_PVP_LIST: self.h_request_top_rank_pvp_list,
            P.REQUEST_RANK_PVP_DATA: self.h_request_rank_pvp_data,
            P.REQUEST_RANK_PVP_HISTORY: self.h_request_rank_pvp_history,
            P.TIANTI_REQ_WIN_COUNT_REWARDS: self.h_tianti_rewards,
            # tower
            P.REQUEST_TOWER_COPY_INFO: self.h_request_tower_info,
            P.ENTER_TOWER_COPY_INFO: self.h_request_tower_info,
            P.CONTINUE_TOWER_COPY: self.h_continue_tower_copy,
            P.GRANT_TOWER_REWARD: self.h_grant_tower_reward,
            P.TOWER_RESET: self.h_tower_reset,
            P.TOWER_WIPE_OUT: self.h_tower_wipe_out,
            # slot machine
            P.REQUEST_SLOT_INFO: self.h_request_slot_info,
            P.SPIN_SLOT: self.h_spin_slot,
            P.REQUEST_SLOT_SUM_REWARD: self.h_request_slot_sum_reward,
            P.REQUEST_SLOT_REWARD: self.h_request_slot_reward,
            # misc client progress
            P.TUTORIAL_FINISH: self.h_tutorial_finish,
            P.UNLOCK_FUNCTION_COMPLETE: self.h_unlock_function_complete,
            P.START_DOWNLOAD: self.h_start_download,
            P.DOWNLOAD_FINISH: self.h_download_finish,
            P.RE_NAME: self.h_re_name,
            P.CHANGE_SHOW_TYPE: self.h_change_show_type,
            P.IMPACT_NPC: self.h_impact_npc,
            # wild boss / survive
            P.REQUEST_WILD_BOSS_INFO: self.h_request_wild_boss_info,
            P.ENTER_WILD_BOSS: self.h_enter_wild_boss,
            P.REQUEST_SURVIVE_TOP: self.h_request_survive_top,
            P.ENTER_SURVIVE_BATTLE: self.h_enter_survive_battle,
            P.SURVIVE_BATTLE_FINISH: self.h_survive_battle_finish,
            # guild battle (weekly war)
            P.REQ_GUILD_BATTLE_INFO: self.h_req_guild_battle_info,
            P.REQ_GUILD_BATTLE_STATE: self.h_req_guild_battle_state,
            P.SET_GUILD_BATTLE_MEMBER: self.h_set_guild_battle_member,
            P.REQ_GUILD_BATTLE_MEMBER: self.h_req_guild_battle_member,
            P.GUILD_BATTLE_GUESS: self.h_guild_battle_guess,
            P.REQ_GUILD_BATTLE_GUESS: self.h_req_guild_battle_guess,
            P.REQ_GUILD_BATTLE_RANK: self.h_req_guild_battle_rank,
            P.REQ_GUILD_SCORE_INFO: self.h_req_guild_score_info,
            P.ENTER_GUILD_BATTLE: self.h_enter_guild_battle,
            # login-time info burst (client fires these right after login;
            # unanswered ones leave the corresponding UI panel waiting forever)
            P.REQUEST_ACTIVITY_INFO: self.h_info_burst,
            P.REQUEST_DANCE_INFO: self.h_info_burst,
            P.REQUEST_GUILD_BOSS: self.h_info_burst,
            P.REQUEST_SIGN_30_DAY_INFO: self.h_info_burst,
            P.REQUEST_SIGN_WEEK_INFO: self.h_info_burst,
            P.REQUEST_INVEST_PACK: self.h_info_burst,
            P.REQUEST_DAILY_BUY: self.h_info_burst,
            P.REQUEST_DAILY_ACTIVE: self.h_info_burst,
            P.REQUEST_RETRIEVE_INFO: self.h_info_burst,
            P.REQ_LEVEL_REWARD: self.h_info_burst,
            P.REQUIRE_VIP_INFO: self.h_info_burst,
            P.REQUEST_DOMIN_INFO: self.h_info_burst,
            P.REQUEST_DANCE_STATE_INFO: self.h_info_burst,
            P.REQUEST_GUILD_MAP_INFO: self.h_info_burst,
        }

    # ------------------------------------------------------------------
    # gate (login server, port 9777)
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # login-time info burst: activity / sign-in / dance / vip / daily etc.
    # Each request gets its dedicated ret_* response with an EMPTY or
    # minimal body — the client treats an absent list as "no entries".
    # Schemas recovered from Assembly-CSharp.dll (dnfile field order):
    #   activity_info  ID/CurNum/Type/State/Parm/Parmstr/sign/time/next
    #   dance_info     ID/enable/useType/endTime
    #   dance_state_info uuid/ID/start_time/end_time/state/parm/duration/
    #                  reset_time/parm2
    #   daily_active   ID/count/Type   daily_buy ID/state  invest_pack ID/state
    #   level_reward   ID/state        retrieve_info ID/state/count
    #   guild_boss     id/state/time/curNum/sort_item
    #   guild_map_info id/guildId/guildName/guildIcon/requireState/state
    # ------------------------------------------------------------------
    async def h_info_burst(self, s: Session, msg) -> None:
        s.respond(msg, {})

    async def h_facebook_link(self, s: Session, msg) -> None:
        """facebook_link (5): bind a Facebook identity to the guest account.

        Facebook login is a third-party social feature on the dead official
        backend; the revival server has no Facebook graph access, so this is
        a documented no-op ack (state 0) that lets the client's linking UI
        close cleanly. Not persisted; see docs/FEATURE_COVERAGE.md.
        """
        s.respond(msg, {0: 0, 1: sproto.as_str(msg.body.get(2)) or ""})
        log.info("facebook_link no-op ack for account %s",
                 sproto.as_str(msg.body.get(2)))

    async def h_facebook_unlink(self, s: Session, msg) -> None:
        """facebook_unlink (6): clear the Facebook binding.

        Same no-op acknowledgement as h_facebook_link — no third-party token
        exists to revoke on the revival server (see FEATURE_COVERAGE.md)."""
        s.respond(msg, {0: 0, 1: self._int(msg.body.get(4), 0)})
        log.info("facebook_unlink no-op ack for %s",
                 sproto.as_str(msg.body.get(0)))

    async def h_sync_skill_info(self, s: Session, msg) -> None:
        # Client acks the server's sync_skill_info (540) push with
        # {isLevelUp(0)}. Nothing to do server-side; consume the ack so it is
        # not logged as an unhandled tag.
        pass

    async def h_update_game_server(self, s: Session, msg) -> None:
        servers = [P.encode_game_server(
            server_id=config.SERVER_ID,
            name=config.SERVER_NAME,
            ip=self.server.advertise_ip or s.local_ip,
            port=config.ADVERTISE_PORT,
            state=0,
            player_state=0,
            area=0,
            rank=1,
            tz=8,
            weight=0,
            new_server=0,
        )]
        s.respond(msg, {2: sproto.encode_object_array(servers)})

    async def h_visitor(self, s: Session, msg) -> None:
        account_id, key = self.server.db.get_or_create_account()
        s.account_id = account_id
        log.info("visitor login account %d (stable)", account_id)
        # response {id(0), key(1), state(2)}
        s.respond(msg, {
            0: str(account_id),
            1: key,
            2: VERIFY_OK,
        })

    async def h_verfiy(self, s: Session, msg) -> None:
        account_id = int(msg.body.get(0, "0"))
        key = msg.body.get(1, "")
        # tag 2 = versionCode (string) — accepted but not enforced
        row = self.server.db.verify_account(account_id, key)
        if row is None:
            log.info("verfiy failed for account %s", account_id)
            s.respond(msg, {0: 1})   # state 1 = bad account
            return
        s.account_id = account_id
        s.verified = True
        session_id = self.server.next_session()
        log.info("verfiy ok account %d session %d", account_id, session_id)
        servers = [P.encode_game_server(
            server_id=config.SERVER_ID,
            name=config.SERVER_NAME,
            ip=self.server.advertise_ip or s.local_ip,
            port=config.ADVERTISE_PORT,
        )]
        # response {state(0), session(1), game_server(2), user_server(3),
        #           facebook_bind(4), versionCode(5), dataVersionCode(6),
        #           downloadFlag(7), notice(8), notice_version(9)}
        # user_server is a '#'-separated list of SERVER IDS the client
        # int.Parse()s (MenuSceneController.SaveUseServer) — not a name.
        s.respond(msg, {
            0: VERIFY_OK,
            1: session_id,
            2: sproto.encode_object_array(servers),
            3: str(config.SERVER_ID),
            4: 0,
            5: config.GAME_VERSION,
            6: config.DATA_VERSION,
            7: 0,
        })

    # ------------------------------------------------------------------
    # game server (port 9555)
    # ------------------------------------------------------------------
    async def h_login(self, s: Session, msg) -> None:
        account_id = int(msg.body.get(1, "0"))
        # login.request {session(0), id(1), logintype(2), version(3),
        #                unityVersion(4), serverId(5), time(6)}
        # The game server trusts the connection: account id comes from the
        # verfiy step on the gate. Here we just accept and record.
        s.account_id = account_id or s.account_id
        s.logged_in = True
        log.info("login account %s logintype=%s", account_id,
                 msg.body.get(2))
        # response {type(0), versionCode(1), dataVersionCode(2), serverLevel(3)}
        s.respond(msg, {
            0: P.LOGIN,
            1: config.GAME_VERSION,
            2: config.DATA_VERSION,
            3: 0,
        })

    async def h_character_list(self, s: Session, msg) -> None:
        rows = self.server.db.list_characters(s.account_id or 0)
        # character_list.response {character(0)} — read_map of
        # character_overview objects (same wire layout as an object array).
        # The client dereferences .general.profession, .attribute_other.level
        # and .visual on each — a flat {id,name,level,sex} blob crashes it.
        chars = [W.encode_character_overview(
            r, tutorial=1 if self.server.db.get_progress(
                r["id"], "tutorial_done") else 0,
            power=self.server.db.get_char_data(r["id"]).get("power"))
            for r in rows]
        s.respond(msg, {0: sproto.encode_object_array(chars)})

    async def h_character_create(self, s: Session, msg) -> None:
        # character_create.request {character: general{...}(0)}
        # The client sends a `general` object; we extract name/sex and the
        # profession (field 2: 0 Batfighter, 1 Boxer, 2 Gunner — the three
        # playable classes; PROFESSIONS maps them to weapon class + skills).
        name = None
        sex = 0
        profession = 0
        raw = msg.body.get(0)
        if isinstance(raw, (bytes, bytearray)):
            g = sproto.decode_fields(bytes(raw))
            name = g.get(0) if isinstance(g.get(0), str) else None
            # `general` has no surviving class in the decompiled dump. Accept
            # the profession on field 1 (preferred) with field 2 as fallback;
            # sex falls back to field 2 when 1 carries the profession.
            prof1 = g.get(1)
            prof2 = g.get(2)
            if isinstance(prof1, int) and prof1 in economy.PROFESSIONS:
                profession = prof1
                if isinstance(prof2, int):
                    sex = prof2
            elif isinstance(prof2, int) and prof2 in economy.PROFESSIONS:
                profession = prof2
        if not name:
            name = "Gangster%d" % (self.server.next_session() % 100000)
        # The v235 client re-enters the character-create flow on every cold
        # relaunch (it does not auto-pick a saved character), so creating a
        # fresh character here would re-roll the whole randomized outfit each
        # restart ("like a new account"). Reuse the account's existing
        # character instead so gear/level persist across restarts.
        existing = self.server.db.list_characters(s.account_id or 0)
        if existing:
            cur = self.server.db.get_current_character(s.account_id or 0) \
                or existing[0]
            power = self.server.db.get_char_data(cur["id"]).get("power")
            overview = W.encode_character_overview(
                cur, tutorial=1 if self.server.db.get_progress(
                    cur["id"], "tutorial_done") else 0, power=power)
            s.respond(msg, {0: overview, 1: 0})
            return
        start_level = 80
        row = self.server.db.create_character(s.account_id or 0, name, sex=sex,
                                              level=start_level,
                                              profession=profession)
        if row is None:
            s.respond(msg, {1: 1})  # errno: name taken
            return
        # seed a full starting outfit (weapon + helmet/chest/leggings/belt/
        # necklace) where every piece carries a random quality tier and a set
        # of random attributes scaled by the character level; then learn the
        # profession's real skill group.
        gear, attrs = self._seed_starting_gear(row["id"], profession, start_level)
        for skill_id in economy.PROFESSIONS[profession]["skills"]:
            self.server.db.learn_skill(row["id"], skill_id)
        # learn the starting weapon's signature skill so it appears in
        # Chara/Skills (and the bar slot 1) — the client's item panel shows it
        # on the weapon, but only learn_skill'd entries show in the skill book.
        weapon_id = next((iid for _slot, (iid, _q) in gear.items()
                          if _slot == 0), None)
        if weapon_id:
            ws = GD.weapon_skill_id(weapon_id)
            if ws:
                self.server.db.learn_skill(row["id"], int(ws))
        power, hp = W.compute_power(
            start_level, [(s, iid, q) for s, (iid, q) in gear.items()],
            profession=profession, attrs=attrs)
        self.server.db.set_char_data(row["id"], {
            "equip_quality": {str(slot): q for slot, (_id, q) in gear.items()},
            "power": power, "hp": hp,
        })
        self.server.db.set_max_hp(row["id"], hp)
        self.server.db.set_hp(row["id"], hp)
        row = self.server.db.get_character(row["id"])
        # character_create.response {character(0), errno(1)} — the client
        # reads .general.profession, .createtime and .attribute_other.level
        # off a character_overview, then immediately sends character_pick.
        overview = W.encode_character_overview(row, power=power)
        s.respond(msg, {0: overview, 1: 0})

    @staticmethod
    def _roll_quality() -> int:
        """Weighted quality tier 0..5 (QualityData white..red)."""
        r = random.random()
        if r < 0.40:
            return 0   # white
        if r < 0.70:
            return 1   # green
        if r < 0.88:
            return 2   # blue
        if r < 0.97:
            return 3   # purple
        if r < 0.995:
            return 4  # orange
        return 5       # red

    # random attribute pool: attribute id -> per-level value factor
    _RANDOM_ATTR_FACTORS = {
        1001: 1.2,     # ATK
        1002: 12.0,    # HP
        1003: 0.9,     # DEF
        1004: 3.0,     # HIT
        1005: 0.6,     # DGE
        1006: 1.0,     # CRI
        1007: 0.7,     # RES
    }

    def _roll_random_attrs(self, level: int, item_class: int = 1) -> list:
        """Roll an equipment piece's random attributes (the server is
        authoritative; the client only reveals them on appraise).

        Attributes are rolled FIRST; the item's quality tier is then derived
        from their combined AttInitialScore (GameItem.GetQualityByScore), so
        quality always reflects the attributes rather than being an unrelated
        die roll. The attribute quality tier is centred on the item's Class
        (EquipData.Class, 1..8): a class-1 piece lands on white/green tiers
        while a class-7+ piece lands on purple/orange/red tiers, making its
        values and its colour match its star tier instead of recycling the
        class-1 roll the way the old flat distribution did.
        """
        cls = min(8, max(1, int(item_class)))
        n = random.choice([2, 2, 3, 3, 4])
        ids = random.sample(sorted(self._RANDOM_ATTR_FACTORS),
                            k=min(n, len(self._RANDOM_ATTR_FACTORS)))
        lo = max(0, cls - 3)
        hi = min(5, cls + 1)
        boost = 0.12 + 0.05 * cls
        entries = []
        for idx, attid in enumerate(ids):
            tier = random.randint(lo, hi)
            if tier < hi and random.random() < boost:
                tier += 1
            factor = self._RANDOM_ATTR_FACTORS[attid]
            class_scale = 0.7 + 0.4 * (cls - 1) / 7.0
            value = max(1, int(level * factor * (0.5 + 0.3 * tier)
                              * class_scale * random.uniform(0.9, 1.1)))
            entries.append({"index": idx, "id": attid, "value": value,
                            "quality": tier})
        return entries

    def _ensure_weapon_skill(self, item_id: int, ra: list) -> list:
        """Attach the weapon's signature skill to its random attributes.

        The item-info popup shows SKILLS for weapons (SubType 0, from
        random_attri.skillId) and ATTRIBUTES for armor, so every weapon needs
        one skill-carrying entry or it reads as "not holding a skill". The
        skill takes index 0 so the panel maps it to the player's first attack
        slot (GetPlayerSkillLevelByPos(index + 4)).
        """
        idef = economy.ITEMS.get(item_id, {})
        if idef.get("type") != "equipment" or idef.get("slot") != 0:
            return ra
        if any(e.get("skill_id") for e in ra):
            return ra
        skill = GD.weapon_skill_id(item_id)
        if not skill:
            return ra
        ra = [dict(e, index=i + 1) for i, e in enumerate(ra)]
        # quality=99 keeps the skill entry OUT of _appraised_quality's score
        # table (> len(qrows)) so it never inflates the weapon's tier.
        ra.insert(0, {"index": 0, "id": 0, "value": 1, "quality": 99,
                      "skill_id": skill, "quality_id": ""})
        return ra

    def _seed_starting_gear(self, char_id: int, profession: int,
                            level: int) -> tuple:
        """Full random starting outfit (real EquipData rows): a class weapon
        at a random tier plus the matching helmet/chest/leggings/belt/
        necklace. Each piece's random attributes are rolled first and its
        quality tier is derived from their score (GD._appraised_quality), so
        a piece's colour/quality always matches its attributes. The worn
        pieces live in equip_slots only — never duplicated into the bag."""
        tier = random.randint(1, 8)
        base = (profession + 1) * 10000 + (tier - 1) * 100
        gear = {}
        attrs = {}
        for slot in (0, 1, 2, 3, 4, 5):
            item_id = base + slot + 1   # +1 weapon, +2..+6 head..necklace
            if item_id not in economy.ITEMS:
                continue
            random_attri = self._roll_random_attrs(level, item_class=tier)
            if slot == 0:
                random_attri = self._ensure_weapon_skill(item_id, random_attri)
            quality = GD._appraised_quality(item_id, random_attri)
            gear[slot] = (item_id, quality)
            attrs[item_id] = {"quality": quality, "level": 0, "appraise": 1,
                              "random_attri": random_attri}
            self.server.db.set_equipped(char_id, slot, item_id)
            self.server.db.set_item_attr(char_id, item_id, **attrs[item_id])
        return gear, attrs

    async def h_character_pick(self, s: Session, msg) -> None:
        char_id = msg.body.get(0)
        row = self.server.db.get_character(char_id)
        if row is None or (row["account_id"] != (s.account_id or 0)):
            s.respond(msg, {0: 1})  # errno 1: not found
            return
        s.picked_character = row
        self.server.db.set_current_character(row["account_id"], char_id)
        # v235 pick response is {0: 1} (captured from the working server: a
        # 16-byte success reply with field 0 = 1). An EMPTY body leaves the
        # client's PickResponse without the completion it expects and the
        # loading screen never finishes. (field 0 here is a flag, not errno —
        # the real client proceeds past {0:1}.)
        s.respond(msg, {0: 1})
        # baseline syncs right after pick: skills + friends + storage
        self._sync_skills(s, row["id"])
        await self._push_friend_info(s)
        rows_storage = self.server.db.list_storage(row["id"])
        s.push(P.RET_REQUEST_UPDATE_STORAGEPACK,
               {0: sproto.encode_object_array(
                   [P.encode_item_stack(r["item_id"], r["count"])
                    for r in rows_storage])})
        # Gate-side world entry: the client loads the map scene on THIS
        # connection and syncs in-world state (unlock_function_complete 268)
        # right after pick. Do NOT close the connection — closing it strands
        # the loading screen (the client does not reconnect in this path).
        self._begin_world_entry(s, row)

    def _ensure_weapon_skill_learned(self, char_id: int, weapon_item_id: int) -> None:
        """Learn the equipped weapon's signature skill if it is missing.

        The client shows a weapon's skill in its item panel (random attrs),
        but the skill bar/book only lists CHARACTER skill_info entries, so a
        weapon skill that was never learn_skill'd stays invisible (empty bar).
        """
        ws = GD.weapon_skill_id(weapon_item_id)
        if ws and not self.server.db.get_skill(char_id, int(ws)):
            self.server.db.learn_skill(char_id, int(ws))

    def _push_main_player_create(self, s: Session, wp) -> None:
        # encode_main_player_create returns the complete main_player_create
        # .request body ({0: character, 1: movement}). Push it verbatim:
        # wrapping it again in {0: ...} made the client decode that inner
        # object as `character` (reading the blob length as an int size ->
        # "read invalid integer size"), so the player never spawned and the
        # loading bar parked at the 0.9 cap.
        # The weapon's signature skill must be in the learned set or the bar
        # stays empty; heal pre-fix characters that predate weapon-skill
        # learning at creation.
        equipped_weapon = self.server.db.get_equipped(wp.char_id, 0)
        if equipped_weapon:
            self._ensure_weapon_skill_learned(wp.char_id, equipped_weapon)
        skill_rows = self.server.db.list_skills(wp.char_id)
        skills = [(r["skill_id"], r["level"]) for r in skill_rows]
        equip = self.server.db.list_equipped_quality(wp.char_id)
        attr_map = self.server.db.list_item_attrs(wp.char_id)
        refine = self.server.db.get_refine_levels(wp.char_id)
        power, hp = W.compute_power(wp.level, equip,
                                    profession=wp.profession, attrs=attr_map,
                                    refine=refine)
        data = self.server.db.get_char_data(wp.char_id)
        data["power"] = power
        self.server.db.set_char_data(wp.char_id, data)
        done = bool(self.server.db.get_progress(wp.char_id, "download_done"))
        gm = self.server.db.get_guild_by_member(wp.char_id)
        guild_id = gm["id"] if gm else 0
        # persisted bar-slot assignments (change_skill_position) override the
        # dev-default layout; the spawn blob and the skill sync must agree.
        skill_pos = GD.build_skill_positions(
            [r["skill_id"] for r in skill_rows],
            persisted_pos={r["skill_id"]: r["pos"] for r in skill_rows})
        s.push_raw(P.MAIN_PLAYER_CREATE, W.encode_main_player_create(
            wp, skills=skills, equip=equip, equip_attrs=attr_map,
            power=power, hp=hp, download=2 if done else 0,
            refine=refine, guild_id=guild_id, skill_positions=skill_pos,
            skill_index=int(data.get("skill_index", 0) or 0)))
        # the HUD's MaxHP/ATK come from attribute_all, not the spawn blob, so
        # sync the character's real hp/max_hp/level right after spawn, plus
        # the weapon item id so the in-world character shows the equipped gun
        gold = self.server.db.get_currency(wp.char_id, economy.CURRENCY_GOLD)
        weapon_id = next((iid for s, iid, _q in equip if s == 0), None)
        s.push_raw(P.AOI_UPDATE_ATTRIBUTE, P.encode_aoi_update_attribute(
            wp.char_id, hp, 0, wp.level, hp, gold, 0, power, weapon_id,
            W._equip_visual_parts(equip, wp.profession)))
        # sync_common_data -> PlayerCommonData.SyncCommonData ->
        # ResetFunctionUnlockData(): populates the per-function unlock state that
        # the Bag/Gang/Ranking buttons read (PlayerCommonData.IsFunctionUnlock).
        # Without this push those buttons stay hidden even at level 80.
        s.push(P.SYNC_COMMON_DATA, {0: int(time.time()), 1: 0, 2: 0, 3: 10000})
        # populate the EQUIP_BACKPACK container (the Bag) with the character's
        # items; without this the bag is empty at spawn.
        self._sync_backpack(s, wp.char_id)
        # Only characters that already finished the download get start_enter_game
        # here: it sets PlayerData.IsFinishDownload=true (closing the download
        # panel) and refreshes the function buttons. New characters must see the
        # download panel, so they get this push from h_download_finish instead.
        if done:
            s.push(P.START_ENTER_GAME, {0: 1})

    async def _close_after(self, s: Session, delay: float) -> None:
        """Close the gate connection to trigger the client's game handoff."""
        await asyncio.sleep(delay)
        if not s.closed:
            await s.close()

    async def h_map_ready(self, s: Session, msg) -> None:
        # This is the client's answer to enter_map. It does NOT prove the
        # scene finished loading: the v235 client sends map_ready
        # unconditionally right after the game-server login
        # (NetManager._OnConnectToGameServer -> LoadingWindow.isSendMapReady),
        # and again when OnLoadingOver fires. So here we must (re)kick the
        # world entry ourselves when this connection hasn't been through the
        # gate pick (the reconnect/game connection in our single-port setup).
        wp = getattr(s, "pending_world_player", None)
        from_db = wp is None and bool(s.account_id)
        if from_db:
            # The game connection: reproduce the dev's world-entry sequence
            # (enter_map -> main_player_create -> world data) on THIS
            # connection. The scene loads only when enter_map is processed
            # here; the gate connection's earlier pushes are dropped on the
            # reconnect, which is what left the loading bar parked at 98%.
            row = self.server.db.get_current_character(s.account_id)
            if row is not None:
                wp = W.WorldPlayer(s, row["id"], row["name"], row["level"],
                                   row["sex"], row["profession"])
                wp.map_id = row["map_id"] if row["map_id"] not in (None, "", "1") \
                    else economy.MAIN_CITY_MAP
                wp.line_index = 0
                wp.pos = {"x": row["pos_x"], "y": row["pos_y"],
                          "z": row["pos_z"], "o": row["pos_o"]}
                wp.weapon_item_id = self.server.db.get_equipped(row["id"], 0)
        if wp is None:
            return
        s.pending_world_player = None
        s.world_player = wp
        if from_db:
            s.push(P.ENTER_MAP, {0: wp.map_id, 1: wp.line_index, 2: 1})
            self._push_main_player_create(s, wp)
            # The gate's post-pick skill sync is dropped on the game reconnect,
            # and the spawn blob carries the template's (gunner) skills, so
            # resend this character's real skill set here (buffered + applied
            # after the scene loads, in order after main_player_create).
            self._sync_skills(s, wp.char_id)
        for other in self.server.world.others(wp.map_id, wp.char_id):
            s.push(P.AOI_ADD, {0: W.encode_aoi_add(other)})
        for npc in self.server.world.npcs_in(wp.map_id):
            s.push(P.NPC_CREATE, {0: npc.blob()})
        self.server.world.join(wp)
        # tell everyone already here about the newcomer
        self.server.world.broadcast(wp.map_id, P.AOI_ADD,
                                    {0: W.encode_aoi_add(wp)},
                                    exclude=wp.char_id)
        log.info("%s entered map %s (line %s)", wp.name, wp.map_id,
                 wp.line_index)

    def _begin_world_entry(self, s: Session, row) -> None:
        """Start the server-driven world entry for a picked character.

        Real client flow (NetReceiver / LoadingUIRoot / ObjManager):
        the SERVER pushes enter_map(503) {mapInfoId, line_index,
        line_count} and then main_player_create(504) immediately after.
        enter_map makes the client stop processing frames
        (NetLogic.CanProcessPack = false in enter_map_handler) and load the
        map scene; the buffered main_player_create is processed once the
        scene's SceneController.Awake re-enables the packet pump, spawning
        the main player (ObjManager.CreateMainPlayer ->
        GameManager.IsSceneReady = true). Only THEN does the loading bar
        pass 90% (LoadingUIRoot caps it at 0.9 while !IsSceneReady), fire
        OnLoadingOver and send map_ready(100) — so a server that waits for
        map_ready before sending main_player_create deadlocks the loading
        screen at exactly 90% with only the BGM playing. The aoi/npc bursts
        go out after map_ready, when the scene is truly ready for them.
        """
        # 0 means "never entered the world yet"; fall back to the main city.
        # NEVER default to map "1" — in the client's MapInfoData table that is
        # the LoadingScene placeholder, and entering it hangs the loader.
        map_id = row["map_id"] if row["map_id"] not in (None, "", "1") \
            else economy.MAIN_CITY_MAP
        wp = W.WorldPlayer(s, row["id"], row["name"], row["level"],
                           row["sex"], row["profession"])
        wp.map_id = map_id
        wp.line_index = 0
        wp.pos = {
            "x": row["pos_x"], "y": row["pos_y"],
            "z": row["pos_z"], "o": row["pos_o"],
        }
        wp.weapon_item_id = self.server.db.get_equipped(row["id"], 0)
        s.pending_world_player = wp
        # Match the original (working) server: push ONLY enter_map then
        # main_player_create here. The 50 verbatim dev pushes are not replayed
        # — they were responses/pushes that must not be injected as
        # session-less pushes before the scene exists. AOI/NPC go out on
        # map_ready (h_map_ready) once the client reports the scene is ready.
        s.push(P.ENTER_MAP, {
            0: map_id,          # mapInfoId (string)
            1: 0,               # line_index
            2: 1,               # line_count
        })
        # main_player_create follows enter_map: the client buffers it while
        # the scene loads and spawns the player from it (releases the 90% cap).
        self._push_main_player_create(s, wp)

    async def h_enter_map(self, s: Session, msg) -> None:
        # Legacy request form (tests / reconnect helpers). The real client
        # never requests enter_map — the server pushes it after pick, and
        # the client answers with map_ready.
        map_id = msg.body.get(0, economy.MAIN_CITY_MAP)
        line_index = msg.body.get(1, 0)
        row = getattr(s, "picked_character", None)
        if row is None:
            rows = self.server.db.list_characters(s.account_id or 0)
            row = rows[0] if rows else None
        if row is None:
            return
        if isinstance(map_id, int):
            map_id = str(map_id)
        wp = W.WorldPlayer(s, row["id"], row["name"], row["level"],
                           row["sex"], row["profession"])
        wp.map_id = map_id
        wp.line_index = line_index
        wp.pos = {
            "x": row["pos_x"], "y": row["pos_y"],
            "z": row["pos_z"], "o": row["pos_o"],
        }
        wp.weapon_item_id = self.server.db.get_equipped(row["id"], 0)
        s.pending_world_player = wp
        refine = self.server.db.get_refine_levels(row["id"])
        gm = self.server.db.get_guild_by_member(row["id"])
        s.respond(msg, {0: W.encode_main_player_create(
            wp, refine=refine, guild_id=gm["id"] if gm else 0)})
        for other in self.server.world.others(map_id, row["id"]):
            s.push(P.AOI_ADD, {0: W.encode_aoi_add(other)})
        for npc in self.server.world.npcs_in(map_id):
            s.push(P.NPC_CREATE, {0: npc.blob()})
        self.server.world.broadcast(map_id, P.AOI_ADD,
                                    {0: W.encode_aoi_add(wp)},
                                    exclude=row["id"])
        self.server.world.join(wp)
        s.world_player = wp
        log.info("%s entered map %s (line %s)", row["name"], map_id, line_index)

    async def h_move(self, s: Session, msg) -> None:
        wp = s.world_player
        if wp is None:
            return
        # move.request {pos(0), moving(1), index(2), parm(3)}
        pos_raw = msg.body.get(0)
        if isinstance(pos_raw, (bytes, bytearray)):
            wp.pos = P.decode_position(bytes(pos_raw))
        moving = bool(msg.body.get(1, False))
        wp.moving = moving
        wp.walk = moving
        self.server.world.broadcast(
            wp.map_id, P.AOI_UPDATE_MOVE,
            {0: W.encode_aoi_update_move(wp)},
            exclude=wp.char_id,
        )
        self._progress_visit_missions(s, wp.char_id, wp.map_id)

    def _progress_visit_missions(self, s: Session, char_id: int,
                                 map_id: str) -> None:
        """Advance active 'visit' missions whose target map the player entered."""
        for row in self.server.db.list_missions(char_id):
            if row["state"] != 0:
                continue
            mdef = economy.MISSIONS.get(row["mission_id"])
            if not mdef or mdef.get("type") != "visit":
                continue
            if str(mdef.get("map_id")) != str(map_id):
                continue
            target = mdef.get("count", 1)
            progress = min(row["progress"] + 1, target)
            self.server.db.set_mission_progress(
                char_id, row["mission_id"], progress,
                1 if progress >= target else 0)
        self._sync_missions(s, char_id)

    def _chat_sender_payload(self, wp, row: dict) -> tuple:
        """(comb_value, guild_id, guild_name) for a chat sender."""
        db = self.server.db
        equip = db.list_equipped_quality(wp.char_id)
        attr_map = db.list_item_attrs(wp.char_id)
        power, _ = W.compute_power(row["level"], equip,
                                   profession=row["profession"],
                                   attrs=attr_map,
                                   refine=db.get_refine_levels(wp.char_id))
        guild = db.get_guild_by_member(wp.char_id)
        return power, (guild["id"] if guild else 0), (guild["name"] if guild else "")

    @staticmethod
    def _chat_item_from_row(row: dict) -> bytes:
        try:
            intdata = json.loads(row["intdata"] or "[]")
        except ValueError:
            intdata = []
        try:
            stringdata = json.loads(row["stringdata"] or "[]")
        except ValueError:
            stringdata = []
        return P.encode_chat_item(
            row["sender_id"], row["sender_name"], row["chat_info"],
            row["chattype"], profession=row["profession"],
            level=row["level"], comb_value=row["comb_value"],
            tell_id=row["target_id"], linktype=row["linktype"],
            intdata=intdata, stringdata=stringdata,
            guild_id=row["guild_id"], guild_name=row["guild_name"])

    def _ret_chat_body(self, items) -> dict:
        return {0: sproto.encode_object_array(list(items))}

    async def h_chat(self, s: Session, msg) -> None:
        # chat.request {0 tellId, 1 tellName, 2 chatInfo, 3 chattype,
        #               4 linktype, 5 intdata, 6 stringdata}
        wp = s.world_player
        if wp is None:
            return
        row = self.server.db.get_character(wp.char_id)
        if row is None:
            return
        chattype = int(msg.body.get(3, 0) or 0)
        linktype = int(msg.body.get(4, -1) if msg.body.get(4) is not None else -1)
        tell_id = int(msg.body.get(0, 0) or 0)
        tell_name = msg.body.get(1) or ""
        chat_info = msg.body.get(2) or ""
        intdata = msg.body.get(5) or []
        stringdata = msg.body.get(6) or []

        power, guild_id, guild_name = self._chat_sender_payload(wp, row)
        item_blob = P.encode_chat_item(
            wp.char_id, row["name"], chat_info, chattype,
            profession=row["profession"], level=row["level"],
            comb_value=power, tell_id=tell_id, tell_name=tell_name,
            linktype=linktype, intdata=intdata, stringdata=stringdata,
            guild_id=guild_id, guild_name=guild_name)
        body = self._ret_chat_body([item_blob])
        db = self.server.db
        if chattype == 5:   # PRIVATE — live to recipient, queued when offline
            if tell_id != wp.char_id:
                db.add_chat(wp.char_id, row["name"], row["profession"],
                            row["level"], power, guild_id, guild_name,
                            chattype, linktype, chat_info, intdata, stringdata,
                            target_id=tell_id)
                target = self.server.world.get_player_anywhere(tell_id)
                if target is not None and target.char_id != wp.char_id:
                    target.conn.send_raw(P.encode_frame(P.RET_CHAT, None, body))
            # echo to the sender so their own line shows up
            s.push(P.RET_CHAT, body)
        elif chattype == 4:   # GUILD — members only; drops when guildless
            if not guild_id:
                log.info("char %d chat dropped: no guild", wp.char_id)
                return
            db.add_chat(wp.char_id, row["name"], row["profession"],
                        row["level"], power, guild_id, guild_name,
                        chattype, linktype, chat_info, intdata, stringdata)
            member_ids = {m["char_id"] for m in db.list_guild_members(guild_id)}
            for p in self.server.world.players():
                if p.char_id in member_ids:
                    p.conn.send_raw(P.encode_frame(P.RET_CHAT, None, body))
        elif chattype in (0, 2):   # SYSTEM / WORLD — global broadcast
            db.add_chat(wp.char_id, row["name"], row["profession"],
                        row["level"], power, guild_id, guild_name,
                        chattype, linktype, chat_info, intdata, stringdata)
            self.server.world.broadcast_all(P.RET_CHAT, body)
        else:   # NORMAL(1) / TEAM(3) / NOTIFY(6) / BROADCAST(7) — local map
            db.add_chat(wp.char_id, row["name"], row["profession"],
                        row["level"], power, guild_id, guild_name,
                        chattype, linktype, chat_info, intdata, stringdata)
            self.server.world.broadcast(wp.map_id, P.RET_CHAT, body)

    async def h_req_offline_chat(self, s: Session, msg) -> None:
        # req_offline_chat (168): client asks ONCE at init for channel history
        # + undelivered private messages. Serve pending private mail plus the
        # recent WORLD/GUILD history so the tabs re-populate after restart.
        row = self._require_char(s)
        if row is None:
            return
        char_id = row["id"]
        db = self.server.db
        items = []
        priv = db.pending_private_chat(char_id)
        for r in priv:
            items.append(self._chat_item_from_row(r))
        for r in db.recent_chat(2, limit=20):
            items.append(self._chat_item_from_row(r))
        guild = db.get_guild_by_member(char_id)
        if guild is not None:
            for r in db.recent_chat(4, guild_id=guild["id"], limit=20):
                items.append(self._chat_item_from_row(r))
        db.clear_private_chat(char_id)
        if items:
            s.push(P.RET_OFFLINE_CHAT, self._ret_chat_body(items))

    async def h_heart_beat(self, s: Session, msg) -> None:
        # heart_beat.request {time(0), time2(1)}
        client_time = msg.body.get(0, 0)
        s.respond(msg, {0: client_time, 1: int(time.time())})

    async def h_leave_game(self, s: Session, msg) -> None:
        wp = s.world_player
        if wp is not None:
            row = self.server.db.get_character(wp.char_id)
            if row is not None:
                self.server.db.save_position(
                    wp.char_id, wp.map_id,
                    wp.pos["x"], wp.pos["y"], wp.pos["z"], wp.pos["o"])
            self.server.world.leave(wp)
            s.world_player = None
        s.respond(msg, {})
        await s.close()

    async def h_refresh_online_state(self, s: Session, msg) -> None:
        s.respond(msg, {})

    async def h_update_client_state(self, s: Session, msg) -> None:
        s.respond(msg, {})

    async def h_game_check(self, s: Session, msg) -> None:
        s.respond(msg, {})

    async def h_retrieve_account(self, s: Session, msg) -> None:
        # Not supported in the revival (Facebook/Google bind unavailable).
        s.respond(msg, {0: 1})

    # ------------------------------------------------------------------
    # economy helpers
    # ------------------------------------------------------------------
    def _require_char(self, s: Session):
        """Return the picked character row, or None (client not ready)."""
        row = getattr(s, "picked_character", None)
        if row is not None:
            return row
        rows = self.server.db.list_characters(s.account_id or 0)
        return rows[0] if rows else None

    @staticmethod
    def _int(value, default=None):
        """Coerce a decoded field to int (client sends ids as strings)."""
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    async def h_start_download(self, s: Session, msg) -> None:
        # Client asks to begin downloading the missing asset bundles. Ack so
        # its wait box closes; the actual download runs against the resource
        # CDN (see tools/assets) which hosts the bundles at mServerUrl.
        s.respond(msg, {})

    async def h_download_finish(self, s: Session, msg) -> None:
        # Client finished downloading and clicked "Claim Reward". The client
        # opens a 10s wait box on tag 270 (DownLoadResRootLogic.
        # OnClickDownloadFinishBtn), so ALWAYS answer it first.
        s.respond(msg, {})
        row = self._require_char(s)
        if row is None:
            return
        db = self.server.db
        if db.get_progress(row["id"], "download_done"):
            return  # reward + download flag are one-shot per character
        db.set_progress(row["id"], "download_done", 1)
        # Exact DownloadRewardData id "1" reward (what the client previews):
        # 9301 x1 (q0), 9011 x10 (q2), 9001 x20 (q0), 5026 x5 (q1).
        reward = [(9301, 1, 0), (9011, 10, 2), (9001, 20, 0), (5026, 5, 1)]
        for item_id, count, _q in reward:
            db.add_item(row["id"], item_id, count)
        stacks = [P.encode_reward_item(iid, cnt, q) for iid, cnt, q in reward]
        s.push(P.SHOW_REWARD_ITEMS_TIPS, {0: sproto.encode_object_array(stacks)})
        self._sync_backpack(s, row["id"])
        # download complete: close the download UI, set IsFinishDownload=true and
        # refresh the function buttons (Bag/Gang/Ranking unlock now that
        # CanCheckFunction's IsDownload gate is satisfied).
        s.push(P.START_ENTER_GAME, {0: 1})
        log.info("%s claimed download reward", row["name"])

    def _grant_mission_rewards(self, s: Session, char_id: int,
                               reward: dict) -> None:
        db = self.server.db
        gold = reward.get("gold", 0)
        diamond = reward.get("diamond", 0)
        items = reward.get("items", {})
        if gold:
            db.add_currency(char_id, economy.CURRENCY_GOLD, gold)
        if diamond:
            db.add_currency(char_id, economy.CURRENCY_DIAMOND, diamond)
        for item_id, count in items.items():
            db.add_item(char_id, item_id, count)
        stacks = [P.encode_item_stack(int(k), v)
                  for k, v in items.items()]
        s.push(P.SHOW_REWARD_ITEMS_TIPS, {
            0: gold,
            1: diamond,
            2: sproto.encode_object_array(stacks),
        })

    def _sync_missions(self, s: Session, char_id: int) -> None:
        rows = self.server.db.list_missions(char_id)
        blobs = [P.encode_mission_state(r["mission_id"], r["progress"],
                                        r["state"]) for r in rows]
        s.push(P.SYNC_MISSION, {0: sproto.encode_object_array(blobs)})

    def _sync_backpack(self, s: Session, char_id: int) -> None:
        """Sync every bag container the client owns: equipment -> EQUIP_BACKPACK,
        badges -> BADGE_BACKPACK, fashion -> FASHION_BACKPACK, everything else
        (potions etc.) -> ITEM_BACKPACK. Items carry their stored quality /
        level / appraise / random attrs so the Bag shows real attributes."""
        attrs = self.server.db.list_item_attrs(char_id)
        equip_rows, badge_rows, fashion_rows, item_rows = [], [], [], []
        for r in self.server.db.list_items(char_id):
            idef = economy.ITEMS.get(r["item_id"], {})
            stack = attrs.get(r["item_id"], {})
            blob = P.encode_item_stack(
                r["item_id"], r["count"], r["id"],
                quality=stack.get("quality", 0),
                level=stack.get("level", 0),
                appraise=stack.get("appraise", 0),
                random_attri=stack.get("random_attri"),
                parm=stack.get("parm"))
            itype = idef.get("type")
            if itype == "equipment":
                equip_rows.append(blob)
            elif itype == "badge":
                badge_rows.append(blob)
            elif itype == "fashion":
                fashion_rows.append(blob)
            else:
                item_rows.append(blob)
        s.push(P.SYNC_BACKPACK_ITEM,
               {0: sproto.encode_object_array(equip_rows)})
        s.push(P.SYNC_BADGEPACK_ITEM,
               {0: sproto.encode_object_array(badge_rows)})
        s.push(P.SYNC_FASHION_BACKPACK_ITEM,
               {0: sproto.encode_object_array(fashion_rows)})
        s.push(P.SYNC_ITEM_PACK, {0: sproto.encode_object_array(item_rows)})

    def _check_auto_complete(self, s: Session, char_id: int,
                             mission_row) -> None:
        """Flip a mission to 'complete' when its progress target is met."""
        mdef = economy.MISSIONS.get(mission_row["mission_id"])
        if mdef is None or mission_row["state"] != 0:
            return
        target = mdef.get("count", 1)
        if mission_row["progress"] >= target:
            self.server.db.set_mission_progress(
                char_id, mission_row["mission_id"], mission_row["progress"], 1)

    def _progress_buy_missions(self, s: Session, char_id: int,
                               item_id: int, count: int) -> None:
        """Advance any active 'buy' missions matching a shop purchase."""
        for row in self.server.db.list_missions(char_id):
            if row["state"] != 0:
                continue
            mdef = economy.MISSIONS.get(row["mission_id"])
            if not mdef or mdef.get("type") != "buy" or mdef.get("item_id") != item_id:
                continue
            progress = min(row["progress"] + count, mdef.get("count", 1))
            self.server.db.set_mission_progress(
                char_id, row["mission_id"], progress,
                1 if progress >= mdef.get("count", 1) else 0)
        self._sync_missions(s, char_id)

    # ------------------------------------------------------------------
    # missions
    # ------------------------------------------------------------------
    async def h_accept_mission(self, s: Session, msg) -> None:
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        # the client sends missionId as a STRING (SprotoType.accept_mission)
        mission_id = self._int(msg.body.get(0))
        mdef = economy.MISSIONS.get(mission_id)
        if mdef is None:
            s.respond(msg, {0: 2})   # unknown mission
            return
        if not self.server.db.accept_mission(char_id, mission_id):
            s.respond(msg, {0: 3})   # already active
            return
        s.respond(msg, {0: 0})
        self._sync_missions(s, char_id)
        log.info("char %d accepted mission %d", char_id, mission_id)

    async def h_complete_mission(self, s: Session, msg) -> None:
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        mission_id = self._int(msg.body.get(0))
        mrow = self.server.db.get_mission(char_id, mission_id)
        mdef = economy.MISSIONS.get(mission_id)
        if mrow is None or mdef is None:
            s.respond(msg, {0: 2})   # not accepted / unknown
            return
        target = mdef.get("count", 1)
        if mrow["progress"] < target or mrow["state"] != 1:
            s.respond(msg, {0: 3})   # objectives not met
            return
        s.respond(msg, {0: 0})
        # pay out and remove the mission (rewards push after the response)
        self.server.db.finish_mission(char_id, mission_id)
        self._grant_mission_rewards(s, char_id, mdef.get("reward", {}))
        self._sync_missions(s, char_id)
        self._sync_backpack(s, char_id)
        nxt = mdef.get("next")
        if nxt and nxt in economy.MISSIONS:
            self.server.db.accept_mission(char_id, nxt)
            self._sync_missions(s, char_id)
        log.info("char %d completed mission %d", char_id, mission_id)

    async def h_abandon_mission(self, s: Session, msg) -> None:
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        mission_id = self._int(msg.body.get(0))
        if self.server.db.get_mission(char_id, mission_id) is None:
            s.respond(msg, {0: 2})
            return
        self.server.db.finish_mission(char_id, mission_id)
        s.respond(msg, {0: 0})
        self._sync_missions(s, char_id)

    # ------------------------------------------------------------------
    # items
    # ------------------------------------------------------------------
    async def h_use_item(self, s: Session, msg) -> None:
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        index_id = msg.body.get(0)
        brow = self.server.db.get_item_by_index(char_id, index_id)
        if brow is None:
            s.respond(msg, {0: 2})   # unknown item
            return
        item_id = brow["item_id"]
        count = msg.body.get(1, 1)
        if brow["count"] < count:
            s.respond(msg, {0: 2})   # not enough items
            return
        self.server.db.add_item(char_id, item_id, -count)
        s.respond(msg, {0: 0})
        left = self.server.db.get_item_count(char_id, item_id)
        if left > 0:
            s.push(P.UPDATE_ITEM, P.encode_update_item(
                P.CONTAINER_ITEM_BACKPACK, index_id,
                P.encode_gameitem(index_id, item_id, stack=left)))
        else:
            s.push(P.UPDATE_ITEM, P.encode_update_item(
                P.CONTAINER_ITEM_BACKPACK, index_id))
        self._sync_backpack(s, char_id)

    async def h_sell_item(self, s: Session, msg) -> None:
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        index_id = msg.body.get(0)
        brow = self.server.db.get_item_by_index(char_id, index_id)
        if brow is None:
            s.respond(msg, {0: 2})   # unknown item
            return
        item_id = brow["item_id"]
        count = msg.body.get(1, 1)
        if brow["count"] < count:
            s.respond(msg, {0: 2})
            return
        self.server.db.add_item(char_id, item_id, -count)
        # vendor price comes from the real ItemData table; items without a
        # table row keep the legacy flat placeholder value.
        idef = economy.ITEMS.get(item_id, {})
        unit = idef.get("sell_price") or idef.get("price")
        gold = (unit or 0) * count or 500 * count
        self.server.db.add_currency(char_id, economy.CURRENCY_GOLD, gold)
        s.respond(msg, {0: 0})
        left = self.server.db.get_item_count(char_id, item_id)
        container = 0 if economy.ITEMS.get(item_id, {}).get("type") == "equipment" \
            else P.CONTAINER_ITEM_BACKPACK
        if left > 0:
            s.push(P.UPDATE_ITEM, P.encode_update_item(
                container, index_id,
                P.encode_gameitem(index_id, item_id, stack=left)))
        else:
            s.push(P.UPDATE_ITEM, P.encode_update_item(container, index_id))
        # push the new gold balance (aoi_update_attribute carries property money1)
        self._refresh_attr_push(s, char_id)
        self._sync_backpack(s, char_id)

    # ------------------------------------------------------------------
    # shop
    # ------------------------------------------------------------------
    async def h_ask_shop_list(self, s: Session, msg) -> None:
        shop_id = msg.body.get(0, 1)
        shop = economy.SHOPS.get(shop_id)
        if shop is None:
            s.respond(msg, {0: 1})   # unknown shop
            return
        goods = [P.encode_shop_good(g["goods_id"], g["item_id"], g["count"],
                                    g["currency"], g["price"])
                 for g in shop["goods"]]
        s.respond(msg, {0: 0, 1: sproto.encode_object_array(goods)})

    async def h_buy_shop_item(self, s: Session, msg) -> None:
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        # client sends goods "ID" as a STRING (SprotoType.buy_shop_item)
        goods_id = self._int(msg.body.get(0))
        count = msg.body.get(1, 1)
        good = None
        for shop in economy.SHOPS.values():
            for g in shop["goods"]:
                if g["goods_id"] == goods_id:
                    good = g
        if good is None or "item_id" not in good:
            s.respond(msg, {0: 2})   # unknown goods
            return
        total = good["price"] * count
        db = self.server.db
        if db.get_currency(char_id, good["currency"]) < total:
            s.respond(msg, {0: 3})   # not enough currency
            return
        db.add_currency(char_id, good["currency"], -total)
        new_count = db.add_item(char_id, good["item_id"], good["count"] * count)
        s.respond(msg, {0: 0})
        idx = db.get_item_index(char_id, good["item_id"])
        idef = economy.ITEMS.get(good["item_id"], {})
        container = 0 if idef.get("type") == "equipment" \
            else P.CONTAINER_ITEM_BACKPACK
        s.push(P.UPDATE_ITEM, P.encode_update_item(
            container, idx,
            P.encode_gameitem(idx, good["item_id"], stack=new_count)))
        self._sync_backpack(s, char_id)
        self._progress_buy_missions(s, char_id, good["item_id"], good["count"] * count)
        log.info("char %d bought goods %d x%d for %d", char_id, goods_id,
                 count, total)

    # ------------------------------------------------------------------
    # inventory / equipment
    # ------------------------------------------------------------------
    def _sync_badges(self, s: Session, char_id: int) -> None:
        badges = [item for item in self.server.db.list_items(char_id)
                  if economy.ITEMS.get(item["item_id"], {}).get("type") == "badge"]
        blobs = [P.encode_item_stack(r["item_id"], r["count"], r["id"])
                 for r in badges]
        s.push(P.SYNC_BADGEPACK_ITEM, {0: sproto.encode_object_array(blobs)})

    def _sync_fashion(self, s: Session, char_id: int) -> None:
        fashion = [item for item in self.server.db.list_items(char_id)
                   if economy.ITEMS.get(item["item_id"], {}).get("type") == "fashion"]
        blobs = [P.encode_item_stack(r["item_id"], r["count"]) for r in fashion]
        s.push(P.SYNC_FASHION_BACKPACK_ITEM,
               {0: sproto.encode_object_array(blobs)})

    def _refresh_attr_push(self, s: Session, char_id: int) -> tuple:
        """Recompute the equipped-set combat value, persist it and push an
        aoi_update_attribute so the character panel's combValue and the
        in-world weapon model refresh after equipping unequipping/appraising."""
        db = self.server.db
        row = db.get_character(char_id)
        equip = db.list_equipped_quality(char_id)
        attr_map = db.list_item_attrs(char_id)
        power, hp = W.compute_power(row["level"], equip,
                                    profession=row["profession"],
                                    attrs=attr_map,
                                    refine=db.get_refine_levels(char_id))
        data = db.get_char_data(char_id)
        data["power"] = power
        db.set_char_data(char_id, data)
        db.set_max_hp(char_id, hp)
        cur_hp = db.get_hp(char_id)[0]
        if cur_hp > hp:
            cur_hp = hp
            db.set_hp(char_id, cur_hp)
        gold = db.get_currency(char_id, economy.CURRENCY_GOLD)
        diamond = db.get_currency(char_id, economy.CURRENCY_DIAMOND)
        weapon_id = next((iid for sl, iid, _q in equip if sl == 0), None)
        wp = getattr(s, "world_player", None)
        if wp is not None:
            wp.weapon_item_id = weapon_id
        s.push_raw(P.AOI_UPDATE_ATTRIBUTE, P.encode_aoi_update_attribute(
            char_id, cur_hp, 0, row["level"], hp, gold, diamond, power,
            weapon_id, W._equip_visual_parts(equip, row["profession"])))
        return power, hp

    async def h_equip_item(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        index_id = msg.body.get(0)
        brow = db.get_item_by_index(char_id, index_id)
        if brow is None:
            s.respond(msg, {0: 2})   # unknown bag item
            return
        item_id = brow["item_id"]
        idef = economy.ITEMS.get(item_id)
        if idef is None or idef.get("type") != "equipment":
            s.respond(msg, {0: 2})
            return
        slot = idef["slot"]
        # real EquipData Job rule: the piece is locked to the character's class
        if not (idef.get("slot") in (0,) and idef.get("job") == -1) \
                and "job" in idef and idef["job"] in (0, 1, 2):
            prof = db.get_character(char_id)["profession"]
            if idef["job"] != prof:
                s.respond(msg, {0: 4})   # wrong profession
                return
        # move the bag item to the worn EQUIPPACK slot; the previously worn
        # item (if any) returns to the bag
        old = db.get_equipped(char_id, slot)
        db.add_item(char_id, item_id, -brow["count"])
        db.set_equipped(char_id, slot, item_id)
        attr = db.get_item_attr(char_id, item_id)
        s.respond(msg, {0: 0})
        s.push(P.UPDATE_ITEM, P.encode_update_item(
            P.CONTAINER_EQUIP_BACKPACK, index_id))
        if old is not None and old != item_id:
            db.add_item(char_id, old, 1)
            old_attr = db.get_item_attr(char_id, old)
            s.push(P.UPDATE_ITEM, P.encode_update_item(
                P.CONTAINER_EQUIP_BACKPACK, db.get_item_index(char_id, old),
                P.encode_gameitem(db.get_item_index(char_id, old), old,
                                  quality=old_attr.get("quality", 0),
                                  level=old_attr.get("level", 0),
                                  appraise=old_attr.get("appraise", 0),
                                  random_attri=old_attr.get("random_attri"),
                                  parm=old_attr.get("parm"))))
        s.push(P.UPDATE_ITEM, P.encode_update_item(
            P.CONTAINER_EQUIPPACK, 10000 + slot,
            P.encode_gameitem(10000 + slot, item_id,
                              quality=attr.get("quality", 0),
                              level=attr.get("level", 0),
                              appraise=1,
                              random_attri=attr.get("random_attri"))))
        self._refresh_attr_push(s, char_id)
        self._sync_backpack(s, char_id)
        log.info("char %d equipped %s on slot %d", char_id, item_id, slot)

    async def h_unequip_item(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        index_id = msg.body.get(0)         # worn EQUIPPACK indexId = 10000+slot
        if index_id is None:
            s.respond(msg, {0: 2})
            return
        slot = int(index_id) - 10000
        if slot not in (0, 1, 2, 3, 4, 5):
            s.respond(msg, {0: 2})
            return
        item_id = db.get_equipped(char_id, slot)
        if item_id is None:
            s.respond(msg, {0: 2})
            return
        db.set_equipped(char_id, slot, None)
        db.add_item(char_id, item_id, 1)
        attr = db.get_item_attr(char_id, item_id)
        s.respond(msg, {0: 0})
        s.push(P.UPDATE_ITEM, P.encode_update_item(
            P.CONTAINER_EQUIPPACK, int(index_id)))
        s.push(P.UPDATE_ITEM, P.encode_update_item(
            P.CONTAINER_EQUIP_BACKPACK, db.get_item_index(char_id, item_id),
            P.encode_gameitem(db.get_item_index(char_id, item_id), item_id,
                              quality=attr.get("quality", 0),
                              level=attr.get("level", 0),
                              appraise=attr.get("appraise", 0),
                              random_attri=attr.get("random_attri"),
                              parm=attr.get("parm"))))
        self._refresh_attr_push(s, char_id)
        self._sync_backpack(s, char_id)
        log.info("char %d unequipped slot %d (%s)", char_id, slot, item_id)

    async def h_equip_appraise(self, s: Session, msg) -> None:
        """equip_appraise (303): reveal the random attributes of an
        equipment item in the bag (charging a level-based gold fee). The item
        keeps its revealed random attributes (and may gain a higher quality
        tier from their accumulated score) exactly like the client's
        GetQualityByScore flow."""
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        index_id = msg.body.get(0)
        if index_id is None or int(index_id) >= 10000:
            # appraise applies only to NEW backpack items, never worn gear
            s.respond(msg, {0: 2})
            return
        brow = db.get_item_by_index(char_id, index_id)
        if brow is None:
            s.respond(msg, {0: 2})
            return
        item_id = brow["item_id"]
        idef = economy.ITEMS.get(item_id)
        if idef is None or idef.get("type") != "equipment":
            s.respond(msg, {0: 2})
            return
        attr = db.get_item_attr(char_id, item_id)
        if attr.get("appraise") != 1:
            cost = 20 * row["level"] + 100 * idef.get("tier", 1)
            if db.get_currency(char_id, economy.CURRENCY_GOLD) < cost:
                s.respond(msg, {0: 3})   # not enough gold
                return
            db.add_currency(char_id, economy.CURRENCY_GOLD, -cost)
        ra = attr.get("random_attri")
        if not ra:
            ra = self._roll_random_attrs(row["level"],
                                         item_class=idef.get("tier", 1))
        ra = self._ensure_weapon_skill(item_id, ra)
        quality = GD._appraised_quality(item_id, ra)
        attr["quality"] = quality
        attr["appraise"] = 1
        db.set_item_attr(char_id, item_id, quality=quality, appraise=1,
                         random_attri=ra)
        s.respond(msg, {0: 0})
        container = (P.CONTAINER_EQUIPPACK if index_id >= 10000
                     else P.CONTAINER_EQUIP_BACKPACK)
        s.push(P.UPDATE_ITEM, P.encode_update_item(
            container, index_id,
            P.encode_gameitem(index_id, item_id, quality=quality,
                              appraise=1, random_attri=ra)))
        # push the new gold balance (appraise fee); refresh power if the piece
        # is worn so its improved quality is reflected live
        self._refresh_attr_push(s, char_id)
        self._sync_backpack(s, char_id)
        log.info("char %d appraised %s", char_id, item_id)

    async def h_equip_refine(self, s: Session, msg) -> None:
        """equip_refine (183): refine (equip-strengthen) one accessory part.

        Evidence: analysis/RefineUIRootLogic.cs OnClickRefineUpgradeBtn sends
        {Id(0)=target RefineData ID string, preId(1)=current-1 row ID,
        curId(2)=current row ID, partId(3), level(4)=target Lv, safe(5)}
        after checking cash + materials. RefineData rows carry MoneyType/
        MoneyCost/CostId1/Cost1/CostId2/Cost2 and the safety variant
        SaftyId/SaftyCost + a Chance % success rate; safe mode always
        succeeds using the Safty materials. Response fields (SprotoType
        equip_refine.response): {state(0) 0 success / 2 fail, partId(1),
        level(2), allstar(3)=sum of all part levels}. The client applies
        response.level to the part, so failure keeps the current level.
        """
        row = self._require_char(s)
        if row is None:
            return
        db = self.server.db
        char_id = row["id"]
        part = self._int(msg.body.get(3))
        level = self._int(msg.body.get(4))          # target level (cur+1)
        safe = bool(msg.body.get(5, False))
        profession = row["profession"]
        if part not in db.REFINE_PARTS or level is None or level < 1:
            s.respond(msg, {0: 2, 1: part or 0, 2: level or 0})
            return
        current = db.get_refine_levels(char_id).get(str(part), 0)
        cur_row = GD.refine_data(part, level - 1, profession)
        if cur_row is None:
            # nothing to upgrade from (part already maxed or bad profession)
            s.respond(msg, {0: 2, 1: part, 2: level})
            return
        # materials: normal attempt uses CostId1/Cost2; safe uses SaftyId.
        cost_items = {}      # item_id -> count
        money_type = self._int(cur_row.get("MoneyType"), 0)
        money_cost = self._int(cur_row.get("MoneyCost"), 0)
        if safe:
            if cur_row.get("SaftyId"):
                cost_items[int(cur_row["SaftyId"])] = \
                    self._int(cur_row.get("SaftyCost"), 0)
        else:
            if cur_row.get("CostId1"):
                cost_items[int(cur_row["CostId1"])] = \
                    max(1, self._int(cur_row.get("Cost1"), 1))
            if cur_row.get("CostId2"):
                cost_items[int(cur_row["CostId2"])] = \
                    self._int(cur_row.get("Cost2"), 0)
        currency = (economy.CURRENCY_GOLD if money_type == 0
                    else economy.CURRENCY_DIAMOND)
        if db.get_currency(char_id, currency) < money_cost:
            log.info("refine fail: %s lacks money (need %d)",
                     row["name"], money_cost)
            s.respond(msg, {0: 2, 1: part, 2: current})
            return
        for iid, cnt in cost_items.items():
            if db.get_item_count(char_id, iid) < cnt:
                log.info("refine fail: %s lacks item %d (need %d)",
                         row["name"], iid, cnt)
                s.respond(msg, {0: 2, 1: part, 2: current})
                return
        # consume the attempt (money always; materials as above)
        if money_cost:
            db.add_currency(char_id, currency, -money_cost)
        for iid, cnt in cost_items.items():
            db.add_item(char_id, iid, -cnt)
        chance = self._int(cur_row.get("Chance"), 0)
        success = safe or (chance >= 100) \
            or random.randint(1, 100) <= chance
        if not success:
            self._refresh_attr_push(s, char_id)
            self._sync_backpack(s, char_id)
            log.info("char %s refine part %d failed at lvl %d",
                     row["name"], part, level)
            s.respond(msg, {0: 2, 1: part, 2: current})
            return
        db.set_refine_level(char_id, part, level)
        refine = db.get_refine_levels(char_id)
        allstar = sum(int(v) for v in refine.values())
        self._refresh_attr_push(s, char_id)
        self._sync_backpack(s, char_id)
        s.respond(msg, {0: 0, 1: part, 2: level, 3: allstar})
        log.info("char %s refine part %d -> lvl %d (allstar %d)",
                 row["name"], part, level, allstar)

    async def h_equip_badge(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        index_id = msg.body.get(0)
        brow = db.get_item_by_index(char_id, index_id)
        if brow is None:
            s.respond(msg, {0: 2})
            return
        item_id = brow["item_id"]
        idef = economy.ITEMS.get(item_id)
        if idef is None or idef.get("type") != "badge":
            s.respond(msg, {0: 2})
            return
        db.add_item(char_id, item_id, -brow["count"])
        data = db.get_char_data(char_id)
        data["worn_badge"] = item_id
        db.set_char_data(char_id, data)
        s.respond(msg, {0: 0})
        s.push(P.UPDATE_ITEM, P.encode_update_item(
            P.CONTAINER_BADGE_BACKPACK, index_id))
        self._sync_badges(s, char_id)

    async def h_unequip_badge(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        data = db.get_char_data(char_id)
        old = data.pop("worn_badge", None)
        if old is None:
            s.respond(msg, {0: 2})
            return
        db.set_char_data(char_id, data)
        db.add_item(char_id, old, 1)
        s.respond(msg, {0: 0})
        s.push(P.UPDATE_ITEM, P.encode_update_item(
            P.CONTAINER_BADGE_BACKPACK, db.get_item_index(char_id, old),
            P.encode_gameitem(db.get_item_index(char_id, old), old)))
        self._sync_badges(s, char_id)

    async def h_badge_merge(self, s: Session, msg) -> None:
        """badge_merge (199): merge `UpgradeCount` copies of badge N + cash
        into one badge N+1 (the BadgeMergeRootLogic flow).

        Evidence: BadgeMergeRootLogic.ClickMergeOne/All sends {indexId(0),
        nextItemId(1)=source id+1 as STRING, count(2)} and considers
        state==0 a success. Costs come from the source row's BadgeData
        UpgradeCost (cash) and UpgradeCount (copies consumed per merge).
        """
        row = self._require_char(s)
        if row is None:
            return
        db = self.server.db
        char_id = row["id"]
        index_id = msg.body.get(0)
        next_id = sproto.as_str(msg.body.get(1))
        count = self._int(msg.body.get(2), 0)
        brow = db.get_item_by_index(char_id, index_id)
        if brow is None or count < 1:
            s.respond(msg, {0: 2})
            return
        item_id = brow["item_id"]
        idef = economy.ITEMS.get(item_id)
        if idef is None or idef.get("type") != "badge":
            s.respond(msg, {0: 2})
            return
        try:
            next_int = int(next_id)
        except (TypeError, ValueError):
            next_int = 0
        if next_int != item_id + 1:
            # merges only advance to the immediately higher badge id
            s.respond(msg, {0: 2})
            return
        src = GD.badge_rows().get(str(item_id))
        if src is None:
            s.respond(msg, {0: 2})
            return
        per = self._int(src.get("UpgradeCount"), 0)
        cost = self._int(src.get("UpgradeCost"), 0)
        need_src = per * count
        need_cash = cost * count
        if brow["count"] < need_src:
            s.respond(msg, {0: 2})
            return
        if db.get_currency(char_id, economy.CURRENCY_GOLD) < need_cash:
            s.respond(msg, {0: 3})  # not enough cash
            return
        db.add_item(char_id, item_id, -need_src)
        db.add_item(char_id, next_int, count)
        db.add_currency(char_id, economy.CURRENCY_GOLD, -need_cash)
        s.respond(msg, {0: 0})
        left = db.get_item_count(char_id, item_id)
        if left > 0:
            s.push(P.UPDATE_ITEM, P.encode_update_item(
                P.CONTAINER_BADGE_BACKPACK, index_id,
                P.encode_gameitem(index_id, item_id, stack=left)))
        else:
            s.push(P.UPDATE_ITEM, P.encode_update_item(
                P.CONTAINER_BADGE_BACKPACK, index_id))
        s.push(P.UPDATE_ITEM, P.encode_update_item(
            P.CONTAINER_BADGE_BACKPACK, db.get_item_index(char_id, next_int),
            P.encode_gameitem(db.get_item_index(char_id, next_int), next_int,
                              stack=db.get_item_count(char_id, next_int))))
        self._sync_badges(s, char_id)
        log.info("%s merged %d badges into %s",
                 row["name"], count, next_id)

    async def h_equip_inhert(self, s: Session, msg) -> None:
        """equip_inhert (184): transfer an equipment item's upgrade levels onto
        another item of the same slot, destroying the source.

        Evidence: analysis/InhertUIRootLogic.cs ClickInhertBtn sends
        {containertype1, indexId1, containertype2, indexId2} after picking a
        level-DOWN (source) piece and a level-UP (target) piece; the response
        {state(0), containertype1(1), containertype2(2), item1(3), item2(4)}
        updates both GameItems in place (response.state != 0 shows "#{100922}").
        The client computes its cost as costCoinsN(==1) * levels gained.

        The v1.19 client uses the equip-upgrade EXP curve
        (EquipData.GetUpgradeLevelByExp) to decide the exact levels gained;
        this server tracks a single per-item upgrade `level` (gameitem tag 3),
        so the source's whole level is added to the target. Documented in
        docs/FEATURE_COVERAGE.md.
        """
        row = self._require_char(s)
        if row is None:
            return
        db = self.server.db
        char_id = row["id"]
        c1 = self._int(msg.body.get(1))
        index1 = self._int(msg.body.get(0))
        c2 = self._int(msg.body.get(3))
        index2 = self._int(msg.body.get(2))

        def _locate(container, index):
            """(item_id, bag_index_or_None) for a (containerType, indexId)."""
            if index is None:
                return None, None
            if container == 1:                     # EQUIPPACK: 10000+slot
                item_id = db.get_equipped(char_id, index - 10000)
                return item_id, None
            if container == 0:                     # EQUIP_BACKPACK (bag)
                b = db.get_item_by_index(char_id, index)
                return (b["item_id"], index) if b else (None, None)
            return None, None

        src_id, src_bag = _locate(c1, index1)
        dst_id, dst_bag = _locate(c2, index2)
        if src_id is None or dst_id is None:
            s.respond(msg, {0: 2})
            return
        sdef = economy.ITEMS.get(src_id, {})
        ddef = economy.ITEMS.get(dst_id, {})
        if sdef.get("type") != "equipment" or ddef.get("type") != "equipment":
            s.respond(msg, {0: 2})
            return
        if sdef.get("subtype") != ddef.get("subtype"):
            # inherit only applies within the same equip slot family
            s.respond(msg, {0: 2})
            return
        attrs = db.list_item_attrs(char_id)
        src_level = int(attrs.get(src_id, {}).get("level", 0) or 0)
        dst_level = int(attrs.get(dst_id, {}).get("level", 0) or 0)
        gained = max(0, src_level - 0)
        if gained == 0:
            s.respond(msg, {0: 2})  # source has nothing to give
            return
        cost = gained                       # costCoinsN == 1
        if db.get_currency(char_id, economy.CURRENCY_GOLD) < cost:
            s.respond(msg, {0: 3})
            return
        db.add_currency(char_id, economy.CURRENCY_GOLD, -cost)
        new_dst_level = dst_level + gained
        # consume the source (destroy its stack + attrs) and bump the target
        if src_bag is not None:
            db.add_item(char_id, src_id, -1)
        db.set_item_attr(char_id, dst_id, level=new_dst_level)
        dst_index = dst_bag if dst_bag is not None \
            else db.get_item_index(char_id, dst_id)
        s.respond(msg, {0: 0, 1: c1, 2: c2,
                        3: P.encode_gameitem(index1, src_id, level=0),
                        4: P.encode_gameitem(dst_index, dst_id,
                                             level=new_dst_level)})
        # live-update the client's copies of both items, then refresh power
        s.push(P.UPDATE_ITEM, P.encode_update_item(c1, index1))
        s.push(P.UPDATE_ITEM, P.encode_update_item(
            c2, dst_index,
            P.encode_gameitem(dst_index, dst_id, level=new_dst_level)))
        self._refresh_attr_push(s, char_id)
        self._sync_backpack(s, char_id)
        log.info("%s inherited %d levels from %s onto %s",
                 row["name"], gained, src_id, dst_id)

    async def h_equip_fashion(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        index_id = msg.body.get(0)
        brow = db.get_item_by_index(char_id, index_id)
        if brow is None:
            s.respond(msg, {0: 2})
            return
        item_id = brow["item_id"]
        idef = economy.ITEMS.get(item_id)
        if idef is None or idef.get("type") != "fashion":
            s.respond(msg, {0: 2})
            return
        db.add_item(char_id, item_id, -brow["count"])
        data = db.get_char_data(char_id)
        data["worn_fashion"] = item_id
        db.set_char_data(char_id, data)
        s.respond(msg, {0: 0})
        s.push(P.UPDATE_ITEM, P.encode_update_item(
            P.CONTAINER_FASHION_BACKPACK, index_id))
        self._sync_fashion(s, char_id)

    async def h_unequip_fashion(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        data = db.get_char_data(char_id)
        old = data.pop("worn_fashion", None)
        if old is None:
            s.respond(msg, {0: 2})
            return
        db.set_char_data(char_id, data)
        db.add_item(char_id, old, 1)
        s.respond(msg, {0: 0})
        s.push(P.UPDATE_ITEM, P.encode_update_item(
            P.CONTAINER_FASHION_BACKPACK, db.get_item_index(char_id, old),
            P.encode_gameitem(db.get_item_index(char_id, old), old)))
        self._sync_fashion(s, char_id)

    async def h_open_item_package(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        item_id = msg.body.get(0)
        idef = economy.ITEMS.get(item_id)
        if idef is None or idef.get("type") != "package":
            s.respond(msg, {0: 2})
            return
        if db.get_item_count(char_id, item_id) < 1:
            s.respond(msg, {0: 3})
            return
        db.add_item(char_id, item_id, -1)
        contents = idef.get("contents", {})
        gold = idef.get("gold", 0)
        if gold:
            db.add_currency(char_id, economy.CURRENCY_GOLD, gold)
        stacks = []
        for iid, cnt in contents.items():
            db.add_item(char_id, iid, cnt)
            stacks.append(P.encode_reward_item(iid, cnt))
        s.respond(msg, {0: 0, 1: sproto.encode_object_array(stacks)})
        self._sync_backpack(s, char_id)

    async def h_request_update_storagepack(self, s: Session, msg) -> None:
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        rows = self.server.db.list_storage(row["id"])
        blobs = [P.encode_item_stack(r["item_id"], r["count"]) for r in rows]
        s.respond(msg, {0: sproto.encode_object_array(blobs)})

    async def h_put_item_storagepack(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        item_id = msg.body.get(0)
        count = msg.body.get(1, 1)
        if db.get_item_count(char_id, item_id) < count:
            s.respond(msg, {0: 2})
            return
        db.add_item(char_id, item_id, -count)
        db.add_storage(char_id, item_id, count)
        s.respond(msg, {0: 0})
        self._sync_backpack(s, char_id)

    async def h_take_item_storagepack(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        item_id = msg.body.get(0)
        count = msg.body.get(1, 1)
        if db.get_storage_count(char_id, item_id) < count:
            s.respond(msg, {0: 2})
            return
        db.add_storage(char_id, item_id, -count)
        db.add_item(char_id, item_id, count)
        s.respond(msg, {0: 0})
        self._sync_backpack(s, char_id)

    async def h_request_random_name(self, s: Session, msg) -> None:
        sex = msg.body.get(0, 0)
        first = ["Johnny", "Vito", "Lucky", "Tony", "Frankie", "Sonny"] \
            if not sex else ["Maria", "Angela", "Rosa", "Gina", "Carmela"]
        last = ["Gambino", "Corleone", "Moretti", "Santoro", "Bianchi"]
        import random
        name = "%s %s" % (random.choice(first), random.choice(last))
        s.respond(msg, {0: name})

    async def h_change_item_state(self, s: Session, msg) -> None:
        # change_item_state {0 indexId, 1 type}: the "New" badge is cleared
        # client-side (gameitem.parm[5] -> 1) and the server persists it so
        # re-fetched / re-equipped items don't show "New" again.
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        index_id = msg.body.get(0)
        if index_id is not None:
            self.server.db.mark_item_viewed(row["id"], int(index_id))
        s.respond(msg, {0: 0})

    # ------------------------------------------------------------------
    # combat / npcs
    # ------------------------------------------------------------------
    def _player_attack_power(self, char_id: int) -> int:
        db = self.server.db
        attack = economy.PLAYER_BASE_ATTACK
        weapon = db.get_equipped(char_id, 0)
        if weapon is not None:
            attack += economy.ITEMS.get(weapon, {}).get("power", 0)
        badge = db.get_char_data(char_id).get("worn_badge")
        if badge:
            attack += economy.ITEMS.get(badge, {}).get("power", 0)
        return attack

    def _sync_skills(self, s: Session, char_id: int) -> None:
        # The client parses tag 0 as map<string, skill_info>: an object array
        # of skill_info blobs whose string skillId becomes the dict key.
        # Elements must be skill_info objects (string skillId!) or the client
        # throws "invalid pos" inside read_string and drops the push.
        # indexPos/indexPos2 replicate the dev template (combo attacks off the
        # bar, dodge on slot 0, weapon skill on slot 1; persisted drags win).
        rows = self.server.db.list_skills(char_id)
        pos = GD.build_skill_positions(
            [r["skill_id"] for r in rows],
            persisted_pos={r["skill_id"]: r["pos"] for r in rows})
        blobs = [P.encode_skill_info(
            r["skill_id"], r["level"], index_pos=pos[r["skill_id"]][0],
            index_pos2=pos[r["skill_id"]][1]) for r in rows]
        s.push(P.SYNC_SKILL_INFO, {0: sproto.encode_object_array(blobs)})

    async def h_skill_use(self, s: Session, msg) -> None:
        wp = s.world_player
        if wp is None:
            return
        # skill_use.request {targetId(0), skillId(1 STRING), combo(2 bool)}
        target_id = msg.body.get(0)
        skill_id = msg.body.get(1, "")
        # ret_skill_use {sendderId(0), targetId(1), skillId(2 STRING)}
        self.server.world.broadcast(
            wp.map_id, P.RET_SKILL_USE,
            {0: wp.char_id, 1: target_id, 2: str(skill_id)}, exclude=None)

    async def h_attack_local_npc(self, s: Session, msg) -> None:
        db = self.server.db
        wp = s.world_player
        if wp is None:
            return
        # npcid is an int on attack_local_npc but a STRING on local_npc_die
        npc_id = self._int(msg.body.get(0))
        # skillId arrives as a STRING (SprotoType.attack_local_npc)
        skill_id = self._int(msg.body.get(1), 1)
        npc = self.server.world.get_npc(wp.map_id, npc_id)
        if npc is None:
            s.respond(msg, {0: 2})   # unknown
            return
        if npc.dead:
            # lazy respawn: the NPC is back at full strength for this fight
            self.server.world.respawn_npc(npc)
        skill = economy.SKILLS.get(skill_id, {"damage": 5})
        skill_level = db.get_skill(wp.char_id, skill_id)
        if skill_level is not None:
            skill = dict(skill)
            skill["damage"] += 5 * (skill_level["level"] - 1)
        attack = self._player_attack_power(wp.char_id)
        damage = attack + skill["damage"]
        npc.hp = max(0, npc.hp - damage)
        # damage popup to everyone on the map — show_damage_board carries
        # an object array of acceptdamge at tag 0 (client: request.damges)
        self.server.world.broadcast(
            wp.map_id, P.SHOW_DAMAGE_BOARD,
            {0: P.encode_damage_board([P.encode_acceptdamge(
                npc_id, damage, str(skill_id))])})
        if npc.hp > 0:
            s.respond(msg, {0: 0})
            # the NPC fights back
            hp, max_hp = db.get_hp(wp.char_id)
            counter = self.server.world.npc_attack(npc)
            hp = db.set_hp(wp.char_id, hp - counter)
            self.server.world.broadcast(
                wp.map_id, P.ACCEPT_DAMGE,
                {0: P.encode_damage_board([P.encode_acceptdamge(
                    wp.char_id, counter)])})
            if hp <= 0:
                wp.dead = True
                # notice_relife_player: type(0) int, cost(1) int,
                # itemId(2) STRING, characterid(3) int, name(4) STRING.
                # The client dereferences GetItemDataByID(itemId).BackPackIcon,
                # so a valid (string) item id is mandatory — the revive
                # potion row from ItemData.
                self.server.world.broadcast(
                    wp.map_id, P.NOTICE_RELIFE_PLAYER,
                    {0: 1, 1: 0, 2: "9011", 3: wp.char_id, 4: wp.name})
            return
        # --- npc died ---
        exp, gold, drops = self.server.world.kill_npc(npc, wp.char_id, wp.name)
        # local_npc_die.npcid is a STRING on the client (read_string) — send
        # the npc's NpcData row id, which is also what FindObjInScene keys on
        # via ObjInitNpcData (mServerID is the int id; the death lookup uses
        # the row id, matching what npc_create carried).
        self.server.world.broadcast(
            wp.map_id, P.LOCAL_NPC_DIE,
            {0: economy.NPC_KINDS[npc.kind]["npcdataid"], 3: 0})
        s.respond(msg, {0: 0})
        for item_id, cnt in drops.items():
            db.add_item(wp.char_id, item_id, cnt)
            # drop_item_info's body IS the flat SprotoType.drop_item_info
            # object (serverId/pos_x/pos_z/type/item/ownServerId) — wrapping
            # it in {0: blob} makes the real client throw on decode and
            # freeze the moment loot drops.
            self.server.world.broadcast(
                wp.map_id, P.DROP_ITEM_INFO,
                P.encode_drop_item_info(npc_id, item_id, cnt,
                                        npc.pos["x"], npc.pos["z"]))
        if gold:
            db.add_currency(wp.char_id, economy.CURRENCY_GOLD, gold)
        level, exp_left = db.add_exp(wp.char_id, exp)
        gold_total = db.get_currency(wp.char_id, economy.CURRENCY_GOLD)
        hp, max_hp = db.get_hp(wp.char_id)
        # aoi_update_attribute is the client's real exp/level/hp/money sync
        # (ExpLineRootLogic.UpdateExp); sync_common_data is serverTime state
        # and must NOT carry level/exp.
        s.push_raw(P.AOI_UPDATE_ATTRIBUTE, P.encode_aoi_update_attribute(
            wp.char_id, hp, exp_left, level, max_hp, gold_total))
        self._sync_backpack(s, wp.char_id)
        log.info("char %d killed npc %d (exp +%d gold +%d)", wp.char_id,
                 npc_id, exp, gold)

    async def h_local_npc_die(self, s: Session, msg) -> None:
        # client-confirmed npc death (copy scenes); treat as an attack result
        await self.h_attack_local_npc(s, msg)

    async def h_accept_damage(self, s: Session, msg) -> None:
        wp = s.world_player
        if wp is None:
            return
        # accept_damge body is SprotoType.accept_damge.request: damges(0) is
        # an OBJECT ARRAY of acceptdamge — mirror it to the map verbatim.
        self.server.world.broadcast(
            wp.map_id, P.ACCEPT_DAMGE,
            {0: sproto.encode_object_array(msg.body.get(0) or [])},
            exclude=None)
        s.respond(msg, {})

    async def h_relife_player(self, s: Session, msg) -> None:
        db = self.server.db
        wp = s.world_player
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        max_hp = db.get_hp(row["id"])[1]
        db.set_hp(row["id"], max_hp)
        if wp is not None:
            wp.dead = False
        s.respond(msg, {0: 0})
        if wp is not None:
            self.server.world.broadcast(
                wp.map_id, P.AOI_RELIFE_PLAYER, {0: wp.char_id})

    async def h_skill_level_up(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        char_id = row["id"]
        skill_id = msg.body.get(0)
        if skill_id not in economy.SKILLS:
            s.respond(msg, {0: 2})
            return
        gold = db.get_currency(char_id, economy.CURRENCY_GOLD)
        if gold < economy.SKILL_LEVELUP_COST:
            s.respond(msg, {0: 3})
            return
        db.add_currency(char_id, economy.CURRENCY_GOLD,
                        -economy.SKILL_LEVELUP_COST)
        db.learn_skill(char_id, skill_id)
        s.respond(msg, {0: 0})
        self._sync_skills(s, char_id)

    async def h_change_skill_position(self, s: Session, msg) -> None:
        """Persist a skill's bar slot (change_skill_position tag 192).

        ObjMainPlayer.ChangeSkillPosition/RemoveSkillPosition send
        {skillId(0) string, indexPos(1) int} whenever the player drags a
        skill onto/off a bar slot; indexPos 10 = unassigned, 4..9 = a slot.
        The client applies the change locally immediately, so this only
        records the assignment for the next spawn/sync (the skill_info blobs
        encode the persisted slot).
        """
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        skill_id = self._int(msg.body.get(0), 0)
        pos = int(msg.body.get(1, 10))
        self.server.db.set_skill_pos(row["id"], skill_id, pos)
        s.respond(msg, {0: 0})
        self._sync_skills(s, row["id"])

    async def h_change_skill_index(self, s: Session, msg) -> None:
        """Persist the selected skill plan (change_skill_index tag 316).

        The client flips PlayerData.SkillIndex (0/1) when the player toggles
        plan 1/2 and reports it here; it is stored so the plan survives a
        reconnect.
        """
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        self.server.db.set_char_data(row["id"], {"skill_index": int(msg.body.get(0, 0))})
        s.respond(msg, {0: 0})

    # ------------------------------------------------------------------
    # guilds
    # ------------------------------------------------------------------
    def _guild_blob(self, g) -> bytes:
        members = self.server.db.guild_member_count(g["id"])
        return P.encode_guild_info(g["id"], g["name"], g["leader"],
                                   members, g["notice"], g["gold"], g["level"])

    def _require_guild(self, s: Session):
        row = self._require_char(s)
        if row is None:
            return None, None
        g = self.server.db.get_guild_by_member(row["id"])
        return row, g

    async def h_guild_create(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        if db.get_guild_by_member(row["id"]) is not None:
            s.respond(msg, {0: 2})   # already in a guild
            return
        name = msg.body.get(0, "")
        g = db.create_guild(name, row["name"])
        if g is None:
            s.respond(msg, {0: 3})   # name taken
            return
        db.add_guild_member(g["id"], row["id"], row["name"], job=0)
        db.add_guild_log(g["id"], "%s founded the guild" % row["name"])
        s.respond(msg, {0: 0, 1: g["id"]})

    async def h_guild_join(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        if db.get_guild_by_member(row["id"]) is not None:
            s.respond(msg, {0: 2})
            return
        guild_id = msg.body.get(0)
        g = db.get_guild(guild_id)
        if g is None:
            s.respond(msg, {0: 3})
            return
        db.add_guild_request(guild_id, row["id"], row["name"])
        s.respond(msg, {0: 0})
        # notify online officers/leader
        for m in db.list_guild_members(guild_id):
            if m["job"] in (0, 1):
                other = self.server.world.get_player_anywhere(m["char_id"])
                if other is not None:
                    other.conn.push(P.SYNC_GUILD_NEW_MEMBER,
                                    {0: row["name"]})

    async def h_guild_leave(self, s: Session, msg) -> None:
        db = self.server.db
        row, g = self._require_guild(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        if g is None:
            s.respond(msg, {0: 2})
            return
        db.remove_guild_member(g["id"], row["id"])
        db.add_guild_log(g["id"], "%s left the guild" % row["name"])
        s.respond(msg, {0: 0})

    async def h_guild_kick(self, s: Session, msg) -> None:
        db = self.server.db
        row, g = self._require_guild(s)
        if row is None or g is None:
            s.respond(msg, {0: 1})
            return
        me = db.get_guild_member(g["id"], row["id"])
        if me is None or me["job"] not in (0, 1):
            s.respond(msg, {0: 2})   # no permission
            return
        # target is a characterId on the wire (SprotoType.guild_kick)
        target_id = self._int(msg.body.get(0))
        target = None
        for m in db.list_guild_members(g["id"]):
            if m["char_id"] == target_id:
                target = m
        if target is None or target["job"] == 0:
            s.respond(msg, {0: 3})
            return
        db.remove_guild_member(g["id"], target["char_id"])
        db.add_guild_log(g["id"], "%s kicked %s" %
                         (row["name"], target["name"]))
        s.respond(msg, {0: 0})

    async def h_guild_job_change(self, s: Session, msg) -> None:
        db = self.server.db
        row, g = self._require_guild(s)
        if row is None or g is None:
            s.respond(msg, {0: 1})
            return
        me = db.get_guild_member(g["id"], row["id"])
        if me is None or me["job"] != 0:
            s.respond(msg, {0: 2})   # leader only
            return
        # client sends the member characterId (SprotoType.guild_job_change)
        target_id = self._int(msg.body.get(0))
        job = msg.body.get(1, 2)
        for m in db.list_guild_members(g["id"]):
            if m["char_id"] == target_id:
                db.set_guild_job(g["id"], m["char_id"], job)
                s.respond(msg, {0: 0})
                return
        s.respond(msg, {0: 3})

    async def h_guild_req_list(self, s: Session, msg) -> None:
        db = self.server.db
        row, g = self._require_guild(s)
        if row is None or g is None:
            s.respond(msg, {0: 1})
            return
        reqs = db.list_guild_requests(g["id"])
        blobs = [P.encode_guild_member(r["name"], 2) for r in reqs]
        s.respond(msg, {0: sproto.encode_object_array(blobs)})

    async def h_guild_req_info(self, s: Session, msg) -> None:
        row, g = self._require_guild(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        if g is None:
            s.respond(msg, {0: 2})
            return
        s.respond(msg, {0: self._guild_blob(g)})

    async def h_guild_approve(self, s: Session, msg) -> None:
        db = self.server.db
        row, g = self._require_guild(s)
        if row is None or g is None:
            s.respond(msg, {0: 1})
            return
        me = db.get_guild_member(g["id"], row["id"])
        if me is None or me["job"] not in (0, 1):
            s.respond(msg, {0: 2})
            return
        # client sends the applicant's characterId (SprotoType.guild_approve_resverve)
        target_id = self._int(msg.body.get(0))
        approve = msg.body.get(1, 0)
        target = None
        for r in db.list_guild_requests(g["id"]):
            if r["char_id"] == target_id:
                target = r
        if target is None:
            s.respond(msg, {0: 3})
            return
        db.remove_guild_request(g["id"], target["char_id"])
        if approve:
            db.add_guild_member(g["id"], target["char_id"], target["name"])
            db.add_guild_log(g["id"], "%s joined the guild" % target["name"])
        s.respond(msg, {0: 0})

    async def h_req_guild_notice(self, s: Session, msg) -> None:
        row, g = self._require_guild(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        if g is None:
            s.respond(msg, {0: 2})
            return
        members = [P.encode_guild_member(m["name"], m["job"], online=self.server
                                         .world.get_player_anywhere(m["char_id"])
                                         is not None)
                   for m in self.server.db.list_guild_members(g["id"])]
        s.respond(msg, {
            0: self._guild_blob(g),
            1: sproto.encode_object_array(members),
        })

    async def h_req_open_guild_shop(self, s: Session, msg) -> None:
        row, g = self._require_guild(s)
        if row is None or g is None:
            s.respond(msg, {0: 1})
            return
        goods = [P.encode_shop_good(item["goods_id"], item["item_id"],
                                    item["count"], economy.CURRENCY_GOLD,
                                    item["price"])
                 for item in economy.GUILD_SHOP]
        s.respond(msg, {0: 0, 1: sproto.encode_object_array(goods)})

    async def h_req_buy_guild_goods(self, s: Session, msg) -> None:
        db = self.server.db
        row, g = self._require_guild(s)
        if row is None or g is None:
            s.respond(msg, {0: 1})
            return
        goods_id = msg.body.get(0)
        good = next((x for x in economy.GUILD_SHOP
                     if x["goods_id"] == goods_id), None)
        if good is None:
            s.respond(msg, {0: 2})
            return
        if g["gold"] < good["price"]:
            s.respond(msg, {0: 3})   # guild funds too low
            return
        db.add_guild_gold(g["id"], -good["price"])
        db.add_item(row["id"], good["item_id"], good["count"])
        s.respond(msg, {0: 0})
        self._sync_backpack(s, row["id"])

    async def h_guild_log(self, s: Session, msg) -> None:
        row, g = self._require_guild(s)
        if row is None or g is None:
            s.respond(msg, {0: 1})
            return
        entries = [sproto.encode_object({0: r["entry"], 1: r["created_at"]})
                   for r in self.server.db.list_guild_log(g["id"])]
        s.respond(msg, {0: sproto.encode_object_array(entries)})

    async def h_guild_donate(self, s: Session, msg) -> None:
        db = self.server.db
        row, g = self._require_guild(s)
        if row is None or g is None:
            s.respond(msg, {0: 1})
            return
        # amount arrives as a string (SprotoType.guild_donate)
        amount = self._int(msg.body.get(0), 0)
        if amount <= 0 or db.get_currency(row["id"],
                                          economy.CURRENCY_GOLD) < amount:
            s.respond(msg, {0: 2})
            return
        db.add_currency(row["id"], economy.CURRENCY_GOLD, -amount)
        gold = db.add_guild_gold(g["id"], amount)
        db.add_guild_log(g["id"], "%s donated %d gold" % (row["name"], amount))
        s.respond(msg, {0: 0, 1: gold})

    async def h_search_guild(self, s: Session, msg) -> None:
        pattern = msg.body.get(0, "")
        guilds = self.server.db.search_guilds(pattern)
        blobs = [self._guild_blob(g) for g in guilds]
        s.respond(msg, {0: sproto.encode_object_array(blobs)})

    # ------------------------------------------------------------------
    # friends
    # ------------------------------------------------------------------
    def _find_character_by_name(self, name: str):
        # simple lookup used by friends/mail; fine at revival scale
        return self.server.db._conn.execute(
            "SELECT * FROM characters WHERE name = ?", (name,)
        ).fetchone()

    async def h_add_friend(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        # client sends the target characterId (SprotoType.add_friend)
        target_id = self._int(msg.body.get(0))
        target = db.get_character(target_id) if target_id else None
        if target is None:
            s.respond(msg, {0: 2})
            return
        db.add_friend(row["id"], target["id"])
        db.add_friend(target["id"], row["id"])
        # ret_add_friend carries ONE friend_info object (see encode_friend_entry)
        online = self.server.world.get_player_anywhere(target["id"]) is not None
        s.respond(msg, {0: P.encode_friend_entry(
            target["id"], target["name"], target["level"], online)})
        other = self.server.world.get_player_anywhere(target["id"])
        if other is not None:
            other.conn.push(P.NOTICE_ADD_FRIEND, {0: P.encode_friend_entry(
                row["id"], row["name"], row["level"], True)})

    async def h_del_friend(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        target_id = self._int(msg.body.get(0))
        target = db.get_character(target_id) if target_id else None
        if target is None:
            s.respond(msg, {0: 2})
            return
        db.remove_friend(row["id"], target["id"])
        db.remove_friend(target["id"], row["id"])
        s.respond(msg, {0: 0})
        other = self.server.world.get_player_anywhere(target["id"])
        if other is not None:
            other.conn.push(P.BE_DELETED_FRIEND, {0: row["id"]})

    async def h_ask_character_info(self, s: Session, msg) -> None:
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        # client sends the characterId (SprotoType.ask_character_info)
        target_id = self._int(msg.body.get(0))
        target = self.server.db.get_character(target_id) if target_id else None
        if target is None:
            s.respond(msg, {0: 2})
            return
        online = self.server.world.get_player_anywhere(target["id"]) is not None
        s.respond(msg, {0: P.encode_friend_entry(
            target["id"], target["name"], target["level"], online)})

    async def h_sync_friend_info(self, s: Session, msg) -> None:
        await self._push_friend_info(s)

    async def _push_friend_info(self, s: Session) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            return
        # The client's syn_friend_info handler adds ONE friend per push, so
        # send one friend_info object per message (empty pushes are fine and
        # simply no-op client-side — HasFriend is false).
        for f in db.list_friends(row["id"]):
            fr = db.get_character(f["friend_id"])
            if fr is None:
                continue
            online = self.server.world.get_player_anywhere(fr["id"]) is not None
            s.push(P.SYN_FRIEND_INFO, {0: P.encode_friend_entry(
                fr["id"], fr["name"], fr["level"], online)})

    # ------------------------------------------------------------------
    # mail
    # ------------------------------------------------------------------
    async def h_send_mail(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        # client sends the recipient's characterId (0) and the message (1);
        # a second content field is a server-side extension for tests.
        to_id = self._int(msg.body.get(0))
        body = msg.body.get(1, "") if msg.body.get(2) is None \
            else msg.body.get(2, "")
        title = "" if msg.body.get(2) is None else msg.body.get(1, "")
        target = self.server.db.get_character(to_id) if to_id else None
        if target is None:
            s.respond(msg, {0: 2})
            return
        db.send_mail(target["id"], row["name"], title, body)
        s.respond(msg, {0: 0})
        other = self.server.world.get_player_anywhere(target["id"])
        if other is not None:
            other.conn.push(P.MAIL_UPDATE,
                            {0: P.encode_mail(0, row["name"], title, body)})

    async def h_mail_operation(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        mail_id = msg.body.get(0)
        op = msg.body.get(1, 0)
        mail = db.get_mail(row["id"], mail_id)
        if mail is None:
            s.respond(msg, {0: 2})
            return
        if op == 1 and not mail["collected"]:   # collect attachment
            if mail["gold"]:
                db.add_currency(row["id"], economy.CURRENCY_GOLD, mail["gold"])
            if mail["diamond"]:
                db.add_currency(row["id"], economy.CURRENCY_DIAMOND,
                                mail["diamond"])
            db.set_mail_collected(mail_id)
        elif op == 2:                            # delete
            db.delete_mail(row["id"], mail_id)
        s.respond(msg, {0: 0})

    async def h_send_mail_box(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        mails = [P.encode_mail(m["id"], m["sender"], m["title"], m["body"],
                               m["gold"], m["diamond"], m["collected"])
                 for m in db.list_mails(row["id"])]
        s.respond(msg, {0: sproto.encode_object_array(mails)})

    # ------------------------------------------------------------------
    # daily missions / sign-in
    # ------------------------------------------------------------------
    async def h_request_daily_mission(self, s: Session, msg) -> None:
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        blobs = [P.encode_mission_state(mid, 0, 0)
                 for mid in economy.DAILY_MISSION_IDS]
        s.respond(msg, {0: sproto.encode_object_array(blobs)})

    def _day_index(self) -> int:
        return int(time.time()) // 86400

    async def h_sign_week(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        key = "sign_week_%d" % (self._day_index() // 7)
        days = db.get_progress(row["id"], key)
        if days >= 7:
            s.respond(msg, {0: 2, 1: days})   # already signed all week
            return
        db.set_progress(row["id"], key, days + 1)
        reward = 200 * (days + 1)
        db.add_currency(row["id"], economy.CURRENCY_GOLD, reward)
        s.respond(msg, {0: 0, 1: days + 1})
        s.push(P.SHOW_REWARD_ITEMS_TIPS,
               {0: reward, 1: 0, 2: sproto.encode_object_array([])})

    async def h_sign_30_day(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        key = "sign30_%d" % (self._day_index() // 30)
        days = db.get_progress(row["id"], key)
        if days >= 30:
            s.respond(msg, {0: 2, 1: days})
            return
        db.set_progress(row["id"], key, days + 1)
        reward_diamond = 2 * (days + 1)
        db.add_currency(row["id"], economy.CURRENCY_DIAMOND, reward_diamond)
        s.respond(msg, {0: 0, 1: days + 1})
        s.push(P.SHOW_REWARD_ITEMS_TIPS,
               {0: 0, 1: reward_diamond, 2: sproto.encode_object_array([])})

    # ------------------------------------------------------------------
    # mounts / cars
    # ------------------------------------------------------------------
    async def h_request_mount_info(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        entries = [P.encode_mount_info(r["car_id"], True, bool(r["using_car"]))
                   for r in db.list_cars(row["id"])]
        s.respond(msg, {0: sproto.encode_object_array(entries)})

    async def h_mount_equip(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        # mount ID arrives as a string (SprotoType.mount_equip)
        db.set_using_car(row["id"], self._int(msg.body.get(0)))
        s.respond(msg, {0: 0})

    async def h_mount_unequip(self, s: Session, msg) -> None:
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        s.respond(msg, {0: 0})

    async def h_use_mount(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        cars = db.list_cars(row["id"])
        if not cars:
            s.respond(msg, {0: 2})   # no car owned
            return
        # the client's use_mount request carries no fields: ride the mount
        # already equipped (using_car), defaulting to the first owned car.
        car_id = self._int(msg.body.get(0))
        if car_id is None:
            car_id = cars[0]["using_car"] or cars[0]["car_id"]
        db.set_using_car(row["id"], car_id)
        s.respond(msg, {0: 0})
        wp = s.world_player
        if wp is not None:
            self.server.world.broadcast(wp.map_id, P.AOI_ADD,
                                        {0: W.encode_aoi_add(wp)})

    async def h_unuse_mount(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        car = db.list_cars(row["id"])
        db.set_using_car(row["id"], car[0]["car_id"] if car else None)
        s.respond(msg, {0: 0})

    async def h_buy_car_shop(self, s: Session, msg) -> None:
        db = self.server.db
        row = self._require_char(s)
        if row is None:
            s.respond(msg, {0: 1})
            return
        # mountId arrives as a string (SprotoType.buy_car_shop)
        goods_id = self._int(msg.body.get(0))
        good = None
        for g in economy.SHOPS.get(9, {"goods": []})["goods"]:
            if g["goods_id"] == goods_id:
                good = g
        if good is None:
            s.respond(msg, {0: 2})
            return
        if db.get_currency(row["id"], good["currency"]) < good["price"]:
            s.respond(msg, {0: 3})
            return
        db.add_currency(row["id"], good["currency"], -good["price"])
        db.buy_car(row["id"], good["car_id"])
        s.respond(msg, {0: 0})
