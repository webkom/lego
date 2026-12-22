import json
import re
import time

from django.core.cache import cache

from asgiref.sync import sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django_redis import get_redis_connection

from lego.apps.users.models import User

ROOM = re.compile(r"^[a-z0-9-]{1,40}$")
MAX_MESSAGE_BYTES = 64_000
SHARED_LIST_LENGTH = 50
SHARED_KEY = "julerpg:shared"
CACHE_TIMEOUT = 60 * 60
DB_SAVE_EVERY = 10
LOG_GAMES = {"melkekrigen"}
LOG_ID = re.compile(r"[0-9]{1,15}-[0-9]{1,9}")
LOG_PAGE = 2000
MAX_ACTION_LENGTH = 200
ACTIONS_PER_MINUTE = 40


def user_key(pk) -> str:
    return f"julerpg:user:{pk}"


async def load_user(pk):
    state = await cache.aget(user_key(pk))
    if state is None:
        state = (
            await User.objects.filter(pk=pk)
            .values_list("julerpg_state", flat=True)
            .afirst()
        )
        await cache.aset(user_key(pk), state, CACHE_TIMEOUT)
    return state


def group_name(room: str) -> str:
    return f"julerpg.{room}"


@sync_to_async
def add_action(game, user, action):
    """
    Appends to an ordered log. Redis sets the time and the server sets the user,
    so a player can only choose what to try, and the game rules decide the rest.
    """
    try:
        entry = json.dumps([user.pk, user.username, action], allow_nan=False)
    except ValueError:
        return
    if len(json.dumps(action)) > MAX_ACTION_LENGTH:
        return
    redis = get_redis_connection("default")
    counter = f"game:actions:{user.pk}:{int(time.time() // 60)}"
    if redis.incr(counter) > ACTIONS_PER_MINUTE:
        return
    redis.expire(counter, 120)
    redis.xadd(f"game:log:{game}", {"e": entry})


@sync_to_async
def read_log(game, after):
    redis = get_redis_connection("default")
    rows = redis.xrange(f"game:log:{game}", min=after or "-", count=LOG_PAGE)
    seconds, microseconds = redis.time()
    return {
        "t": "log",
        "game": game,
        "now": seconds * 1000 + microseconds // 1000,
        "more": len(rows) == LOG_PAGE,
        "entries": [[pk.decode(), *json.loads(row[b"e"])] for pk, row in rows],
    }


class RelayConsumer(AsyncJsonWebsocketConsumer):
    """
    Relays messages between players in the same room and keeps an opaque
    per-user state in the database (cached) and shared lists in the cache.
    Game logic runs in the browser.
    """

    rooms: set[str]

    async def connect(self):
        self.rooms = set()
        self.unsaved = None
        self.dirty = False
        self.saved_at = 0.0
        await self.accept()

    async def disconnect(self, code):
        await self.save_user()
        for room in list(self.rooms):
            await self.leave(room)

    async def save_user(self):
        if not self.dirty:
            return
        value, self.unsaved, self.dirty = self.unsaved, None, False
        self.saved_at = time.monotonic()
        await User.objects.filter(pk=self.scope["user"].pk).aupdate(julerpg_state=value)

    async def receive(self, text_data=None, bytes_data=None, **kwargs):
        if text_data and len(text_data) <= MAX_MESSAGE_BYTES:
            await super().receive(text_data=text_data, **kwargs)

    async def receive_json(self, content, **kwargs):
        if not isinstance(content, dict):
            return
        kind, room = content.get("t"), content.get("room")
        user = self.scope["user"]
        if kind == "get":
            await self.send_json(
                {
                    "t": "state",
                    "user": await load_user(user.pk),
                    "shared": await cache.aget(SHARED_KEY, {}),
                }
            )
            return
        if kind == "set":
            self.unsaved = content.get("value")
            self.dirty = True
            await cache.aset(user_key(user.pk), self.unsaved, CACHE_TIMEOUT)
            if time.monotonic() - self.saved_at >= DB_SAVE_EVERY:
                await self.save_user()
            return
        if kind == "push":
            key = content.get("key")
            if isinstance(key, str) and ROOM.match(key):
                entry = {
                    "from": user.pk,
                    "name": user.username,
                    "value": content.get("value"),
                }
                shared = await cache.aget(SHARED_KEY, {})
                items = shared.get(key, [])
                shared[key] = [*items[-(SHARED_LIST_LENGTH - 1) :], entry]
                await cache.aset(SHARED_KEY, shared, timeout=None)
            return
        if kind in ("act", "log"):
            game = content.get("game")
            if not isinstance(game, str) or game not in LOG_GAMES:
                return
            if kind == "act":
                await add_action(game, user, content.get("action"))
                return
            after = content.get("after")
            valid = isinstance(after, str) and LOG_ID.fullmatch(after)
            await self.send_json(await read_log(game, after if valid else None))
            return
        if not isinstance(room, str) or not ROOM.match(room):
            return
        if kind == "join" and room not in self.rooms:
            self.rooms.add(room)
            await self.channel_layer.group_add(group_name(room), self.channel_name)
        elif kind == "leave" and room in self.rooms:
            await self.leave(room)
        elif kind == "send" and room in self.rooms:
            await self.broadcast(room, content.get("data"))

    async def leave(self, room):
        self.rooms.discard(room)
        await self.broadcast(room, {"t": "bye"})
        await self.channel_layer.group_discard(group_name(room), self.channel_name)

    async def broadcast(self, room, data):
        user = self.scope["user"]
        await self.channel_layer.group_send(
            group_name(room),
            {
                "type": "relay.message",
                "room": room,
                "from": user.pk,
                "name": user.username,
                "data": data,
                "sender": self.channel_name,
            },
        )

    async def relay_message(self, event):
        if event["sender"] != self.channel_name:
            await self.send_json(
                {
                    "room": event["room"],
                    "from": event["from"],
                    "name": event["name"],
                    "data": event["data"],
                }
            )
