import re

from channels.generic.websocket import AsyncJsonWebsocketConsumer

ROOM = re.compile(r"^[a-z0-9-]{1,40}$")
MAX_MESSAGE_BYTES = 64_000
SHARED_LIST_LENGTH = 50

# In memory only: lost on restart and not shared between daphne processes
STATE: dict = {"users": {}, "shared": {}}


def group_name(room: str) -> str:
    return f"julerpg.{room}"


class RelayConsumer(AsyncJsonWebsocketConsumer):
    """
    Relays messages between players in the same room and keeps an opaque
    per-user state plus shared lists in memory. Game logic runs in the browser.
    """

    rooms: set[str]

    async def connect(self):
        self.rooms = set()
        await self.accept()

    async def disconnect(self, code):
        for room in list(self.rooms):
            await self.leave(room)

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
                    "user": STATE["users"].get(user.pk),
                    "shared": STATE["shared"],
                }
            )
            return
        if kind == "set":
            STATE["users"][user.pk] = content.get("value")
            return
        if kind == "push":
            key = content.get("key")
            if isinstance(key, str) and ROOM.match(key):
                entry = {
                    "from": user.pk,
                    "name": user.username,
                    "value": content.get("value"),
                }
                items = STATE["shared"].get(key, [])
                STATE["shared"][key] = [*items[-(SHARED_LIST_LENGTH - 1) :], entry]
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
