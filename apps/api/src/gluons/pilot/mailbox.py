"""TEST DOUBLE for the Gmail read API, holding the invented mail.

It answers the six read calls Gluons makes and nothing else. No Google account, consent or
network is involved, so it proves how Gluons behaves and nothing about Gmail.
"""
from __future__ import annotations

import base64
import random
from datetime import datetime
from email.utils import format_datetime
from typing import Any

import httpx

from gluons.pilot.scenario import Message

ACCESS_TOKEN = "simulated-mailbox-token"  # noqa: S105 - accepted by this double only


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def pdf(lines: list[str]) -> bytes:
    """A small valid PDF with one line of text per input line."""
    safe = [line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)") for line in lines]
    content = ("BT /F1 12 Tf 14 TL 72 720 Td " + " ".join(f"({line}) Tj T*" for line in safe) + " ET").encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start)
    return bytes(out)


def attachment_bytes(spec: dict[str, Any]) -> bytes:
    kind = spec["kind"]
    if kind == "text":
        return spec["text"].encode()
    if kind == "pdf":
        return pdf(spec["text"].splitlines())
    if kind == "broken_pdf":
        return pdf(["6 cases cod"])[:180]
    return random.Random(spec["name"]).randbytes(spec["size"])


class Mailbox:
    """History ids grow with every delivery, as Gmail's do. Handlers get this as an httpx transport."""

    def __init__(self, address: str, order_label: str = "Label_orders") -> None:
        self.address, self.order_label = address, order_label
        self.available = True
        self.messages: dict[str, dict[str, Any]] = {}
        self.files: dict[tuple[str, str], bytes] = {}
        self.history: list[tuple[int, str]] = []
        self.floor = 1000
        self.current = 1000
        self.requests: list[tuple[str, str, int]] = []
        self.downloaded: list[str] = []

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._answer)

    def provider_id(self, message: Message) -> str:
        return f"sim-{message.redelivery_of or message.id}"

    def deliver(self, message: Message, arrived: datetime) -> None:
        self.current += 7
        provider_id = self.provider_id(message)
        self.history.append((self.current, provider_id))
        if message.redelivery_of:
            return
        parts: list[dict[str, Any]] = [
            {"mimeType": "text/plain", "body": {"data": _encode(message.body.encode()), "size": len(message.body)}}]
        if message.attachment:
            data = attachment_bytes(message.attachment)
            self.files[provider_id, "file-1"] = data
            parts.append({"filename": message.attachment["name"], "mimeType": "application/octet-stream",
                          "body": {"attachmentId": "file-1", "size": len(data)}})
        self.messages[provider_id] = {
            "id": provider_id, "threadId": f"thread-{message.id}", "labelIds": sorted({"INBOX", *message.labels}),
            "historyId": str(self.current), "internalDate": str(int(arrived.timestamp() * 1000)),
            "payload": {"mimeType": "multipart/mixed", "parts": parts, "headers": [
                {"name": "From", "value": f"Simulated sender <{message.sender}>"}, {"name": "To", "value": self.address},
                {"name": "Subject", "value": message.subject}, {"name": "Date", "value": format_datetime(message.sent)}]},
        }

    def expire_history(self) -> None:
        self.current += 7
        self.floor = self.current

    def _answer(self, request: httpx.Request) -> httpx.Response:
        response = self._route(request)
        self.requests.append((request.method, request.url.path, response.status_code))
        return response

    def _route(self, request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            return httpx.Response(405, json={"error": "this mailbox double is read only"})
        if not self.available:
            return httpx.Response(503, json={"error": "simulated outage"})
        if request.headers.get("Authorization") != f"Bearer {ACCESS_TOKEN}":
            return httpx.Response(401, json={"error": "simulated refusal"})
        path = request.url.path.removeprefix("/gmail/v1/users/me")
        params = request.url.params
        if path == "/profile":
            return httpx.Response(200, json={"emailAddress": self.address, "historyId": str(self.current)})
        if path == "/labels":
            return httpx.Response(200, json={"labels": [{"id": name} for name in ("INBOX", "SPAM", self.order_label)]})
        if path == "/history":
            since = int(params["startHistoryId"])
            if since < self.floor:
                return httpx.Response(404, json={"error": "history expired"})
            rows = [{"id": str(number), "messagesAdded": [{"message": {"id": message}}]} for number, message in self.history if number > since]
            return self._page(params, rows, "history", {"historyId": str(self.current)})
        if path == "/messages":
            wanted = set(params.get_list("labelIds"))
            rows = [{"id": key} for key, document in reversed(self.messages.items()) if wanted <= set(document["labelIds"])]
            return self._page(params, rows, "messages", {})
        pieces = path.strip("/").split("/")
        if len(pieces) == 4 and pieces[2] == "attachments" and (pieces[1], pieces[3]) in self.files:
            data = self.files[pieces[1], pieces[3]]
            return httpx.Response(200, json={"data": _encode(data), "size": len(data)})
        if len(pieces) == 2 and pieces[1] in self.messages:
            document = self.messages[pieces[1]]
            if params.get("format") == "minimal":
                return httpx.Response(200, json={"id": document["id"], "labelIds": document["labelIds"]})
            self.downloaded.append(pieces[1])
            return httpx.Response(200, json=document)
        return httpx.Response(404, json={"error": "not found"})

    @staticmethod
    def _page(params: httpx.QueryParams, rows: list[dict], key: str, extra: dict) -> httpx.Response:
        start, size = int(params.get("pageToken", 0)), int(params.get("maxResults", 50))
        more = {"nextPageToken": str(start + size)} if len(rows) > start + size else {}
        return httpx.Response(200, json={key: rows[start:start + size], **extra, **more})
