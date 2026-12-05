"""Wiki page tool: list/get/create/update/delete/rename actions."""

from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from pydantic import Field
from redminelib.exceptions import ValidationError

from .._caller import resolve_staged_upload_owner
from .._client import _get_redmine_client
from .._decorators import ActionMode, action_dispatch
from .._errors import _handle_redmine_error
from .._offload import in_thread, offloaded
from .files import _build_upload_descriptors
from .issues import _apply_text_edits, _text_from_staged_upload
from .._serialization import (
    _attachment_to_dict,
    _iter_capped,
    _named_ref,
    _safe_isoformat,
    wrap_insecure_content,
)
from ..server import mcp


def _wiki_page_to_dict(
    wiki_page: Any, include_attachments: bool = True
) -> Dict[str, Any]:
    """Convert a wiki page object to a dictionary.

    Args:
        wiki_page: Redmine wiki page object
        include_attachments: Whether to include attachment metadata

    Returns:
        Dictionary with wiki page data
    """
    result: Dict[str, Any] = {
        "title": wiki_page.title,
        "text": wrap_insecure_content(wiki_page.text),
        "version": wiki_page.version,
    }

    # Add optional timestamp fields
    if hasattr(wiki_page, "created_on"):
        result["created_on"] = (
            str(wiki_page.created_on) if wiki_page.created_on else None
        )
    else:
        result["created_on"] = None

    if hasattr(wiki_page, "updated_on"):
        result["updated_on"] = (
            str(wiki_page.updated_on) if wiki_page.updated_on else None
        )
    else:
        result["updated_on"] = None

    # Add author info
    if hasattr(wiki_page, "author"):
        result["author"] = _named_ref(wiki_page.author)

    # Add the parent page. python-redmine wraps it as a WikiPage
    # resource exposing only `title`: its `id` answers 0 and its `name`
    # answers "", so _named_ref would mint a fabricated
    # {"id": 0, "name": ""} rather than fail. Read the title directly
    # and use the same `parent_title` key the list action returns.
    parent = getattr(wiki_page, "parent", None)
    if parent is not None:
        result["parent_title"] = getattr(parent, "title", None)

    # Add project info. Only Redmine 7.0+ returns this field (Redmine
    # #43569); on older versions the hasattr guard omits the key. It
    # arrives as a plain dict rather than a resource -- see _named_ref.
    if hasattr(wiki_page, "project"):
        result["project"] = _named_ref(wiki_page.project)

    # Process attachments if requested. Routes through the shared
    # _attachment_to_dict helper so wiki and issue attachments produce
    # identical shapes (content_url + author + REDMINE_PUBLIC_URL
    # rewriting are now in the wiki response too -- closes #118).
    if include_attachments and hasattr(wiki_page, "attachments"):
        result["attachments"] = [
            _attachment_to_dict(att) for att in wiki_page.attachments
        ]

    return result


def _blank_validation_parent_hint(
    exc: Exception, parent_title: Optional[str]
) -> Optional[Dict[str, str]]:
    """Explain a reasonless 422 when a parent page was requested.

    Redmine rejects an unknown ``parent_title`` with 422 and an empty
    ``errors`` array (verified on 6.1.1 and 7.0.0), which python-redmine
    raises as ``ValidationError("")``. That reaches the caller as
    "Validation failed: " with nothing after it. Naming the most likely
    cause is a guess, so the message says so rather than asserting it.

    Returns ``None`` when the error does not fit that shape, leaving
    normal error handling in charge.
    """
    if not parent_title:
        return None
    if not isinstance(exc, ValidationError) or str(exc).strip():
        return None
    return {
        "error": (
            "Redmine rejected the wiki page and returned no reason. The "
            f"most likely cause is parent_title '{parent_title}': it must "
            "name a wiki page that already exists in this project. Create "
            "the parent first, or omit parent_title."
        )
    }


def _require_wiki_page_title(action: str, wiki_page_title: Any) -> Optional[str]:
    """Return an error message if wiki_page_title is missing/invalid."""
    if not isinstance(wiki_page_title, str) or not wiki_page_title.strip():
        return (
            f"wiki_page_title is required for action '{action}' "
            "and must be a non-empty string."
        )
    return None


@offloaded
def _list_wiki_pages_action(
    project_id: Optional[Union[str, int]] = None,
    **_: Any,
) -> Union[List[Dict[str, Any]], Dict[str, Any]]:
    try:
        client = _get_redmine_client()
        pages = client.wiki_page.filter(project_id=project_id)
        items: List[Dict[str, Any]] = []
        for page in _iter_capped(pages):
            entry: Dict[str, Any] = {
                "title": getattr(page, "title", None),
                "version": getattr(page, "version", None),
                "created_on": _safe_isoformat(getattr(page, "created_on", None)),
                "updated_on": _safe_isoformat(getattr(page, "updated_on", None)),
            }
            parent = getattr(page, "parent", None)
            if parent is not None:
                entry["parent_title"] = getattr(parent, "title", None)
            items.append(entry)
        return items
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"listing wiki pages in project {project_id}",
            {"resource_type": "wiki pages", "resource_id": project_id},
        )


@offloaded
def _get_wiki_page_action(
    project_id: Optional[Union[str, int]] = None,
    wiki_page_title: Optional[str] = None,
    version: Optional[int] = None,
    include_attachments: bool = True,
    **_: Any,
) -> Dict[str, Any]:
    title_error = _require_wiki_page_title("get", wiki_page_title)
    if title_error is not None:
        return {"error": title_error}
    try:
        if version:
            wiki_page = _get_redmine_client().wiki_page.get(
                wiki_page_title, project_id=project_id, version=version
            )
        else:
            wiki_page = _get_redmine_client().wiki_page.get(
                wiki_page_title, project_id=project_id
            )
        return _wiki_page_to_dict(wiki_page, include_attachments)
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"fetching wiki page '{wiki_page_title}' in project {project_id}",
            {"resource_type": "wiki page", "resource_id": wiki_page_title},
        )


def _text_sources_error(**given: bool) -> Optional[Dict[str, Any]]:
    """Refuse a call that names the page text more than one way (#325)."""
    sources = [name for name, is_given in given.items() if is_given]
    if len(sources) > 1:
        return {
            "error": ("Set the text one way at a time; got " + ", ".join(sources) + ".")
        }
    return None


def _without_text(page: Dict[str, Any], text: str) -> Dict[str, Any]:
    """Report a page written from a file or a patch by length, not in full.

    The caller never wrote that text out, so echoing it back would put the
    whole page in the conversation after all -- the cost these routes exist
    to avoid (#325).
    """
    if "error" in page:
        return page
    page.pop("text", None)
    page["text_length"] = len(text)
    return page


async def _create_wiki_page_action(
    project_id: Optional[Union[str, int]] = None,
    wiki_page_title: Optional[str] = None,
    text: Optional[str] = None,
    comments: Optional[str] = None,
    parent_title: Optional[str] = None,
    uploads: Optional[List[Dict[str, Any]]] = None,
    text_edits: Optional[List[Dict[str, str]]] = None,
    text_upload_id: Optional[str] = None,
    **_: Any,
) -> Dict[str, Any]:
    title_error = _require_wiki_page_title("create", wiki_page_title)
    if title_error is not None:
        return {"error": title_error}
    if text_edits is not None:
        return {
            "error": (
                "text_edits changes a page that exists; on 'create' there is "
                "nothing to patch. Pass text, or text_upload_id for a long page."
            )
        }
    sources_error = _text_sources_error(
        text=text is not None, text_upload_id=bool(text_upload_id)
    )
    if sources_error is not None:
        return sources_error

    from_upload = bool(text_upload_id)
    if from_upload:
        text, staged_error = _text_from_staged_upload(
            text_upload_id, "text", owner=await resolve_staged_upload_owner()
        )
        if staged_error is not None:
            return staged_error
    if text is None:
        return {"error": "text is required for action 'create' (or text_upload_id)"}

    upload_descriptors = None
    if uploads:
        upload_descriptors, upload_error = await _build_upload_descriptors(uploads)
        if upload_error is not None:
            return upload_error

    create_kwargs: Dict[str, Any] = {
        "project_id": project_id,
        "title": wiki_page_title,
        "text": text,
        "comments": comments if comments else None,
    }
    # Only send parent_title when the caller named one. Omitting the key
    # leaves an existing parent untouched; "" moves the page to the wiki
    # root. Both verified against Redmine 6.1 and 7.0.
    if parent_title is not None:
        create_kwargs["parent_title"] = parent_title
    if upload_descriptors:
        create_kwargs["uploads"] = upload_descriptors

    def _run():
        try:
            wiki_page = _get_redmine_client().wiki_page.create(**create_kwargs)
            page = _wiki_page_to_dict(wiki_page)
            return _without_text(page, text) if from_upload else page
        except Exception as e:
            hint = _blank_validation_parent_hint(e, parent_title)
            if hint is not None:
                return hint
            return _handle_redmine_error(
                e,
                f"creating wiki page '{wiki_page_title}' in project {project_id}",
                {"resource_type": "wiki page", "resource_id": wiki_page_title},
            )

    return await in_thread(_run)


async def _update_wiki_page_action(
    project_id: Optional[Union[str, int]] = None,
    wiki_page_title: Optional[str] = None,
    text: Optional[str] = None,
    comments: Optional[str] = None,
    parent_title: Optional[str] = None,
    uploads: Optional[List[Dict[str, Any]]] = None,
    expected_version: Optional[int] = None,
    text_edits: Optional[List[Dict[str, str]]] = None,
    text_upload_id: Optional[str] = None,
    **_: Any,
) -> Dict[str, Any]:
    title_error = _require_wiki_page_title("update", wiki_page_title)
    if title_error is not None:
        return {"error": title_error}
    sources_error = _text_sources_error(
        text=text is not None,
        text_edits=text_edits is not None,
        text_upload_id=bool(text_upload_id),
    )
    if sources_error is not None:
        return sources_error
    from_edits = text_edits is not None
    from_upload = bool(text_upload_id)
    if text is None and not from_edits and not from_upload and not uploads:
        return {
            "error": (
                "text is required for action 'update' (or text_edits, or "
                "text_upload_id) unless uploads is provided."
            )
        }

    if from_upload:
        text, staged_error = _text_from_staged_upload(
            text_upload_id, "text", owner=await resolve_staged_upload_owner()
        )
        if staged_error is not None:
            return staged_error

    existing_text = None
    existing_version = None
    if text is None:
        # Redmine rejects a wiki PUT with a blank body (422 "Text field
        # cannot be blank"), so an attachment-only update re-reads the page
        # and echoes its text back. This read-back MUST happen before
        # _build_upload_descriptors() below: that call already POSTs each
        # file to /uploads.json, so if it ran first and the title/project
        # turned out to be wrong, the read-back's 404 would strand those
        # already-uploaded blobs on the server with nothing left to attach
        # them to. Doing the cheap, most-likely-to-fail GET first avoids
        # that. Do not reorder this back for "tidiness".
        def _read_back():
            existing = _get_redmine_client().wiki_page.get(
                wiki_page_title, project_id=project_id
            )
            # Read both attributes in the worker too: a missing included
            # field makes python-redmine re-fetch on attribute access.
            return existing.text, existing.version

        try:
            existing_text, existing_version = await in_thread(_read_back)
        except Exception as e:
            return _handle_redmine_error(
                e,
                f"updating wiki page '{wiki_page_title}' in project {project_id}",
                {"resource_type": "wiki page", "resource_id": wiki_page_title},
            )

    if from_edits:
        # The page as read above is what gets patched, and its version goes
        # out with the write below, so an edit landing in between is a 409.
        # When the caller says which version its edits were written against,
        # a page that has moved on is refused here, before anything is sent.
        if expected_version is not None and expected_version != existing_version:
            return {
                "error": (
                    "Edit conflict: this wiki page is at version "
                    f"{existing_version}, not the {expected_version} it was "
                    "read at. Re-read it and rebase the edits. Nothing was "
                    "changed."
                )
            }
        text, patch_error = _apply_text_edits(
            existing_text or "", text_edits, None, "text"
        )
        if patch_error is not None:
            return patch_error
        expected_version = existing_version

    upload_descriptors = None
    if uploads:
        upload_descriptors, upload_error = await _build_upload_descriptors(uploads)
        if upload_error is not None:
            return upload_error

    update_kwargs: Dict[str, Any] = {
        "project_id": project_id,
        "comments": comments if comments else None,
    }
    # Absent means "leave the hierarchy alone": Redmine keeps the current
    # parent when the key is not sent, so a text-only or attachment-only
    # update can never orphan a child page. "" moves it to the root.
    if parent_title is not None:
        update_kwargs["parent_title"] = parent_title
    if upload_descriptors:
        update_kwargs["uploads"] = upload_descriptors

    def _run():
        try:
            client = _get_redmine_client()
            if text is None:
                # Sending the version read above turns a concurrent edit into a
                # 409 instead of a silent revert. Unchanged text does not create
                # a new revision.
                update_kwargs["text"] = existing_text
                update_kwargs["version"] = existing_version
            else:
                update_kwargs["text"] = text
                if expected_version is not None:
                    # New text was derived from a copy the caller read some
                    # time ago; its version lets Redmine answer 409 when the
                    # page has moved on, where it would otherwise overwrite
                    # the other edit silently (#324). Only this branch needs
                    # it: Redmine checks the version only when the text
                    # changes, and the branch above echoes text it just read.
                    update_kwargs["version"] = expected_version
            client.wiki_page.update(wiki_page_title, **update_kwargs)
            wiki_page = client.wiki_page.get(wiki_page_title, project_id=project_id)
            page = _wiki_page_to_dict(wiki_page)
            if from_edits or from_upload:
                return _without_text(page, text)
            return page
        except Exception as e:
            hint = _blank_validation_parent_hint(e, parent_title)
            if hint is not None:
                return hint
            return _handle_redmine_error(
                e,
                f"updating wiki page '{wiki_page_title}' in project {project_id}",
                {"resource_type": "wiki page", "resource_id": wiki_page_title},
            )

    return await in_thread(_run)


@offloaded
def _delete_wiki_page_action(
    project_id: Optional[Union[str, int]] = None,
    wiki_page_title: Optional[str] = None,
    **_: Any,
) -> Dict[str, Any]:
    title_error = _require_wiki_page_title("delete", wiki_page_title)
    if title_error is not None:
        return {"error": title_error}

    try:
        _get_redmine_client().wiki_page.delete(wiki_page_title, project_id=project_id)
        return {
            "success": True,
            "title": wiki_page_title,
            "message": f"Wiki page '{wiki_page_title}' deleted successfully.",
        }
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"deleting wiki page '{wiki_page_title}' in project {project_id}",
            {"resource_type": "wiki page", "resource_id": wiki_page_title},
        )


@offloaded
def _rename_wiki_page_action(
    project_id: Optional[Union[str, int]] = None,
    wiki_page_title: Optional[str] = None,
    new_title: Optional[str] = None,
    redirect_existing_links: bool = True,
    **_: Any,
) -> Dict[str, Any]:
    title_error = _require_wiki_page_title("rename", wiki_page_title)
    if title_error is not None:
        return {"error": title_error}
    if not isinstance(new_title, str) or not new_title.strip():
        return {"error": "new_title must be a non-empty string."}
    if new_title == wiki_page_title:
        return {"error": "new_title must differ from wiki_page_title."}

    try:
        client = _get_redmine_client()

        # Redmine requires `text` on every wiki update; preserve the
        # existing body so the rename is a pure title change.
        existing = client.wiki_page.get(wiki_page_title, project_id=project_id)
        existing_text = getattr(existing, "text", "") or ""

        update_kwargs: Dict[str, Any] = {
            "project_id": project_id,
            "title": new_title,
            "text": existing_text,
            # Echoing the body back would revert an edit that landed after
            # the read above. With the version on the request Redmine
            # answers 409 instead (#324). The caller's `expected_version` is
            # no use here: Redmine checks the version only when the text
            # changes, and this text is never the caller's.
            "version": getattr(existing, "version", None),
        }
        if redirect_existing_links:
            update_kwargs["redirect_existing_links"] = "1"

        client.wiki_page.update(wiki_page_title, **update_kwargs)

        # If the API user lacks `rename_wiki_pages`, Redmine silently
        # drops the title change. Re-fetch at the new title to confirm.
        try:
            renamed = client.wiki_page.get(new_title, project_id=project_id)
        except Exception:
            return {
                "error": (
                    "Rename appeared to succeed but the page is not "
                    f"reachable at '{new_title}'. The API user may lack "
                    "the 'rename_wiki_pages' permission (Redmine "
                    "silently drops the title change in that case)."
                )
            }

        renamed_dict = _wiki_page_to_dict(renamed, include_attachments=False)
        return {"success": True, **renamed_dict}
    except Exception as e:
        return _handle_redmine_error(
            e,
            (
                f"renaming wiki page '{wiki_page_title}' to "
                f"'{new_title}' in project {project_id}"
            ),
            {"resource_type": "wiki page", "resource_id": wiki_page_title},
        )


@mcp.tool()
@action_dispatch(
    {
        "list": ActionMode.READ,
        "get": ActionMode.READ,
        "create": ActionMode.WRITE,
        "update": ActionMode.WRITE,
        "delete": ActionMode.DELETE,
        "rename": ActionMode.WRITE,
    }
)
async def manage_redmine_wiki_page(
    action: Literal["list", "get", "create", "update", "delete", "rename"],
    project_id: Union[str, int],
    wiki_page_title: Optional[str] = None,
    version: Optional[int] = None,
    include_attachments: bool = True,
    text: Optional[str] = None,
    comments: Optional[str] = None,
    parent_title: Optional[str] = None,
    new_title: Optional[str] = None,
    redirect_existing_links: bool = True,
    uploads: Optional[List[Dict[str, Any]]] = None,
    expected_version: Annotated[Optional[int], Field(ge=1)] = None,
    text_edits: Optional[List[Dict[str, str]]] = None,
    text_upload_id: Optional[str] = None,
) -> Union[List[Dict[str, Any]], Dict[str, Any]]:
    """List, get, create, update, delete, or rename a Redmine wiki page.

    Args:
        action: One of: ``list``, ``get``, ``create``, ``update``,
            ``delete``, ``rename``.
        project_id: Project identifier (required for all actions).
        wiki_page_title: Wiki page title. Required for all actions
            except ``list``.
        version: Specific version to retrieve (``get`` only, optional).
        include_attachments: Include attachment metadata in ``get``
            response. Default ``True``.
        text: Page content. Required for ``create``. Required for
            ``update`` unless ``uploads`` is given, in which case the
            server reuses the page's current text so an attachment-only
            update does not have to resend the body.
        comments: Change log comment. Optional for ``create`` and
            ``update``.
        parent_title: Title of the page this page sits under, for
            ``create`` and ``update``. Omit it to leave an existing
            parent untouched; pass a title to file the page under it;
            pass ``""`` to move the page back to the wiki root. Must
            name a page that already exists in the same project. A
            ``rename`` keeps the current parent on its own, so reparent
            with ``update`` instead.
        new_title: New title for the page (required for ``rename``).
        redirect_existing_links: When ``True`` (default), the rename
            creates a redirect from ``wiki_page_title`` to ``new_title``.
            Passed to the API as ``"1"`` / ``"0"``.
        uploads: Files to attach, for ``create`` and ``update`` only.
            Requires the ``edit_wiki_pages`` permission on the project.
            Maximum 10 items, 50 MiB each. Each item needs exactly ONE
            source key: ``upload_id`` (a file staged with
            ``create_upload_ticket``, when ``create_upload_ticket`` is
            listed), ``source_url`` (an HTTP(S) URL the server fetches),
            ``content_base64``, or ``file_path`` (a path read on **this
            server's own** filesystem, inside ``ATTACHMENTS_DIR`` or a
            directory listed in ``REDMINE_MCP_UPLOAD_FILE_ROOTS``). A file on
            the caller's own machine goes through ``upload_id`` when
            ``create_upload_ticket`` is listed: the caller POSTs it to the
            ticket's ``upload_url``, so the bytes never pass through the
            model; otherwise, with the server on the caller's machine, through
            ``file_path``. ``source_url`` is preferable where the file is
            already at a URL. ``content_base64`` is for small content the
            caller generated, and should carry ``sha256``, since a payload of
            any length is written out by the model itself. Optional per item:
            ``filename`` (required with ``content_base64``), ``sha256``,
            ``size_bytes``, ``content_type``, ``description``. Ignored by the
            other actions.
        expected_version: The ``version`` the page had when the caller read
            it, for ``update``. Redmine refuses the write with an edit
            conflict when the page has moved on since, where it would
            otherwise overwrite the other edit silently. Optional; pass it
            whenever the new text was derived from a page read earlier.
            With ``text_edits`` a page that has moved on is refused before
            anything is sent. Ignored on an attachment-only ``update`` and
            by the other actions.
        text_edits: Change part of a long page in place, for ``update``: a
            list of ``{"find": ..., "replace": ...}`` applied in order on
            this server. **Prefer this to ``text`` for a long page**, which
            would otherwise have to be written out in full into the
            argument. Each ``find`` must occur exactly once in the page as
            it stands after the preceding edits; zero matches or several
            refuse the whole call and change nothing. The write carries the
            version that was patched, so an edit landing in between is an
            edit conflict. Mutually exclusive with ``text`` and
            ``text_upload_id``.
        text_upload_id: Take the whole page from a file staged with
            ``create_upload_ticket``, decoded as UTF-8, for ``create`` and
            ``update``. For a long page that really is all new. Available
            when ``create_upload_ticket`` is listed. Mutually exclusive with
            ``text`` and ``text_edits``.

    Returns:
        ``list``: list of page metadata dicts (no body text).
        ``get`` / ``create`` / ``update``: wiki page dict, carrying
        ``parent_title`` when the page has a parent and omitting the
        key when it sits at the wiki root. A write made with
        ``text_edits`` or ``text_upload_id`` reports ``text_length`` in
        place of ``text``, since echoing the page would put it in the
        conversation after all.
        ``delete``: ``{"success": True, "title": ..., "message": ...}``.
        ``rename``: ``{"success": True, ...}`` with the renamed page's
        metadata to confirm the title change actually applied.
        On error: ``{"error": "..."}``.
    """
    return {
        "list": _list_wiki_pages_action,
        "get": _get_wiki_page_action,
        "create": _create_wiki_page_action,
        "update": _update_wiki_page_action,
        "delete": _delete_wiki_page_action,
        "rename": _rename_wiki_page_action,
    }
