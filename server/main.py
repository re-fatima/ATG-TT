"""Entry point: asyncio TCP server hosting the login gate (9777) and the
game server (9555).

Run with:  python -m server.main

Set ATG_FRESH_DB=1 to wipe the persisted database on startup (handy for
repeated tests that must start from a clean state).
"""

import asyncio
import logging
import os

from . import config
from . import protocol as P
from .db import Database
from .handlers import Handlers
from .session import Session
from .world import World

log = logging.getLogger("atg.main")


def _reset_db_file(path: str) -> None:
    for suffix in ("", "-wal", "-shm"):
        try:
            os.unlink(path + suffix)
        except FileNotFoundError:
            pass


class GameServer:
    def __init__(self, advertise_ip: str = None) -> None:
        if os.environ.get("ATG_FRESH_DB") == "1":
            _reset_db_file(config.DB_PATH)
        self.db = Database(config.DB_PATH)
        self.world = World()
        self.handlers = Handlers(self)
        env_ip = config.ADVERTISE_IP or advertise_ip
        # default: whatever IP the client used to reach the login gate. The
        # client resolves the game hop itself when the gate advertises the
        # same host it is already talking to.
        self.advertise_ip = env_ip or ""
        self._session_counter = 0

    def next_session(self) -> int:
        self._session_counter += 1
        return self._session_counter

    async def dispatch(self, session: Session, msg) -> None:
        if msg.type is None:
            log.warning("frame without type from %s", session.writer.get_extra_info("peername"))
            return
        log.info("recv tag=%s (%s) session=%s", msg.type, P.tag_name(msg.type), msg.session)
        handler = self.handlers.map.get(msg.type)
        if handler is None:
            log.info("unhandled protocol tag %s (%s) session=%s",
                     msg.type, P.tag_name(msg.type), msg.session)
            return
        try:
            await handler(session, msg)
        except Exception:
            log.exception("handler error for tag %s", msg.type)

    async def on_disconnect(self, session: Session) -> None:
        wp = session.world_player
        if wp is not None:
            row = self.db.get_character(wp.char_id)
            if row is not None:
                self.db.save_position(
                    wp.char_id, wp.map_id,
                    wp.pos["x"], wp.pos["y"], wp.pos["z"], wp.pos["o"])
            self.world.leave(wp)
            session.world_player = None

    async def _handle_conn(self, reader: asyncio.StreamReader,
                           writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        log.info("connection from %s", peer)
        session = Session(reader, writer, self)
        await session.run()
        log.info("connection closed %s", peer)

    async def start(self) -> None:
        if config.SINGLE_PORT:
            listener = await asyncio.start_server(
                self._handle_conn, config.BIND_HOST, config.SINGLE_PORT_NUM)
            log.info("single-port mode: listening on %s:%d "
                     "(gate + game on one port)",
                     config.BIND_HOST, config.SINGLE_PORT_NUM)
            async with listener:
                await listener.serve_forever()
            return
        gate = await asyncio.start_server(
            self._handle_conn, config.BIND_HOST, config.GATE_PORT)
        game = await asyncio.start_server(
            self._handle_conn, config.BIND_HOST, config.GAME_PORT)
        log.info("gate listening on %s:%d", config.BIND_HOST, config.GATE_PORT)
        log.info("game listening on %s:%d", config.BIND_HOST, config.GAME_PORT)
        async with gate, game:
            await asyncio.gather(gate.serve_forever(), game.serve_forever())


async def amain() -> None:
    server = GameServer()
    await server.start()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    try:
        asyncio.run(amain())
    except KeyboardInterrupt:
        log.info("shutting down")


if __name__ == "__main__":
    main()
