"""Staging area for files a caller uploads over HTTP, before they reach Redmine.

The point of this module is what it keeps *out* of the conversation. An MCP
client cannot pipe a file into a tool argument: whatever ends up in
``content_base64`` is written by the model, character by character, and a
payload of a few thousand characters does not reliably survive that (#305).

So the bytes take the side channel this server already uses in the other
direction. ``/files/{file_id}`` hands out a downloaded attachment against an
unguessable id; ``POST /uploads/{upload_id}`` accepts one against a
single-use ticket. The model sees a path in a shell command and a UUID coming
back, and nothing long passes through it.

Staged files live under ``ATTACHMENTS_DIR`` in the same UUID directories with
the same ``metadata.json`` shape the download path writes, so
``AttachmentFileManager`` expires and sweeps them without knowing they exist.

The bytes are stored as ``upload_<upload_id>``, a name the server picks, and
never under the caller's filename. They share a directory with the slot's own
record, so a caller-chosen name could address that record: an upload called
``metadata.json`` would land on it, and for the moment between the bytes
arriving and ``mark_ready`` rewriting it, the caller's body would be the
record -- ``file_path`` included. The caller's name is kept only as the name
the attachment gets in Redmine.

A slot also records who reserved it, and only that caller can read it back.
The ``upload_id`` is the path of the ``upload_url``, so it ends up in proxy
access logs and shell history, and without the binding anyone signed in to
this server who saw one could attach that file under their own name. The
POST stays ticket-only on purpose: the bytes are often sent by a different
process than the one that asked for the ticket, and the ticket already
limits that request to one upload of a bounded size. The owner is a string
the caller works out (see ``_caller``) and passes in; this module imports
nothing from the rest of the package and compares what it is given. Deciding
when a missing owner is acceptable is the caller's job too:
``create_upload_ticket`` refuses a ticket it cannot bind in any mode that
tells callers apart, so an unbound slot comes only from ``legacy`` mode or
from before slots were bound.
"""

import hashlib
import hmac
import json
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from ._public_url import _public_base_url

# A ticket is worth a single upload of a bounded size, and only for a few
# minutes. It is not a credential for anything else, which is why it can be
# handed to the model at all.
_TICKET_BYTES = 32
_DEFAULT_TICKET_MINUTES = 15.0

# Cap a staged upload at the same ~50 MiB a direct upload gets.
_DEFAULT_MAX_UPLOAD_BYTES = 50 * 1024 * 1024

_STATE_PENDING = "pending"
_STATE_READY = "ready"


def _attachments_dir() -> Path:
    """Where staged uploads live. Resolved per call so a late env var counts."""
    return Path(os.getenv("ATTACHMENTS_DIR", "./attachments"))


def get_ticket_minutes() -> float:
    """Minutes a ticket and its staged file stay valid."""
    try:
        value = float(os.getenv("REDMINE_MCP_UPLOAD_TICKET_MINUTES", ""))
    except ValueError:
        return _DEFAULT_TICKET_MINUTES
    return value if value > 0 else _DEFAULT_TICKET_MINUTES


def get_max_upload_bytes() -> int:
    """Byte cap for a single staged upload."""
    try:
        value = int(os.getenv("REDMINE_MCP_UPLOAD_MAX_BYTES", ""))
    except ValueError:
        return _DEFAULT_MAX_UPLOAD_BYTES
    return value if value > 0 else _DEFAULT_MAX_UPLOAD_BYTES


def _hash_ticket(ticket: str) -> str:
    """Hash a ticket for storage, so the record never holds the live secret."""
    return hashlib.sha256(ticket.encode("utf-8")).hexdigest()


def _record_path(upload_id: str) -> Path:
    return _attachments_dir() / upload_id / "metadata.json"


def _write_record(upload_id: str, record: Dict[str, Any]) -> None:
    """Write a record atomically, the way the download path does."""
    uuid_dir = _attachments_dir() / upload_id
    uuid_dir.mkdir(parents=True, exist_ok=True)
    final = uuid_dir / "metadata.json"
    temp = uuid_dir / "metadata.json.tmp"
    with open(temp, "w", encoding="utf-8") as fh:
        json.dump(record, fh, indent=2)
    # replace, not rename: marking a slot ready rewrites a record that is
    # already there, and os.rename refuses an existing target on Windows.
    os.replace(str(temp), str(final))


def _read_record(upload_id: str) -> Optional[Dict[str, Any]]:
    path = _record_path(upload_id)
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            record = json.load(fh)
    except (json.JSONDecodeError, OSError):
        return None
    return record if isinstance(record, dict) else None


def _is_expired(record: Dict[str, Any]) -> bool:
    raw = record.get("expires_at") or ""
    if not raw:
        return False
    try:
        expires_at = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return True
    return datetime.now(timezone.utc) > expires_at


def _safe_filename(filename: Optional[str], upload_id: str) -> str:
    """Reduce a caller's filename to the name the attachment gets in Redmine.

    This is a display name only; it never becomes a path on this server (see
    ``_staged_target``). It is still cut down to a basename, so a caller that
    sends ``../../etc/passwd`` hears back the ``passwd`` that Redmine will
    show. ``""``, ``"."`` and ``".."`` leave no usable name -- the last two
    survive ``os.path.basename`` unchanged -- and fall back to the generated
    one.
    """
    candidate = os.path.basename((filename or "").strip())
    if candidate in ("", ".", ".."):
        return f"upload_{upload_id}"
    return candidate


def _staged_target(upload_id: str) -> Path:
    """Where the staged bytes go: a name the server picks, never the caller's.

    The bytes share the upload's directory with ``metadata.json``, and
    ``_write_record`` and ``receive_upload`` each write a ``.tmp`` sibling
    first. ``upload_<uuid>`` has no dot in it, so neither it nor its
    ``upload_<uuid>.tmp`` can be the record or the record's temp file,
    whatever the caller called its file.

    There is no containment check because there is nothing to contain:
    nothing of the caller's is in this path, and its only variable segment
    is the uuid4 ``create_ticket`` has just minted.
    """
    return (_attachments_dir() / upload_id).resolve() / f"upload_{upload_id}"


def create_ticket(
    filename: Optional[str] = None,
    content_type: Optional[str] = None,
    owner: Optional[str] = None,
) -> Dict[str, Any]:
    """Reserve an upload slot and return the ticket that redeems it.

    The ticket is returned once and never stored in the clear. ``owner`` is
    the identity of the caller reserving the slot, recorded so that
    ``read_staged`` hands the file back to that caller alone. ``None`` leaves
    the slot unbound, which is right only where every caller shares one
    identity anyway; ``create_upload_ticket`` does not pass it anywhere
    else. The owner stays in the record and is not part of the answer.
    """
    upload_id = str(uuid.uuid4())
    ticket = secrets.token_urlsafe(_TICKET_BYTES)
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=get_ticket_minutes())
    name = _safe_filename(filename, upload_id)

    _write_record(
        upload_id,
        {
            "file_id": upload_id,
            "kind": "upload",
            "state": _STATE_PENDING,
            "ticket_sha256": _hash_ticket(ticket),
            "original_filename": name,
            # AttachmentFileManager expects this key; the file is not there
            # yet, and its cleanup guards on existence.
            "file_path": str(_staged_target(upload_id)),
            "content_type": content_type or "application/octet-stream",
            "size": 0,
            "created_at": now.isoformat(),
            "expires_at": expires_at.isoformat(),
            "owner": owner,
        },
    )

    return {
        "upload_id": upload_id,
        "ticket": ticket,
        "filename": name,
        "expires_at": expires_at.isoformat(),
        "max_bytes": get_max_upload_bytes(),
    }


def redeem_ticket(
    upload_id: str, ticket: str
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Check a ticket against a pending slot.

    Returns ``(record, None)`` when the slot may be written, or
    ``(None, reason)``. The reason is deliberately the same string for a
    wrong ticket and an unknown id, so the endpoint cannot be used to probe
    which upload ids exist.
    """
    try:
        uuid.UUID(upload_id)
    except ValueError:
        return None, "Unknown upload_id or invalid ticket."

    record = _read_record(upload_id)
    if record is None or record.get("kind") != "upload":
        return None, "Unknown upload_id or invalid ticket."

    expected = record.get("ticket_sha256") or ""
    if not expected or not hmac.compare_digest(expected, _hash_ticket(ticket or "")):
        return None, "Unknown upload_id or invalid ticket."

    if _is_expired(record):
        return None, "This upload ticket has expired."

    if record.get("state") != _STATE_PENDING:
        return None, "This upload ticket has already been used."

    return record, None


def staged_path(record: Dict[str, Any]) -> Path:
    """Where a slot's bytes are, computed from its id rather than read back.

    The record's ``file_path`` is only there for ``AttachmentFileManager``.
    Records are written by this server alone now, but a slot reserved before
    the staged name stopped being the caller's can still be pending, for one
    ticket lifetime, with a caller-named ``file_path`` -- ``metadata.json``
    among them. A path that is computed cannot be forged; one that is read
    back is only as good as the file it was read from. The id is parsed as a
    UUID first, so it cannot carry a separator into the path either.
    """
    return _staged_target(str(uuid.UUID(record["file_id"])))


def mark_ready(upload_id: str, record: Dict[str, Any], size: int, sha256: str) -> None:
    """Close the slot: the ticket stops working, the bytes stay until the TTL.

    The ticket hash is kept rather than dropped. It is the hash of a token
    that can no longer be redeemed -- the state check refuses it -- and
    keeping it is what lets a caller that retries hear "already used" instead
    of the blanket "unknown", which would send it hunting for the wrong bug.
    """
    record = dict(record)
    record["state"] = _STATE_READY
    record["size"] = size
    record["sha256"] = sha256
    # Point the cleanup manager at where the bytes really are, for a slot
    # reserved while the record still carried the caller's name.
    record["file_path"] = str(staged_path(record))
    _write_record(upload_id, record)


def discard(upload_id: str) -> None:
    """Drop a slot and whatever landed in it, best effort."""
    uuid_dir = _attachments_dir() / upload_id
    try:
        for path in uuid_dir.iterdir():
            if path.is_file():
                path.unlink()
        uuid_dir.rmdir()
    except OSError:
        pass


def _owned_by(record: Dict[str, Any], owner: Optional[str]) -> bool:
    """Whether ``owner`` may read a slot.

    A slot with no owner is open to whoever names it: it was reserved where
    there is only one identity, or before slots were bound at all. A bound
    slot needs the same owner back, and an unidentified caller (``None``) is
    not the same as anyone. Compared as bytes, because ``compare_digest``
    refuses a ``str`` with anything outside ASCII in it, and an OAuth
    ``sub`` is whatever the authorization server chose to emit.
    """
    expected = record.get("owner")
    if not expected:
        return True
    if not owner:
        return False
    return hmac.compare_digest(
        str(expected).encode("utf-8"), str(owner).encode("utf-8")
    )


def _unknown_upload_message(upload_id: str) -> str:
    """The error for an id with no slot behind it, per deployment (#480).

    Shared by attachment and text parameters, so the no-address wording
    names both alternatives rather than ``file_path`` alone.
    """
    if _public_base_url() is not None:
        return (
            f"No staged upload {upload_id}. Create one with "
            "create_upload_ticket and POST the file to the returned "
            "upload_url before attaching it."
        )
    return (
        f"No staged upload {upload_id}. This server has no public HTTP "
        "address, so nothing can be staged on it: pass the content inline, "
        "or file_path for an attachment the server can read."
    )


def read_staged(
    upload_id: str,
    owner: Optional[str] = None,
) -> Tuple[bytes, Optional[str], Optional[Dict[str, str]]]:
    """Read a staged upload for attaching.

    Returns ``(content_bytes, filename, None)`` or ``(b"", None, {"error": ...})``.
    The file is left in place; the cleanup manager expires it on the TTL, so a
    retry after a failed Redmine call does not need a fresh upload.

    ``owner`` is the identity of the caller asking, worked out the same way
    it was when the ticket was created. A slot bound to someone else answers
    exactly as an unknown id does, and it does so before the state and expiry
    checks, whose messages would otherwise tell a stranger that the id is
    real. The default of ``None`` fails closed: a caller that forgets to pass
    its identity can still read an unbound slot, but never a bound one.
    """
    try:
        uuid.UUID(upload_id)
    except ValueError:
        return b"", None, {"error": f"upload_id is not a valid id: {upload_id}"}

    record = _read_record(upload_id)
    if record is None or record.get("kind") != "upload" or not _owned_by(record, owner):
        return (
            b"",
            None,
            {"error": _unknown_upload_message(upload_id)},
        )

    if record.get("state") != _STATE_READY:
        return (
            b"",
            None,
            {
                "error": (
                    f"Upload {upload_id} was reserved but never received a "
                    "file. POST the bytes to the upload_url first."
                )
            },
        )

    if _is_expired(record):
        return (
            b"",
            None,
            {
                "error": (
                    f"Staged upload {upload_id} has expired. Create a new "
                    "ticket and send the file again."
                )
            },
        )

    path = staged_path(record)
    try:
        content_bytes = path.read_bytes()
    except OSError as exc:
        return b"", None, {"error": f"Could not read staged upload: {exc}"}

    return content_bytes, record.get("original_filename"), None
