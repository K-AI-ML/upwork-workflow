# upwork/messages.py
"""
Message Polling – Architecture Document Section 3.3.

Fetches Upwork message room list and individual stories.
"""

from __future__ import annotations

from typing import Any

from log import get_logger
from upwork.client import UpworkClient
from upwork.queries import CREATE_ROOM_STORY, ROOM_LIST, ROOM_STORY

log = get_logger(__name__)


async def fetch_room_list(client: UpworkClient) -> list[dict[str, Any]]:
    """Fetch the list of message rooms."""
    data = await client.execute(ROOM_LIST)
    edges = data.get("roomList", {}).get("edges", [])

    rooms = []
    for edge in edges:
        node = edge.get("node", {})
        last_story = node.get("lastStory") or {}
        topic = node.get("topic") or ""
        room_name = node.get("roomName") or ""
        rooms.append({
            "room_id": node.get("id"),
            "topic": topic,
            "room_name": room_name,
            "room_type": node.get("roomType"),
            "contract_id": node.get("contractId"),
            "offer_ids": node.get("offerIds"),
            "last_message": last_story.get("message"),
            "last_message_time": last_story.get("createdDateTime"),
            "last_message_sender": (last_story.get("user") or {}).get("name"),
        })

    log.info("upwork_rooms_fetched", count=len(rooms))
    return rooms


async def fetch_room_story(
    client: UpworkClient,
    room_id: str,
    story_id: str,
) -> dict[str, Any]:
    """Fetch a specific story/message from a room."""
    data = await client.execute(
        ROOM_STORY,
        {"roomId": room_id, "storyId": story_id},
    )
    story = data.get("roomStory", {})
    return {
        "story_id": story.get("id"),
        "message": story.get("message"),
        "created_at": story.get("createdDateTime"),
        "sender": (story.get("user") or {}).get("name"),
    }


async def send_message(
    client: UpworkClient,
    room_id: str,
    message: str,
) -> dict[str, Any]:
    """Send a message to an Upwork room."""
    log.info("upwork_send_message", room_id=room_id)
    data = await client.execute(
        CREATE_ROOM_STORY,
        {"input": {"roomId": room_id, "message": message}},
    )
    result = data.get("createRoomStoryV2", {})
    log.info("upwork_message_sent", room_id=room_id, story_id=result.get("id"))
    return result
