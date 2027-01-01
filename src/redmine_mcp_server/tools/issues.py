"""Issue tools: get/list/search/create/update/copy issues, plus subtasks,
relations, watchers, notes, and categories.
"""

import hashlib
import json
import logging
import math
import os
import re
from datetime import date
from typing import Annotated, Any, Dict, List, Literal, Optional, Set, Tuple, Union

from pydantic import Field
from redminelib.exceptions import (
    AuthError,
    ForbiddenError,
    ResourceNotFoundError,
    ValidationError,
)
from redminelib.resources import Issue

from .._cleanup import _ensure_cleanup_started
from .._caller import (
    resolve_staged_upload_owner,
    resolve_staged_upload_owner_blocking,
    staged_upload_owner,
)
from .._client import _get_redmine_client, logger
from .._custom_fields import (
    _augment_fields_with_required_custom_fields,
    _augment_validation_error_with_field_hint,
    _extract_missing_required_field_names,
    _is_required_custom_field_autofill_enabled,
    _map_named_custom_fields_for_create,
    _map_named_custom_fields_for_update,
    _parse_create_issue_fields,
    _parse_optional_object_payload,
    _unverified_issue_fields,
)
from .._decorators import ActionMode, action_dispatch
from .._env import (
    _is_agile_enabled,
    _is_delete_disabled,
    _is_helpdesk_tickets_enabled,
    _is_last_seen_journal_id_required,
    _is_read_only_mode,
    _is_tags_enabled,
)
from .._errors import _DELETE_DISABLED_ERROR, _READ_ONLY_ERROR, _handle_redmine_error
from .._extension_registry import (
    extension_issue_payload_skip_keys,
    extension_issue_query_filters,
)
from .._helpdesk_filters import (
    HELPDESK_FILTER_OTHER_NAME,
    HELPDESK_ISSUE_QUERY_FILTER_NAMES,
    HELPDESK_MAIN_PROJECT_ONLY,
    HELPDESK_NO_MATCH_VALUES,
    helpdesk_filters_in,
    reject_helpdesk_filter_values,
    wants_helpdesk_ticket,
)
from .._offload import in_thread, offloaded
from .._public_url import _public_base_url
from .. import _upload_store
from .._serialization import (
    _attachment_to_dict,
    _custom_fields_to_list,
    _included_list,
    _included_resources,
    _issue_relation_to_dict,
    _issue_relations_to_list,
    _iter_capped,
    _normalize_tag_list,
    _named_ref,
    _normalize_csv_list,
    _pagination_info,
    _payload_int,
    _safe_isoformat,
    wrap_insecure_content,
)
from .._validation import (
    _is_positive_int,
    _reject_non_scalar_filter_values,
    _reject_reserved_query_keys,
    _reject_unregistered_filter_keys,
    _validate_hours,
)
from ..server import mcp
from .files import _build_upload_descriptors
from .helpdesk import _HELPDESK_TICKETS_DISABLED_ERROR, add_helpdesk_tickets

_VALID_ISSUE_RELATION_TYPES: Set[str] = {
    "relates",
    "duplicates",
    "duplicated",
    "blocks",
    "blocked",
    "precedes",
    "follows",
    "copied_to",
    "copied_from",
}


# RedmineUP Agile fields writable through ``update_redmine_issue``. The plugin
# stores the third as ``position``; ``agile_position`` is the alias it is read
# back under and is accepted on the write path too.
_WRITABLE_AGILE_KEYS = ("story_points", "agile_sprint_id", "position", "agile_position")


def _fetch_agile_data_raw(issue_id: int) -> Dict[str, Any]:
    """Fetch the raw RedmineUP ``agile_data`` record for an issue.

    Returns the plugin's ``agile_data`` object verbatim — including its ``id``
    and ``position`` — or an empty dict when the issue has no agile_data.
    Raises on any HTTP error (caller is responsible for catching).
    """
    # Lazy lookup so tests patching
    # `_client.REDMINE_URL` are observed at call time.
    from .. import _client

    client = _get_redmine_client()
    url = f"{_client.REDMINE_URL}/issues/{issue_id}/agile_data.json"
    payload = client.engine.request("get", url)
    return payload.get("agile_data", {}) or {}


def _fetch_agile_data(issue_id: int) -> Dict[str, Any]:
    """Fetch agile fields for an issue from the RedmineUP Agile endpoint.

    Returns a dict with story_points, agile_sprint_id, and agile_position.
    Raises on any HTTP error (caller is responsible for catching).
    """
    agile_data = _fetch_agile_data_raw(issue_id)
    return {
        "story_points": agile_data.get("story_points"),
        "agile_sprint_id": agile_data.get("agile_sprint_id"),
        "agile_position": agile_data.get("position"),
    }


def _apply_agile_data(issue_id: int, agile_attrs: Dict[str, Any]) -> None:
    """Write agile fields for an issue via the RedmineUP Agile endpoint.

    ``agile_attrs`` may contain any of the plugin's writable keys —
    ``story_points``, ``agile_sprint_id``, and ``position``. python-redmine's
    core ``issue.update`` does not understand ``agile_data_attributes``, so these
    must be sent to the plugin directly here rather than through the standard
    update path.

    The plugin declares ``accepts_nested_attributes_for :agile_data`` without
    ``update_only: true``, so a nested payload that omits the existing row's
    ``id`` *replaces* the agile_data row and nulls every field not included. To
    update in place, this first reads the current row and carries its ``id`` and
    existing values forward, then overlays the requested changes — so setting one
    field (e.g. the sprint) never wipes the others. An explicit ``None``/``0`` in
    ``agile_attrs`` still clears its field, since requested values take priority.

    Raises on any HTTP error from the write (caller is responsible for catching).
    """
    # Lazy lookup so tests patching
    # `_client.REDMINE_URL` are observed at call time.
    from .. import _client

    client = _get_redmine_client()

    # Read the current row so the write updates in place instead of replacing it.
    # A 404 means there is no agile_data row (or no such endpoint) and therefore
    # nothing to preserve, so fall back to a plain create. Any other failure is
    # left to propagate: without the current row the write below would be the
    # id-less payload that replaces the record, and we would be nulling fields we
    # never managed to read.
    try:
        current = _fetch_agile_data_raw(issue_id)
    except ResourceNotFoundError:
        current = {}

    attrs: Dict[str, Any] = {}
    row_id = current.get("id")
    if row_id is not None:
        attrs["id"] = row_id
    for key in ("story_points", "agile_sprint_id", "position"):
        value = current.get(key)
        if value is not None:
            attrs[key] = value
    attrs.update(agile_attrs)  # requested changes win (incl. explicit None/0)

    url = f"{_client.REDMINE_URL}/issues/{issue_id}.json"
    payload = json.dumps({"issue": {"agile_data_attributes": attrs}})
    client.engine.request(
        "put",
        url,
        headers={"Content-Type": "application/json"},
        data=payload,
    )


def _apply_agile_story_points(issue_id: int, story_points) -> None:
    """Write story_points for an issue via the RedmineUP Agile endpoint.

    Thin back-compat wrapper around :func:`_apply_agile_data`.

    Raises on any HTTP error (caller is responsible for catching).
    """
    _apply_agile_data(issue_id, {"story_points": story_points})


def _augment_with_agile_data(issue_id: int, result: Dict[str, Any]) -> Dict[str, Any]:
    """Merge RedmineUP Agile fields into a serialized issue dict.

    Adds ``story_points``, ``agile_sprint_id``, and ``agile_position`` so callers
    can read back agile state (e.g. confirm a sprint move) from the same response.
    A no-op when the Agile plugin is disabled, and omits the fields on any
    fetch failure, the same best-effort contract as ``get_redmine_issue``. The
    failure is logged, though: a 403 here (commonly an OAuth token without the
    ``view_agile_queries`` scope) otherwise reads as an issue that simply has
    no agile data. A 404 means just that, so it stays at debug level.
    """
    if _is_agile_enabled():
        try:
            result.update(_fetch_agile_data(issue_id))
        except ResourceNotFoundError:
            logging.debug("No agile data for issue %s", issue_id)
        except Exception as exc:
            logging.warning(
                "Could not fetch agile data for issue %s, omitting the agile "
                "fields: %s: %s",
                issue_id,
                type(exc).__name__,
                exc,
            )
    return result


def _issue_tags_to_list(issue: Any) -> List[Dict[str, Any]]:
    """Convert the AlphaNodes additional_tags ``tags`` array to a list.

    The plugin injects a ``tags`` array into the single-issue API response
    (``GET /issues/{id}.json``) when its ``active_issue_tags`` setting is on
    and the caller holds ``view_issue_tags`` on the project. Entries look like
    ``{"id": 3, "name": "fast-track"}``, but the plugin only emits ``id`` when
    the issue's (sorted) ``tag_list`` exactly matches its tag records — so in
    practice many responses are name-only (``{"name": "fast-track"}``). This
    normalizes both to ``{"id", "name"}`` with ``id`` set to ``None`` when the
    plugin omitted it; ``name`` is always the stable identifier.

    Returns an empty list when the attribute is absent — which is also what a
    caller lacking ``view_issue_tags`` sees, since the plugin then omits the
    field entirely.
    """
    raw_tags = getattr(issue, "tags", None)
    if not raw_tags:
        return []

    try:
        iterator = iter(raw_tags)
    except TypeError:
        return []

    tags: List[Dict[str, Any]] = []
    for tag in iterator:
        if isinstance(tag, dict):
            tags.append({"id": tag.get("id"), "name": tag.get("name")})
        else:
            tags.append(
                {"id": getattr(tag, "id", None), "name": getattr(tag, "name", None)}
            )
    return tags


# Fields that Redmine's /search.json endpoint actually populates.
# Anything beyond these requires a follow-up /issues.json fetch.
_SEARCH_API_NATIVE_FIELDS = frozenset({"id", "description"})

# Every filter `IssueQuery#initialize_available_filters` registers, read from
# Redmine 6.1.1 (`app/models/issue_query.rb:152-300`) rather than from a
# branch, and including the nine `IssueRelation::TYPES` names that loop
# registers. Redmine drops an unregistered filter parameter silently and
# answers 200 with the collection unnarrowed, so an allowlist costs a caller
# nothing it could have used; a key that is *not* a filter, on the other hand,
# can still mean something to another layer of the same request, which is what
# `_reject_unregistered_filter_keys` exists to stop.
#
# Three of these are registered conditionally and some are removed by
# `Tracker.disabled_core_fields`, which is safe in this direction: a superset
# refuses nothing Redmine would have read, and a name it does not register this
# time is dropped exactly as it is today.
_ISSUE_QUERY_FILTER_NAMES = frozenset(
    {
        "any_searchable",
        "assigned_to_id",
        "assigned_to_role",
        "attachment",
        "attachment_description",
        "author.group",
        "author.role",
        "author_id",
        "category_id",
        "child_id",
        "closed_on",
        "created_on",
        "description",
        "done_ratio",
        "due_date",
        "estimated_hours",
        "fixed_version.due_date",
        "fixed_version.status",
        "fixed_version_id",
        "is_private",
        "issue_id",
        "last_updated_by",
        "member_of_group",
        "notes",
        "parent_id",
        "priority_id",
        "project.status",
        "project_id",
        "spent_time",
        "start_date",
        "status_id",
        "subject",
        "subproject_id",
        "tracker_id",
        "updated_by",
        "updated_on",
        "watcher_id",
        # IssueRelation::TYPES, registered by the loop at :283-288.
        "blocked",
        "blocks",
        "copied_from",
        "copied_to",
        "duplicated",
        "duplicates",
        "follows",
        "precedes",
        "relates",
    }
)

# `IssueQuery` calls `add_associations_custom_fields_filters :project, :author,
# :assigned_to, :fixed_version` (`issue_query.rb:282`), so `<name>.cf_<id>` is
# a registered filter for each of these.
_ISSUE_QUERY_ASSOCIATIONS = frozenset(
    {"project", "author", "assigned_to", "fixed_version"}
)

# Keys `filters` may carry that shape the request rather than filter the
# collection, and so are not in `IssueQuery`'s registered set. `include` is read
# back out of the dict and normalised when relations are wanted, deliberately
# accepting a list, so the scalar rule must not reach it. `sort` is an ordering
# parameter this tool also names. `limit` and `offset` are here because some
# MCP clients wrap every parameter into `filters`, which
# `test_mcp_parameter_unwrapping` pins as supported -- they are moved onto the
# named parameters before the merge rather than refused, so that the bounds
# applied to those parameters apply to these too. Before that they rode the
# merged dict, which is spread last, and beat both the `le=1000` bound and the
# cap in the body; python-redmine issues one request per 100 rows *asked for*,
# so an unbounded limit multiplies the request count rather than the rows.
# `query_id` runs a saved query and is a documented route here
# (`list_redmine_queries` points callers at it): it is an integer selector, not
# a `decode` branch or a credential, so it is exempt from the reserved-key rule
# on this tool while `fields` and `f` stay refused. The scalar rule still
# applies to it, so a list or dict `query_id` is refused.
_ISSUE_REQUEST_PARAM_KEYS = frozenset(
    {"include", "sort", "limit", "offset", "query_id"}
)

# The AlphaNodes additional_tags plugin registers a ``tags`` filter on
# `IssueQuery` (``tags=foo``, ``tags=foo|bar``, ``tags=!*``). It is accepted
# only while REDMINE_TAGS_ENABLED is on: without the plugin Redmine would drop
# it and answer with the collection unnarrowed.
_TAGS_ISSUE_QUERY_FILTER_NAMES = frozenset({"tags"})
_ISSUE_WINDOW_KEYS = ("limit", "offset")


def _reject_issue_filters(filters: Any) -> Optional[str]:
    """Return an error message if ``filters`` is not safe to forward.

    `list_redmine_issues` hands its dict to `issue.filter(**filters)`, which
    runs it through python-redmine's `Issue.bulk_decode`. That is a stronger
    reason to validate than the project list had: the dict does not merely
    become a query string, it reaches `decode`, whose `uploads` branch reads
    each named `path` off the local filesystem and uploads it before the
    request being asked for is issued.
    """
    if filters is None:
        return None
    if not isinstance(filters, dict):
        return "filters must be a dict of Redmine query parameters."
    # `query_id` is a reserved key on the project list but a documented filter
    # here, so it is excused from the reserved-key rule while `fields` and `f`
    # stay refused. It still faces the scalar rule below.
    reserved = _reject_reserved_query_keys(
        {k: v for k, v in filters.items() if k != "query_id"}
    )
    if reserved:
        return reserved
    # A registered extension's filters join the accepted names while its
    # family is enabled. Widening the list rather than opening it keeps what
    # the check is for: Redmine drops a filter it does not know and answers
    # 200 with the collection unnarrowed, which reads exactly like a filter
    # that matched everything.
    registered = _ISSUE_QUERY_FILTER_NAMES | frozenset(extension_issue_query_filters())
    if _is_tags_enabled():
        registered |= _TAGS_ISSUE_QUERY_FILTER_NAMES
    if _is_helpdesk_tickets_enabled():
        registered |= HELPDESK_ISSUE_QUERY_FILTER_NAMES
    unregistered = _reject_unregistered_filter_keys(
        {k: v for k, v in filters.items() if k not in _ISSUE_REQUEST_PARAM_KEYS},
        registered,
        _ISSUE_QUERY_ASSOCIATIONS,
    )
    if unregistered:
        return unregistered
    non_scalar = _reject_non_scalar_filter_values(
        {k: v for k, v in filters.items() if k != "include"}
    )
    if non_scalar:
        return non_scalar
    helpdesk = helpdesk_filters_in(filters)
    if helpdesk and "query_id" in filters:
        return (
            f"filters['{helpdesk[0]}'] cannot be combined with query_id: Redmine "
            "runs the saved query and ignores the other filters."
        )
    subprojects = filters.get("subproject_id", HELPDESK_MAIN_PROJECT_ONLY)
    if helpdesk and subprojects != HELPDESK_MAIN_PROJECT_ONLY:
        return (
            f"filters['{helpdesk[0]}'] searches one project, so subproject_id can "
            f'only be "{HELPDESK_MAIN_PROJECT_ONLY}". Search each subproject on '
            "its own by passing it as project_id."
        )
    return reject_helpdesk_filter_values({k: filters[k] for k in helpdesk})


def _redmine_applies(client: Any, filters: Dict[str, Any], name: str) -> bool:
    """Whether Redmine applies the Helpdesk filter ``name`` to this request.

    Redmine drops a filter the plugin did not register for the caller and
    answers with every issue. So the same request is sent with a value no ticket
    has: any row back means the filter was dropped. Everything else in the
    request is kept, because the plugin decides per project. An empty answer is
    safe either way, since the caller's own request then has nothing to return
    beyond what the filter matches.
    """
    probe = {k: v for k, v in filters.items() if k not in ("include", "sort")}
    probe.update({name: HELPDESK_NO_MATCH_VALUES[name], "limit": 1, "offset": 0})
    return not list(client.issue.filter(**probe))


def _apply_helpdesk_filters(
    client: Any, filters: Dict[str, Any]
) -> Tuple[Dict[str, Any], Optional[str]]:
    """Name each Helpdesk filter as this server does, in the main project only.

    Returns the filters to send, and the first Helpdesk filter that Redmine
    would ignore under either of its names.
    """
    names = helpdesk_filters_in(filters)
    if names:
        filters = {**filters, "subproject_id": HELPDESK_MAIN_PROJECT_ONLY}
    for name in names:
        if _redmine_applies(client, filters, name):
            continue
        other = HELPDESK_FILTER_OTHER_NAME.get(name)
        # An extension may have registered the other name for its own filter.
        if other is None or other in extension_issue_query_filters():
            return filters, name
        renamed = {(other if k == name else k): v for k, v in filters.items()}
        if not _redmine_applies(client, renamed, other):
            return filters, name
        filters = renamed
    return filters, None


# Batch size for /issues.json hydration. The Redmine `issue_id=` filter
# accepts a comma-separated list; we cap each request to avoid URL-length
# issues on servers/proxies with stricter limits.
_HYDRATION_BATCH_SIZE = 100


def _search_needs_hydration(fields: Optional[List[str]]) -> bool:
    """Return True when the requested field set requires /issues.json data.

    /search.json only returns id and description. Skip the extra request
    when the caller doesn't ask for anything else.
    """
    if fields is None or fields == ["*"] or fields == ["all"]:
        return True
    if not fields:
        return False
    return any(f not in _SEARCH_API_NATIVE_FIELDS for f in fields)


# The issue id in a search result's `url`. Not anchored, so a Redmine under a
# sub-URI (`https://host/redmine/issues/42`) still matches.
_SEARCH_URL_ISSUE_ID = re.compile(r"/issues/(\d+)")


def _search_row_value(row: Any, key: str) -> Any:
    """Read a key off a search row as Redmine sent it.

    Goes through ``raw()`` when there is one: on a python-redmine resource
    ``url`` is a property built from ``id``, not the ``url`` in the payload.
    """
    raw = getattr(row, "raw", None)
    if callable(raw):
        try:
            payload = raw()
        except Exception:
            payload = None
        if isinstance(payload, dict):
            return payload.get(key)
    return getattr(row, key, None)


def _search_result_issue_id(row: Any) -> Any:
    """Return the real issue id of a search row.

    Easy Redmine offsets the ``id`` in /search.json per entity type (issues
    by 300000000), while ``url`` keeps the real one. Read it from ``url``
    once any query or fragment is gone, and fall back to ``id``.
    """
    url = _search_row_value(row, "url")
    if isinstance(url, str):
        path = url.split("#", 1)[0].split("?", 1)[0]
        match = _SEARCH_URL_ISSUE_ID.search(path)
        if match:
            return int(match.group(1))
    return getattr(row, "id", None)


def _search_title_subject(title: str, issue_id: Any) -> str:
    """Strip the stock ``Tracker #id (Status): `` prefix off a search title.

    Only a prefix carrying the row's own id is stripped: tracker and status
    names can hold spaces and parentheses, so a looser pattern could eat
    part of the subject. Easy Redmine sends the plain subject, left as is.
    """
    prefix = re.match(rf".*?#{issue_id} \(.*?\): ", title, re.DOTALL)
    return title[prefix.end() :] if prefix else title


class _SparseSearchRow:
    """A search row that was not hydrated, with its real id and a subject.

    Everything else is read from the row as /search.json returned it.
    """

    def __init__(self, row: Any) -> None:
        self._row = row
        self.id = _search_result_issue_id(row)
        title = _search_row_value(row, "title")
        if isinstance(title, str):
            self.subject = _search_title_subject(title, self.id)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._row, name)


def _hydrate_search_results(search_results: List[Any]) -> List[Any]:
    """Re-fetch search hits via /issues.json so structured fields populate.

    The Redmine Search API returns only id/title/description snippets;
    callers expect full issue records (status, priority, project,
    assigned_to, author, timestamps). This calls /issues.json with the
    matching ids and substitutes the full record where available.

    Preserves the original search ordering. Falls back per-issue to the
    sparse search result for any id missing from the hydration response,
    with the real id and a subject taken from its title. On any unexpected
    error, returns the sparse rows so the caller never loses data.
    """
    if not search_results:
        return search_results

    ids: List[Any] = []
    for issue in search_results:
        issue_id = _search_result_issue_id(issue)
        if issue_id is not None:
            ids.append(issue_id)

    if not ids:
        return [_SparseSearchRow(issue) for issue in search_results]

    hydrated_by_id: Dict[Any, Any] = {}
    try:
        for start in range(0, len(ids), _HYDRATION_BATCH_SIZE):
            batch = ids[start : start + _HYDRATION_BATCH_SIZE]
            id_str = ",".join(str(x) for x in batch)
            # status_id="*" overrides /issues.json's default "open issues only"
            # filter so closed issues that matched the search still hydrate.
            page = _get_redmine_client().issue.filter(
                issue_id=id_str,
                status_id="*",
            )
            for full_issue in page:
                full_id = getattr(full_issue, "id", None)
                if full_id is not None:
                    hydrated_by_id[full_id] = full_issue
    except Exception as e:
        logging.warning(f"Failed to hydrate search results, returning sparse data: {e}")
        return [_SparseSearchRow(issue) for issue in search_results]

    missing = len(set(ids) - set(hydrated_by_id))
    if missing:
        logging.warning(
            f"Hydration returned {len(ids) - missing} of {len(ids)} search "
            f"results, returning sparse data for the other {missing}"
        )

    rows: List[Any] = []
    for issue in search_results:
        full_issue = hydrated_by_id.get(_search_result_issue_id(issue))
        rows.append(full_issue if full_issue is not None else _SparseSearchRow(issue))
    return rows


def _add_parent_details(
    client: Any, issues: List[Any], rows: List[Dict[str, Any]]
) -> None:
    """Set ``parent`` on each row to its id, subject and tracker, or ``None``.

    ``rows`` are ``issues`` serialized, in the same order. The parent ids come
    from ``issues``, since a narrowed ``fields`` may have left ``parent`` off
    the row. Parents that are not among ``issues`` are looked up in batches. One
    Redmine does not return keeps a null subject and tracker, and so does one
    whose lookup failed, which also gets an ``error``.
    """
    # Only `.id` is read: Redmine sends nothing else for a parent.
    parents = [getattr(issue, "parent", None) for issue in issues]
    parent_ids = [None if parent is None else parent.id for parent in parents]
    known = {issue.id: issue for issue in issues}
    wanted = [i for i in dict.fromkeys(parent_ids) if i is not None and i not in known]
    failed: Set[int] = set()
    for start in range(0, len(wanted), _HYDRATION_BATCH_SIZE):
        batch = wanted[start : start + _HYDRATION_BATCH_SIZE]
        try:
            # status_id="*" finds closed parents too. Without a limit
            # python-redmine reads every page, which on a Redmine that ignored
            # issue_id would be the whole tracker.
            page = client.issue.filter(
                issue_id=",".join(str(x) for x in batch),
                status_id="*",
                limit=_HYDRATION_BATCH_SIZE,
            )
            known.update({row.id: row for row in page if row.id in batch})
        except Exception as e:
            logging.warning(f"Failed to look up {len(batch)} parent issues: {e}")
            failed.update(batch)

    for parent_id, row in zip(parent_ids, rows):
        if parent_id is None:
            row["parent"] = None
            continue
        parent = known.get(parent_id)
        row["parent"] = {
            "id": parent_id,
            "subject": getattr(parent, "subject", None),
            "tracker": _named_ref(getattr(parent, "tracker", None)),
        }
        if parent_id in failed:
            row["parent"]["error"] = "Could not look up the parent issue."


# Top-level keys of an issue payload that `_issue_to_dict` serializes itself.
# Anything else Redmine sends at the top level is passed through under
# `unmapped_fields`.
_ISSUE_MAPPED_KEYS = frozenset(
    {
        "id",
        "subject",
        "description",
        "project",
        "status",
        "priority",
        "tracker",
        "author",
        "assigned_to",
        "category",
        "fixed_version",
        "parent",
        "start_date",
        "due_date",
        "done_ratio",
        "estimated_hours",
        "spent_hours",
        "total_estimated_hours",
        "total_spent_hours",
        "is_private",
        "closed_on",
        "created_on",
        "updated_on",
        "custom_fields",
    }
)

# python-redmine pre-seeds every include and relation name to None on the
# resource, so they sit in `raw()` on a stock Redmine whether or not they were
# requested. Read off the class rather than hand-written, so the list cannot
# drift: it also keeps a whole `include=journals` payload out of
# `unmapped_fields`, where it would sidestep the journal pagination in
# `get_redmine_issue`.
# Keys the search endpoint puts on its own result rows. `_hydrate_search_results`
# returns those sparse rows when the hydrating fetch fails or misses, and their
# `raw()` still carries these three -- stock Redmine fields that would otherwise
# be reported as plugin additions.
_SEARCH_RESULT_KEYS = frozenset({"title", "url", "datetime"})

_ISSUE_PAYLOAD_SKIP_KEYS = frozenset(
    _ISSUE_MAPPED_KEYS
    | _SEARCH_RESULT_KEYS
    | set(Issue._includes)
    | set(Issue._relations)
)

# Cap on the serialized length of a single passed-through value, measured
# *after* the boundary tags are added, since that is what reaches the client:
# every string wrapped costs another ~75 characters, so a value that fits the
# cap raw can be several times the cap once nested leaves are wrapped. Plugins
# hang rendering junk off the issue (Easy Redmine's `css_classes`, for one)
# that is long and of no use to a model. Size is the honest filter here; a
# per-plugin name list only covers the plugins we happen to have seen.
_UNMAPPED_VALUE_MAX_CHARS = 1000


def _serialized_length(value: Any) -> int:
    """Length of a value once serialized, used for the pass-through cap."""
    try:
        return len(json.dumps(value, default=str))
    except Exception:
        return len(str(value))


def _wrap_nested_insecure_content(value: Any) -> Any:
    """Wrap every string inside a passed-through value, nested ones included.

    Plugin free text is user-authored the same way `description` and journal
    notes are, so it gets the same boundary tags. Dict keys are field names,
    not content, and are left alone.
    """
    if isinstance(value, str):
        return wrap_insecure_content(value)
    if isinstance(value, dict):
        return {key: _wrap_nested_insecure_content(val) for key, val in value.items()}
    if isinstance(value, list):
        return [_wrap_nested_insecure_content(item) for item in value]
    return value


def _issue_unmapped_fields(issue: Any) -> Dict[str, Any]:
    """Collect top-level issue fields this serializer does not otherwise emit.

    Redmine distributions and plugins add their own top-level keys to the
    issue JSON (Easy Redmine sends ``easy_sprint`` and ``easy_story_points``,
    for example). python-redmine keeps them in the decoded payload, but a
    serializer built from a fixed key set drops them. This reads the payload
    through ``raw()`` -- never ``getattr`` -- so an unknown key can neither
    trigger a lazy fetch nor be mangled by resource encoding.

    ``None`` values are dropped: on a stock Redmine every include and relation
    name is present and null, and a null says nothing a caller can use.

    Args:
        issue: The python-redmine Issue object (or any object exposing
            ``raw()`` as a dict; anything else yields an empty dict).

    Returns:
        Dict of the top-level keys absent from ``_ISSUE_PAYLOAD_SKIP_KEYS``,
        with their strings wrapped against prompt injection and any value
        dropped that is oversized once wrapped. Empty when there are none.
    """
    raw = getattr(issue, "raw", None)
    if not callable(raw):
        return {}
    try:
        payload = raw()
    except Exception:
        return {}
    if not isinstance(payload, dict):
        return {}

    skip = _ISSUE_PAYLOAD_SKIP_KEYS
    if _is_tags_enabled():
        # With the plugin enabled `tags` has its own serializer
        # (`_issue_tags_to_list`); with it disabled the key is just another
        # unmapped plugin field.
        skip = skip | {"tags"}
    # A fork's own presentation keys, named by the extension that owns them.
    # The size cap below is the general filter and stays the general filter;
    # this is for what is short, useless and on every single issue, which
    # size cannot tell from a short and useful value (#331).
    skip = skip | extension_issue_payload_skip_keys()

    unmapped: Dict[str, Any] = {}
    for key, value in payload.items():
        if not isinstance(key, str) or key in skip:
            continue
        if value is None:
            continue
        wrapped = _wrap_nested_insecure_content(value)
        if _serialized_length(wrapped) > _UNMAPPED_VALUE_MAX_CHARS:
            continue
        unmapped[key] = wrapped
    return unmapped


def _issue_to_dict(
    issue: Any,
    include_custom_fields: bool = False,
    include_relations: bool = False,
) -> Dict[str, Any]:
    """Convert a python-redmine Issue object to a serializable dict.

    Top-level keys the standard Redmine API does not define (added by a
    distribution or plugin) are passed through under ``unmapped_fields``; the key
    is present only when there is at least one such field.
    """
    # Use getattr for all potentially missing attributes (search API may not return all)
    assigned = getattr(issue, "assigned_to", None)
    project = getattr(issue, "project", None)
    status = getattr(issue, "status", None)
    priority = getattr(issue, "priority", None)
    author = getattr(issue, "author", None)
    tracker = getattr(issue, "tracker", None)
    category = getattr(issue, "category", None)
    fixed_version = getattr(issue, "fixed_version", None)
    parent = getattr(issue, "parent", None)

    issue_dict = {
        "id": getattr(issue, "id", None),
        "subject": getattr(issue, "subject", ""),
        "description": wrap_insecure_content(getattr(issue, "description", "")),
        "project": (
            {"id": project.id, "name": project.name} if project is not None else None
        ),
        "status": (
            {"id": status.id, "name": status.name} if status is not None else None
        ),
        "priority": (
            {"id": priority.id, "name": priority.name} if priority is not None else None
        ),
        "tracker": (
            {"id": tracker.id, "name": tracker.name} if tracker is not None else None
        ),
        "author": (
            {"id": author.id, "name": author.name} if author is not None else None
        ),
        "assigned_to": (
            {
                "id": assigned.id,
                "name": assigned.name,
            }
            if assigned is not None
            else None
        ),
        # Standard fields returned by Redmine's default issue JSON.
        # The sibling gantt serializer already exposes a subset of these.
        # see GitHub issue #174.
        "category": (
            {"id": category.id, "name": category.name} if category is not None else None
        ),
        "fixed_version": (
            {"id": fixed_version.id, "name": fixed_version.name}
            if fixed_version is not None
            else None
        ),
        "parent": ({"id": parent.id} if parent is not None else None),
        "start_date": _safe_isoformat(getattr(issue, "start_date", None)),
        "due_date": _safe_isoformat(getattr(issue, "due_date", None)),
        "done_ratio": getattr(issue, "done_ratio", None),
        "estimated_hours": getattr(issue, "estimated_hours", None),
        "spent_hours": getattr(issue, "spent_hours", None),
        # Stock Redmine 3.x+ sends both on the issue; they carry the subtask
        # rollup the two fields above leave out.
        "total_estimated_hours": getattr(issue, "total_estimated_hours", None),
        "total_spent_hours": getattr(issue, "total_spent_hours", None),
        "is_private": getattr(issue, "is_private", None),
        "closed_on": _safe_isoformat(getattr(issue, "closed_on", None)),
        "created_on": _safe_isoformat(getattr(issue, "created_on", None)),
        "updated_on": _safe_isoformat(getattr(issue, "updated_on", None)),
    }

    if include_custom_fields:
        issue_dict["custom_fields"] = _custom_fields_to_list(issue)
    if include_relations:
        issue_dict["relations"] = _issue_relations_to_list(issue)

    unmapped = _issue_unmapped_fields(issue)
    if unmapped:
        issue_dict["unmapped_fields"] = unmapped

    return issue_dict


def _issue_to_dict_selective(
    issue: Any,
    fields: Optional[List[str]] = None,
    include_custom_fields: bool = False,
    include_relations: bool = False,
) -> Dict[str, Any]:
    """Convert a python-redmine Issue object to a dict with selected fields.

    Args:
        issue: The python-redmine Issue object to convert.
        fields: List of field names to include. If None, ["*"], or ["all"],
                returns all fields (same as _issue_to_dict). Invalid or
                missing fields are silently skipped.
        include_custom_fields: Add ``custom_fields``, whether or not
                ``fields`` names it.
        include_relations: Add ``relations``, whether or not ``fields`` names
                it. The caller must have asked Redmine for
                ``include=relations``; this reads the payload and never
                fetches.

    Available fields:
        - id: Issue ID
        - subject: Issue subject/title
        - description: Issue description
        - project: Project info (dict with id and name)
        - status: Status info (dict with id and name)
        - priority: Priority info (dict with id and name)
        - tracker: Tracker/type info (dict with id and name, or None)
        - author: Author info (dict with id and name)
        - assigned_to: Assigned user info (dict with id and name, or None)
        - category: Issue category (dict with id and name, or None)
        - fixed_version: Target version (dict with id and name, or None)
        - parent: Parent issue (dict with id, or None)
        - start_date: Scheduled start date (ISO format, or None)
        - due_date: Scheduled due date (ISO format, or None)
        - done_ratio: Completion percentage (int, or None)
        - estimated_hours: Estimated effort in hours (float, or None)
        - spent_hours: Logged effort in hours (float, or None)
        - total_estimated_hours: Estimated effort including subtasks (float,
          or None)
        - total_spent_hours: Logged effort including subtasks (float, or None)
        - is_private: Whether the issue is private (bool, or None)
        - closed_on: Closure timestamp (ISO format, or None)
        - created_on: Creation timestamp (ISO format)
        - updated_on: Last update timestamp (ISO format)
        - custom_fields: Custom field values (list of {id, name, value})
        - relations: Issue relations (list of
          {id, issue_id, issue_to_id, relation_type, delay}); needs
          ``include=relations`` on the request that fetched the issue
        - unmapped_fields: Top-level keys the standard Redmine API does not
          define (added by a distribution or plugin, e.g. Easy Redmine's
          ``easy_sprint``), as Redmine sent them. Omitted when there are
          none, also from the "all fields" result.

    Returns:
        Dictionary containing only the requested fields.

    Examples:
        >>> _issue_to_dict_selective(issue, ["id", "subject"])
        {"id": 123, "subject": "Bug fix"}

        >>> _issue_to_dict_selective(issue, ["*"])
        # Returns all fields (same as _issue_to_dict)

        >>> _issue_to_dict_selective(issue, None)
        # Returns all fields (same as _issue_to_dict)
    """
    # The request-side guard in list_redmine_issues accepts any sequence, so
    # normalize before the sentinel comparisons or ("*",) would select nothing.
    if isinstance(fields, tuple):
        fields = list(fields)

    # Handle "all fields" cases
    if fields is None or fields == ["*"] or fields == ["all"]:
        return _issue_to_dict(
            issue,
            include_custom_fields=include_custom_fields,
            include_relations=include_relations,
        )

    # Build field mapping with all available fields
    # Use getattr for all potentially missing attributes (search API may not return all)
    assigned = getattr(issue, "assigned_to", None)
    project = getattr(issue, "project", None)
    status = getattr(issue, "status", None)
    priority = getattr(issue, "priority", None)
    author = getattr(issue, "author", None)
    tracker = getattr(issue, "tracker", None)
    category = getattr(issue, "category", None)
    fixed_version = getattr(issue, "fixed_version", None)
    parent = getattr(issue, "parent", None)

    all_fields = {
        "id": getattr(issue, "id", None),
        "subject": getattr(issue, "subject", ""),
        "description": wrap_insecure_content(getattr(issue, "description", "")),
        "project": (
            {"id": project.id, "name": project.name} if project is not None else None
        ),
        "status": (
            {"id": status.id, "name": status.name} if status is not None else None
        ),
        "priority": (
            {"id": priority.id, "name": priority.name} if priority is not None else None
        ),
        "tracker": (
            {"id": tracker.id, "name": tracker.name} if tracker is not None else None
        ),
        "author": (
            {"id": author.id, "name": author.name} if author is not None else None
        ),
        "assigned_to": (
            {
                "id": assigned.id,
                "name": assigned.name,
            }
            if assigned is not None
            else None
        ),
        "category": (
            {"id": category.id, "name": category.name} if category is not None else None
        ),
        "fixed_version": (
            {"id": fixed_version.id, "name": fixed_version.name}
            if fixed_version is not None
            else None
        ),
        "parent": ({"id": parent.id} if parent is not None else None),
        "start_date": _safe_isoformat(getattr(issue, "start_date", None)),
        "due_date": _safe_isoformat(getattr(issue, "due_date", None)),
        "done_ratio": getattr(issue, "done_ratio", None),
        "estimated_hours": getattr(issue, "estimated_hours", None),
        "spent_hours": getattr(issue, "spent_hours", None),
        # Stock Redmine 3.x+ sends both on the issue; they carry the subtask
        # rollup the two fields above leave out.
        "total_estimated_hours": getattr(issue, "total_estimated_hours", None),
        "total_spent_hours": getattr(issue, "total_spent_hours", None),
        "is_private": getattr(issue, "is_private", None),
        "closed_on": _safe_isoformat(getattr(issue, "closed_on", None)),
        "created_on": _safe_isoformat(getattr(issue, "created_on", None)),
        "updated_on": _safe_isoformat(getattr(issue, "updated_on", None)),
    }

    # A flag means the same thing here as in _issue_to_dict: add the key.
    # Without this, combining a flag with a narrowed `fields` would request the
    # include, pay for the bigger payload, and drop the result.
    keys = list(fields)
    if include_custom_fields and "custom_fields" not in keys:
        keys.append("custom_fields")
    if include_relations and "relations" not in keys:
        keys.append("relations")

    # Both read the payload Redmine already sent, so neither costs a request --
    # but building one is not free, so only do it when it was selected.
    if "custom_fields" in keys:
        all_fields["custom_fields"] = _custom_fields_to_list(issue)
    if include_relations:
        # Gated on the flag rather than on `keys`, because only the flag says
        # `include=relations` was requested. `search_redmine_issues` shares
        # this serializer and never requests it, so honouring the name alone
        # there would return a permanently empty key.
        all_fields["relations"] = _issue_relations_to_list(issue)
    if "unmapped_fields" in keys:
        unmapped = _issue_unmapped_fields(issue)
        if unmapped:
            all_fields["unmapped_fields"] = unmapped

    # Return only requested fields (silently skip invalid field names)
    return {key: all_fields[key] for key in keys if key in all_fields}


# Attribute changes whose values are free-form user text (rather than numeric
# IDs, enums or dates) and so must be wrapped against prompt injection.
_FREE_TEXT_ATTR_NAMES = {"description", "subject"}


def _detail_value_is_free_text(property_name: Any, field_name: Any) -> bool:
    """Whether a journal detail's old/new values are free-form user text.

    Custom-field values (``cf``), the free-text attributes ``description`` and
    ``subject``, and attachment filenames (``attachment``) carry
    attacker-controllable prose and must be wrapped like journal notes are.
    Everything else (status/assignee/priority IDs, dates, numbers) is
    structured and left raw to avoid bloating the output with boundary tags.
    """
    if property_name in ("cf", "attachment"):
        return True
    if property_name == "attr" and field_name in _FREE_TEXT_ATTR_NAMES:
        return True
    return False


# Above this many characters, a journal detail's before/after text is
# reported by length rather than in full. Redmine journals a description
# change with both the old and the new text, so a ticket whose description
# is edited repeatedly carries several copies of it in its change log --
# measured at 94% of an 879k-character issue response, against 0.5% of
# actual comment text (#313). The current values live on the issue itself;
# what a reader needs from a field change is that it happened, when, and by
# whom.
_JOURNAL_VALUE_MAX_CHARS_DEFAULT = 500


def _journal_value_max_chars() -> int:
    """Threshold for eliding a journal detail's values. ``0`` disables it."""
    raw = os.getenv("REDMINE_MCP_JOURNAL_VALUE_MAX_CHARS")
    if raw is None or raw.strip() == "":
        return _JOURNAL_VALUE_MAX_CHARS_DEFAULT
    try:
        value = int(raw)
    except ValueError:
        return _JOURNAL_VALUE_MAX_CHARS_DEFAULT
    return max(value, 0)


def _journal_details_to_list(
    journal: Any, include_values: bool = False
) -> List[Dict[str, Any]]:
    """Convert a journal's raw ``details`` (list of dicts) to a serializable list.

    python-redmine exposes journal field-changes as plain dicts with keys
    ``property``, ``name``, ``old_value`` and ``new_value``. The ``getattr``
    fallback defends against the library ever wrapping the items in objects.

    Free-text values (custom fields, ``description``/``subject`` edits,
    attachment filenames) are passed through ``wrap_insecure_content`` so that
    field-change history cannot smuggle prompt-injection payloads past the same
    protection applied to journal notes.

    A value longer than ``REDMINE_MCP_JOURNAL_VALUE_MAX_CHARS`` is replaced by
    its length unless ``include_values`` asks for the text (#313). The item
    then carries ``old_value_length`` / ``new_value_length`` and
    ``elided: True``; the value keys stay present and hold ``None``, so a
    caller reading them does not get a ``KeyError`` and can tell an elided
    value from an empty one by the flag.
    """
    raw = getattr(journal, "details", None)
    if not raw:
        return []
    details: List[Dict[str, Any]] = []
    try:
        iterator = iter(raw)
    except TypeError:
        return []
    keys = ("property", "name", "old_value", "new_value")
    limit = 0 if include_values else _journal_value_max_chars()
    for d in iterator:
        if isinstance(d, dict):
            item = {k: d.get(k) for k in keys}
        else:
            item = {k: getattr(d, k, None) for k in keys}

        elided = False
        if limit:
            for key in ("old_value", "new_value"):
                value = item[key]
                if isinstance(value, str) and len(value) > limit:
                    item[f"{key}_length"] = len(value)
                    item[key] = None
                    elided = True
        if elided:
            item["elided"] = True

        # Wrap what survives. Measuring before wrapping keeps the reported
        # length the field's own, not the boundary tags'.
        if _detail_value_is_free_text(item["property"], item["name"]):
            item["old_value"] = wrap_insecure_content(item["old_value"])
            item["new_value"] = wrap_insecure_content(item["new_value"])
        details.append(item)
    return details


def _journals_to_list(
    issue: Any, include_journal_values: bool = False
) -> List[Dict[str, Any]]:
    """Convert journals on an issue object to a list of dicts."""
    journals: List[Dict[str, Any]] = []
    for journal in _included_resources(issue, "journals"):
        notes = getattr(journal, "notes", "")
        details = _journal_details_to_list(journal, include_journal_values)
        # Keep journals that have a note OR field-change details. Entries with
        # neither carry no information and are skipped.
        if not notes and not details:
            continue
        user = getattr(journal, "user", None)
        journals.append(
            {
                "id": journal.id,
                "user": (
                    {
                        "id": user.id,
                        "name": user.name,
                    }
                    if user is not None
                    else None
                ),
                "notes": wrap_insecure_content(notes) if notes else "",
                # Of the *raw* notes, not of what sits in ``notes`` above:
                # ``wrap_insecure_content`` adds boundary tags with a fresh
                # random id per call, so a caller hashing what it read could
                # never match. Echo this back as ``notes_expected_sha256``
                # to patch safely (#317).
                "notes_sha256": hashlib.sha256(
                    (notes or "").encode("utf-8")
                ).hexdigest(),
                "created_on": _safe_isoformat(getattr(journal, "created_on", None)),
                "private_notes": bool(getattr(journal, "private_notes", False)),
                "details": details,
            }
        )
    return journals


def _attachments_to_list(issue: Any) -> List[Dict[str, Any]]:
    """Convert attachments on an issue object to a list of dicts."""
    return [
        _attachment_to_dict(attachment)
        for attachment in _included_resources(issue, "attachments")
    ]


_MAX_REFUSAL_JOURNALS = 5


def _raw_journal_ids(issue: Any) -> List[int]:
    """Return sorted integer ids of all journals on an issue payload."""
    raw = _included_resources(issue, "journals")
    return sorted(
        j_id
        for j in raw
        if isinstance((j_id := getattr(j, "id", None)), int)
        and not isinstance(j_id, bool)
    )


def _newest_journal_id(issue: Any) -> Optional[int]:
    """Return the id of the newest journal on an issue, or None."""
    ids = _raw_journal_ids(issue)
    return ids[-1] if ids else None


def _check_last_seen_journal_id(
    issue_id: int,
    issue: Any,
    last_seen_journal_id: Optional[int],
    required: bool,
) -> Optional[Dict[str, Any]]:
    """Refuse an update when the caller has not seen the issue's journals."""
    raw_ids = _raw_journal_ids(issue)
    newest_id = raw_ids[-1] if raw_ids else None

    def _refuse(
        msg: str, keep_ids: Optional[Set[int]] = None, count: Optional[int] = None
    ) -> Dict[str, Any]:
        shown = sorted(
            (
                e
                for e in _journals_to_list(issue)
                if keep_ids is None or e.get("id") in keep_ids
            ),
            key=lambda entry: entry.get("id") or 0,
        )
        result: Dict[str, Any] = {
            "error": msg,
            "code": "STALE_JOURNAL",
            "newest_journal_id": newest_id,
            "journals": shown[-_MAX_REFUSAL_JOURNALS:],
        }
        if count is not None:
            result["unseen_journal_count"] = count
        return result

    if last_seen_journal_id is None:
        if not required or not raw_ids:
            return None
        return _refuse(
            f"Issue {issue_id} has journal entries and last_seen_journal_id is "
            "required (REDMINE_MCP_REQUIRE_LAST_SEEN_JOURNAL_ID=true). Nothing "
            f"was changed. Retry with last_seen_journal_id={newest_id}.",
            count=len(raw_ids),
        )

    # Check exact membership: journal ids are global and have gaps.
    if (
        isinstance(last_seen_journal_id, bool)
        or not isinstance(last_seen_journal_id, int)
        or last_seen_journal_id not in set(raw_ids)
    ):
        hint = (
            f"retry with last_seen_journal_id={newest_id}"
            if newest_id is not None
            else "this issue has no journal entries; retry without it"
        )
        return _refuse(
            f"last_seen_journal_id {last_seen_journal_id!r} is not a journal id "
            f"of issue {issue_id}. Nothing was changed; {hint}."
        )

    newer_ids = [jid for jid in raw_ids if jid > last_seen_journal_id]
    if not newer_ids:
        return None
    noun = "entry" if len(newer_ids) == 1 else "entries"
    return _refuse(
        f"Issue {issue_id} has {len(newer_ids)} newer journal {noun} since "
        f"journal {last_seen_journal_id}. Nothing was changed. Retry with "
        f"last_seen_journal_id={newest_id}.",
        keep_ids=set(newer_ids),
        count=len(newer_ids),
    )


_NON_ATTR_SENT_KEYS = frozenset(
    {
        "notes",
        "private_notes",
        "custom_fields",
        "uploads",
        "deleted_attachment_ids",
        "watcher_user_ids",
        "tag_list",
    }
)


def _current_user_id() -> Optional[int]:
    """Return the authenticated caller's Redmine user id, or None if unknown."""
    from .. import _client

    if _client.REDMINE_AUTH_MODE == "trusted-header":
        from .._trusted_header import resolve_trusted_user

        try:
            request = _client.get_http_request()
        except RuntimeError:
            request = None
        try:
            user = resolve_trusted_user(request)
        except Exception:  # noqa: BLE001 - best-effort; unknown keeps all entries
            return None
        uid = user.get("id") if isinstance(user, dict) else None
        return uid if isinstance(uid, int) and not isinstance(uid, bool) else None

    owner = staged_upload_owner()
    if owner and owner.startswith("redmine-user:"):
        raw_id = owner.split(":", 1)[1]
        if raw_id.isdigit():
            return int(raw_id)

    try:
        user = _get_redmine_client().user.get("current")
    except Exception:  # noqa: BLE001 - best-effort; unknown keeps all entries
        return None
    uid = getattr(user, "id", None)
    return uid if isinstance(uid, int) and not isinstance(uid, bool) else None


def _journal_user_id(journal: Any) -> Optional[int]:
    """Return the numeric author id on a Redmine journal object, or None."""
    user = getattr(journal, "user", None)
    if user is None:
        return None
    uid = user.get("id") if isinstance(user, dict) else getattr(user, "id", None)
    return uid if isinstance(uid, int) and not isinstance(uid, bool) else None


def _sent_value_matches(sent: Any, new_value: Any) -> bool:
    """Whether a journal detail's new_value is the value this write sent.

    Unsure means no: an own entry reported as new is harmless, while a
    colleague's entry taken for ours would be hidden.
    """
    if isinstance(sent, (list, tuple, set)):
        # A multi-value field writes one detail per value added or removed.
        return new_value is None or any(_sent_value_matches(v, new_value) for v in sent)
    if sent is None or sent == "":
        return new_value is None or new_value == ""
    if new_value is None:
        return False
    if isinstance(sent, bool):
        return str(new_value).lower() in (("1", "true") if sent else ("0", "false"))
    if hasattr(sent, "isoformat"):
        sent = sent.isoformat()
    if isinstance(sent, (int, float)) or isinstance(new_value, (int, float)):
        try:
            return float(sent) == float(new_value)
        except (TypeError, ValueError):
            return False
    return _normalized_newlines(str(sent)).strip() == (
        _normalized_newlines(str(new_value)).strip()
    )


def _journal_detail_matches_sent(
    detail: Any,
    sent_attr_values: Dict[str, Any],
    sent_cf_values: Dict[str, Any],
    sent_attachments: bool,
    sent_tags: bool,
) -> bool:
    """Whether one journal detail item records a value sent in this write."""
    if isinstance(detail, dict):
        prop = detail.get("property")
        name = detail.get("name")
        new_value = detail.get("new_value")
    else:
        prop = getattr(detail, "property", None)
        name = getattr(detail, "name", None)
        new_value = getattr(detail, "new_value", None)
    if prop == "attr":
        if not isinstance(name, str):
            return False
        if sent_tags and name in ("tag_list", "tags"):
            return True
        return name in sent_attr_values and _sent_value_matches(
            sent_attr_values[name], new_value
        )
    if prop == "cf":
        key = str(name) if name is not None else None
        return key in sent_cf_values and _sent_value_matches(
            sent_cf_values[key], new_value
        )
    if prop == "attachment":
        return sent_attachments
    return False


def _journal_matches_write(
    journal: Any,
    caller_user_id: Optional[int],
    norm_submitted: Optional[str],
    sent_attr_values: Dict[str, Any],
    sent_cf_values: Dict[str, Any],
    sent_attachments: bool,
    sent_tags: bool,
) -> bool:
    """Whether a post-write journal matches our own update call."""
    if caller_user_id is None or _journal_user_id(journal) != caller_user_id:
        return False
    raw_notes = getattr(journal, "notes", None)
    journal_notes = (
        _normalized_newlines(raw_notes).strip() if isinstance(raw_notes, str) else ""
    )
    if norm_submitted is not None:
        return journal_notes == norm_submitted
    if journal_notes:
        return False
    raw_details = getattr(journal, "details", None)
    if not raw_details:
        return False
    try:
        details = list(raw_details)
    except TypeError:
        return False
    if not details:
        return False
    return all(
        _journal_detail_matches_sent(
            detail, sent_attr_values, sent_cf_values, sent_attachments, sent_tags
        )
        for detail in details
    )


def _new_journals_after_update(
    issue: Any,
    last_seen_journal_id: Optional[int],
    submitted_notes: Any,
    did_write: bool,
    sent_fields: Optional[Dict[str, Any]] = None,
    caller_user_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Return journals above last_seen_journal_id, excluding our own write."""
    baseline = last_seen_journal_id if last_seen_journal_id is not None else 0
    added = sorted(
        (
            j
            for j in _included_resources(issue, "journals")
            if isinstance((j_id := getattr(j, "id", None)), int)
            and not isinstance(j_id, bool)
            and j_id > baseline
        ),
        key=lambda j: getattr(j, "id", 0),
    )
    if not added:
        return []

    own_id: Optional[int] = None
    norm_submitted = (
        _normalized_newlines(submitted_notes).strip()
        if isinstance(submitted_notes, str) and submitted_notes.strip()
        else None
    )
    if did_write:
        uid = caller_user_id if caller_user_id is not None else _current_user_id()
        sf = sent_fields or {}
        sent_attr_values = {k: v for k, v in sf.items() if k not in _NON_ATTR_SENT_KEYS}
        if "parent_issue_id" in sf:
            sent_attr_values["parent_id"] = sf["parent_issue_id"]
        raw_cfs = sf.get("custom_fields")
        sent_cf_values = (
            {
                str(cf["id"]): cf.get("value")
                for cf in raw_cfs
                if isinstance(cf, dict) and cf.get("id") is not None
            }
            if isinstance(raw_cfs, list)
            else {}
        )
        sent_attachments = bool(sf.get("uploads") or sf.get("deleted_attachment_ids"))
        sent_tags = "tag_list" in sf
        matches = [
            j
            for j in added
            if _journal_matches_write(
                j,
                uid,
                norm_submitted,
                sent_attr_values,
                sent_cf_values,
                sent_attachments,
                sent_tags,
            )
        ]
        # Two matching entries cannot be told apart (an identical write may
        # land before or after ours), so both are reported.
        if len(matches) == 1:
            own_id = matches[0].id

    added_ids = {j.id for j in added if j.id != own_id}
    if not added_ids:
        return []
    return sorted(
        (e for e in _journals_to_list(issue) if e.get("id") in added_ids),
        key=lambda entry: entry.get("id") or 0,
    )


def _augment_with_upload_result(result: Dict[str, Any], issue: Any) -> Dict[str, Any]:
    """Add attachment metadata + newest journal_id to an issue result dict."""
    result["attachments"] = _attachments_to_list(issue)
    result["journal_id"] = _newest_journal_id(issue)
    return result


def _issue_category_to_dict(category: Any) -> Dict[str, Any]:
    """Convert a python-redmine IssueCategory object to a serializable dict."""
    project = getattr(category, "project", None)
    assigned_to = getattr(category, "assigned_to", None)
    return {
        "id": getattr(category, "id", None),
        "name": getattr(category, "name", ""),
        "project": _named_ref(project),
        "assigned_to": _named_ref(assigned_to),
    }


def _journal_to_dict(
    journal: Any,
    include_private_flag: bool = True,
    include_journal_values: bool = False,
) -> Dict[str, Any]:
    """Convert a python-redmine IssueJournal to a serializable dict.

    Unlike `_journals_to_list`, this helper preserves empty-notes entries
    (since they can still carry field-change details) and optionally exposes
    the ``private_notes`` flag.
    """
    user = getattr(journal, "user", None)
    notes = getattr(journal, "notes", "") or ""
    entry: Dict[str, Any] = {
        "id": getattr(journal, "id", None),
        "user": (
            {"id": user.id, "name": getattr(user, "name", "")}
            if user is not None
            else None
        ),
        "notes": wrap_insecure_content(notes) if notes else "",
        # See ``_journals_to_list``: the digest is of the raw notes (#317).
        "notes_sha256": hashlib.sha256((notes or "").encode("utf-8")).hexdigest(),
        "created_on": _safe_isoformat(getattr(journal, "created_on", None)),
        "details": _journal_details_to_list(journal, include_journal_values),
    }
    if include_private_flag:
        entry["private_notes"] = bool(getattr(journal, "private_notes", False))
    return entry


@mcp.tool()
async def get_redmine_issue(
    issue_id: int,
    include_journals: bool = True,
    include_attachments: bool = True,
    include_custom_fields: bool = True,
    journal_limit: Annotated[Optional[int], Field(ge=1, le=1000)] = None,
    journal_offset: Annotated[int, Field(ge=0)] = 0,
    journal_order: Literal["asc", "desc"] = "asc",
    include_watchers: bool = False,
    include_relations: bool = False,
    include_children: bool = False,
    include_journal_values: bool = False,
    fields: Optional[List[str]] = None,
    include_allowed_statuses: bool = False,
    include_parent: bool = False,
) -> Dict[str, Any]:
    """Retrieve a specific Redmine issue by ID. Fetch issue details,
    view a ticket, show a bug report, get issue with comments,
    journals, attachments, or related metadata.

    Use this tool to pull a single issue with full context: comments
    (journals), attachments, custom fields, watchers, relations,
    subtasks/children, and (when ``REDMINE_AGILE_ENABLED=true``) agile
    metadata. For listing or filtering across multiple issues see
    ``list_redmine_issues``; for text search across issues see
    ``search_redmine_issues``.

    Args:
        issue_id: The ID of the issue to retrieve
        include_journals: Whether to include journals (comments) in the result.
            Defaults to ``True``. When ``True``, the result also carries
            ``newest_journal_id`` (or ``None`` if there are none); pass
            ``journal_limit=1, journal_order="desc"`` when only that id is
            needed.
        include_attachments: Whether to include attachments metadata in the
            result. Defaults to ``True``.
        include_custom_fields: Whether to include custom fields in the
            result. Defaults to ``True``.
        journal_limit: Maximum number of journals to return. When set,
            enables journal pagination and adds ``journal_pagination``
            metadata to the response.
        journal_offset: Number of journals to skip, counted from whichever
            end ``journal_order`` selects (used with ``journal_limit``).
            Defaults to ``0``.
        journal_order: ``"asc"`` (default, oldest first) or ``"desc"``
            (newest first). Journals are sorted by id before either is
            applied, so the order does not depend on the "display comments
            in reverse chronological order" setting of the account behind
            the API key. **``"desc"`` is what answers "the last few
            comments"**: with ``"asc"``, a ``journal_limit`` returns the
            oldest ones, and reaching the newest needs ``journal_offset =
            total - journal_limit``, which means fetching everything first
            to learn ``total``.
        include_watchers: Whether to include the issue's watchers, returned
            under ``watchers`` as ``[{"id", "name"}, ...]``. Defaults to
            ``False``.
        include_relations: Whether to include the issue's relations, returned
            under ``relations`` as ``[{"id", "issue_id", "issue_to_id",
            "relation_type", "delay"}, ...]``. Defaults to ``False``.
        include_children: Whether to include the issue's direct children,
            returned under ``children`` as ``[{"id", "subject", "tracker"},
            ...]``. Defaults to ``False``.
        fields: Narrow the issue's own keys, with the same meaning
            ``list_redmine_issues`` gives it: ``None``, ``["*"]`` or
            ``["all"]`` return everything, and a name the serializer does
            not know is skipped rather than refused. Naming
            ``custom_fields`` or ``relations`` implies the matching flag.
            Naming ``parent`` does not imply ``include_parent``: it returns
            the parent's id only.
            **This does not reach the journals, attachments or custom
            fields**, whose ``include_*`` switches stay independent and all
            three default to ``True`` -- so ``fields=["id", "status"]`` on
            its own still returns every journal, attachment and custom
            field. A genuinely cheap read is ``fields=[...]`` together with
            ``include_journals=False``, ``include_attachments=False`` and
            ``include_custom_fields=False``. ``description_sha256`` is
            returned either way, since it is what lets a caller patch the
            description without reading it.
        include_journal_values: Return the before/after text of field
            changes in full instead of by length. Defaults to ``False``,
            because Redmine journals a description edit with both the old
            and the new text: a ticket edited repeatedly carries several
            copies of its description in its change log, and that is
            usually the bulk of the response. A detail whose value was
            left out carries ``old_value_length`` / ``new_value_length``
            and ``elided: True``; the current values are on the issue
            itself. Set this only when the *previous* text is the thing
            being asked for.
        include_allowed_statuses: Whether to include the statuses the
            workflow lets the current user set on this issue, returned
            under ``allowed_statuses`` as ``[{"id", "name", "is_closed"},
            ...]``. Read it before changing ``status_id``. The issue's
            current status is normally in the list. An empty list means
            the workflow allows none; ``None`` means Redmine did not
            report them (before 5.0). It reflects the workflow only: the
            update still needs permission to edit the issue. Defaults to
            ``False``.
        include_parent: Whether to return ``parent`` as ``{"id", "subject",
            "tracker"}`` instead of the id only. ``subject`` and ``tracker``
            are ``None`` when Redmine does not return the parent, usually
            because the caller may not see it. If the lookup fails they are
            ``None`` too and ``parent`` carries an ``error``. Costs one extra
            request when the issue has a parent. Defaults to ``False``.

    Returns:
        A dictionary containing issue details, including the standard fields
        ``category``, ``fixed_version`` (target version), ``parent``,
        ``start_date``, ``due_date``, ``done_ratio``, ``estimated_hours``,
        ``spent_hours``, ``total_estimated_hours``, ``total_spent_hours``,
        ``is_private`` and ``closed_on`` (each ``None`` when
        not set on the issue). If ``include_journals`` is ``True``
        and the issue has journals, they will be returned under the ``"journals"``
        key. If ``include_attachments`` is ``True`` and attachments exist they
        will be returned under the ``"attachments"`` key. On failure a dictionary
        with an ``"error"`` key is returned.
        When ``REDMINE_AGILE_ENABLED=true``, the result also includes
        ``story_points``, ``agile_sprint_id``, and ``agile_position``
        fetched from the RedmineUP Agile plugin endpoint (omitted
        silently on any failure).
        When ``REDMINE_TAGS_ENABLED=true``, the result also includes a
        ``tags`` array (``[{"id", "name"}, ...]``) from the AlphaNodes
        additional_tags plugin. It is empty when the issue has no tags or
        the caller lacks the ``view_issue_tags`` permission.
    """

    # Ensure cleanup task is started (lazy initialization)
    await _ensure_cleanup_started()

    def _run():
        try:
            # python-redmine is synchronous, so this whole block runs in a
            # worker thread via in_thread() rather than on the event loop.

            # Naming `custom_fields` or `relations` in `fields` implies the
            # matching flag, as it does in `list_redmine_issues` (#319).
            # `want_relations` is decided here, above the include list,
            # rather than at the serializer: relations only reach us when
            # `include=relations` is on the request, so building the list
            # from `include_relations` alone told the serializer to emit a
            # key Redmine had never been asked to fill.
            selected = fields if isinstance(fields, (list, tuple)) else []
            want_custom_fields = include_custom_fields or "custom_fields" in selected
            want_relations = include_relations or "relations" in selected

            includes = []
            if include_journals:
                includes.append("journals")
            if include_attachments:
                includes.append("attachments")
            if include_watchers:
                includes.append("watchers")
            if want_relations:
                includes.append("relations")
            if include_children:
                includes.append("children")
            if include_allowed_statuses:
                includes.append("allowed_statuses")

            client = _get_redmine_client()
            if includes:
                issue = client.issue.get(issue_id, include=",".join(includes))
            else:
                issue = client.issue.get(issue_id)

            # Same field selection `list_redmine_issues` has, through the
            # same helper, so the two read tools narrow identically: `None`,
            # `["*"]` and `["all"]` mean everything, and a name the
            # serializer does not know is skipped rather than refused.
            result = _issue_to_dict_selective(
                issue,
                fields,
                include_custom_fields=want_custom_fields,
                include_relations=want_relations,
            )
            # The digest is of the *raw* description, not of what sits in
            # ``description`` above it: ``wrap_insecure_content`` adds boundary
            # tags with a fresh random id on every call, so a caller hashing
            # what it read could never match the stored text. Echo this back as
            # ``description_expected_sha256`` to patch safely (#314).
            result["description_sha256"] = hashlib.sha256(
                (getattr(issue, "description", "") or "").encode("utf-8")
            ).hexdigest()
            if include_journals:
                result["newest_journal_id"] = _newest_journal_id(issue)
                all_journals = _journals_to_list(issue, include_journal_values)

                # Sort rather than trust what Redmine sent. IssuesController
                # reverses the journals for an API user who has "display
                # comments in reverse chronological order" set, so the order
                # -- and with it which journals a `journal_limit` returns --
                # depends on the account behind the key. Journal ids are
                # assigned in creation order, so sorting by id makes `asc`
                # and `desc` mean the same thing for everyone (#318).
                all_journals.sort(key=lambda entry: entry.get("id") or 0)
                if journal_order == "desc":
                    all_journals.reverse()

                if journal_limit is not None:
                    total = len(all_journals)
                    offset = journal_offset
                    paginated = all_journals[offset : offset + journal_limit]
                    result["journals"] = paginated
                    result["journal_pagination"] = {
                        "total": total,
                        "offset": offset,
                        "limit": journal_limit,
                        "count": len(paginated),
                        "has_more": (offset + journal_limit) < total,
                        # Which end `offset` counts from.
                        "order": journal_order,
                    }
                else:
                    result["journals"] = all_journals
            if include_attachments:
                result["attachments"] = _attachments_to_list(issue)

            # Watchers, relations and children from the include= payload,
            # never the attribute -- see _included_list and
            # _included_resources.
            if include_watchers:
                result["watchers"] = [
                    _named_ref(w) for w in _included_list(issue, "watchers")
                ]
            if want_relations:
                result["relations"] = _issue_relations_to_list(issue)
            if include_children:
                result["children"] = [
                    {
                        "id": c.get("id"),
                        "subject": c.get("subject", ""),
                        "tracker": _named_ref(c.get("tracker")),
                    }
                    for c in _included_list(issue, "children")
                ]
            if include_parent:
                _add_parent_details(client, [issue], [result])
            if include_allowed_statuses:
                # Not _included_list: it reports a missing key as empty, and
                # here empty is an answer ("no status is allowed") while a
                # missing key means a Redmine older than the include.
                statuses = issue.raw().get("allowed_statuses")
                result["allowed_statuses"] = (
                    [
                        {
                            "id": s.get("id"),
                            "name": s.get("name"),
                            "is_closed": s.get("is_closed"),
                        }
                        for s in statuses
                    ]
                    if isinstance(statuses, list)
                    else None
                )

            if _is_tags_enabled():
                result["tags"] = _issue_tags_to_list(issue)

            result = _augment_with_agile_data(issue_id, result)

            return result
        except Exception as e:
            return _handle_redmine_error(
                e,
                f"fetching issue {issue_id}",
                {"resource_type": "issue", "resource_id": issue_id},
            )

    return await in_thread(_run)


@mcp.tool()
async def list_redmine_issues(
    project_id: Optional[Union[int, str]] = None,
    status_id: Optional[Union[int, Literal["open", "closed", "*"]]] = None,
    tracker_id: Optional[int] = None,
    assigned_to_id: Optional[Union[int, Literal["me"]]] = None,
    priority_id: Optional[int] = None,
    fixed_version_id: Optional[int] = None,
    sort: Optional[str] = None,
    limit: Annotated[int, Field(ge=1, le=1000)] = 25,
    offset: Annotated[int, Field(ge=0)] = 0,
    include_pagination_info: bool = False,
    include_custom_fields: bool = False,
    include_relations: bool = False,
    fields: Optional[List[str]] = None,
    filters: Optional[Dict[str, Any]] = None,
    include_helpdesk_ticket: bool = False,
    include_parent: bool = False,
) -> Union[List[Dict[str, Any]], Dict[str, Any]]:
    """List Redmine issues with flexible filtering and pagination support.

    A general-purpose tool for listing issues from Redmine. Supports
    filtering by project, status, assignee, tracker, priority, and any
    other Redmine issue filter. Use this to list all issues in a project,
    find unassigned issues, or apply any combination of filters.

    A call with no filter returns the open issues of every project the caller
    can see, 25 per call, each with its full description. Scope a read with
    ``project_id`` or another filter, and pass ``fields`` when descriptions
    are not needed.

    Args:
        project_id: Filter by project (ID or string identifier). Omitted,
            the read spans every project the caller can see.
        status_id: Filter by status. Accepts a numeric status ID, or one
            of the Redmine sentinel strings: ``"open"`` (all open
            statuses, the API default when no filter is given),
            ``"closed"`` (all closed statuses), or ``"*"`` (all
            statuses, including closed). Use ``list_redmine_issue_statuses``
            to discover specific numeric IDs.
        tracker_id: Filter by tracker ID.
        assigned_to_id: Filter by assignee. Accepts a numeric user ID or
            the literal string ``"me"`` (retrieves issues assigned to the
            currently authenticated user — i.e. the owner of the
            configured ``REDMINE_API_KEY``, which may be a shared or robot
            account rather than the human operator). Call
            ``get_mcp_server_info`` first to confirm who ``"me"`` resolves
            to when results are unexpectedly empty. Arbitrary strings are
            rejected at the FastMCP boundary, so an operator form such as
            unassigned goes through ``filters`` instead: see ``filters`` below.
        priority_id: Filter by priority ID.
        fixed_version_id: Filter by target version/milestone ID.
        sort: Sort order (e.g., "updated_on:desc").
        limit: Maximum number of issues to return (default: 25, max: 1000).
            Above 100 the request is paged in chunks of 100, costing one
            request per chunk *asked for* rather than per chunk returned:
            a ten-issue project read at ``limit=1000`` costs ten requests
            to return ten rows. Ask for a number you want, not a large one
            meaning "all".
        offset: Number of issues to skip for pagination (default: 0).
        include_pagination_info: Return structured response with pagination
            metadata (default: False).
        include_custom_fields: Add ``custom_fields`` to each issue
            (default: False). Costs no extra request; opt-in only to keep the
            default response small.
        include_relations: Add ``relations`` to each issue (default: False).
            Costs no extra request -- a whole page of issues is one call.
            ``issue_to_id`` may name an issue the caller cannot read, so do
            not classify or count relation edges by their target from this
            output alone.
        fields: List of field names to include in results (default: all).
            Available: id, subject, description, project, status, priority,
            tracker, author, assigned_to, category, fixed_version, parent,
            start_date, due_date, done_ratio, estimated_hours, spent_hours,
            total_estimated_hours, total_spent_hours, is_private, closed_on,
            created_on, updated_on, custom_fields, relations,
            helpdesk_ticket, unmapped_fields. Naming ``custom_fields``,
            ``relations`` or ``helpdesk_ticket`` here has the same effect as the
            matching flag, including asking Redmine for the data. ``["*"]`` or
            ``["all"]``, on their own, select every field except those three,
            which need their flag -- naming one alongside ``["*"]`` narrows the
            result to just it. Naming ``parent`` does not imply
            ``include_parent``: it returns the parent's id only.
        filters: Redmine query filters, for what this signature does not name
            -- ``{"cf_42": "value"}`` for a custom field above all -- and for
            forms the named parameters above cannot express. It is merged
            *after* them, so a key here overrides the parameter of the same
            name. An operator rides inside the value as a prefix, and
            alternatives join with ``|``: ``{"tracker_id": "56|57"}`` is either
            tracker, ``{"assigned_to_id": "!*"}`` is unassigned, ``"*"`` is
            assigned to anyone, and ``{"priority_id": "!4"}`` is "not 4". An
            operator the filter's type does not accept is read as a literal
            value rather than erroring. A filter Redmine cannot read is not an
            error either -- it answers 200 with the collection unnarrowed -- so
            check the result against what was asked for. A ``cf_<id>`` must be
            an *issue* custom field, visible to the caller, with "Used as a
            filter" on; without that flag the key is discarded silently and the
            response is a plausible superset.
            Accepted keys are the filters ``IssueQuery`` registers, plus those
            ``cf_<id>`` spellings and ``query_id`` (a saved query's id, from
            ``list_redmine_queries``), plus ``tags`` when
            ``REDMINE_TAGS_ENABLED=true`` (``{"tags": "Backend|Urgent"}`` is
            either tag, ``"!*"`` is untagged), plus the Helpdesk filters when
            ``REDMINE_HELPDESK_TICKETS_ENABLED=true``: ``contact_company``
            (``"Acme"`` exact, ``"~Acme"`` contains), ``helpdesk_contact``
            (contact id), ``ticket_source``, ``vote``, and ``ticket_reaction_time``,
            ``ticket_first_response_time`` and ``ticket_resolve_time`` in
            minutes (``">=60"``). They need a ``project_id`` and leave out
            its subprojects. A Helpdesk filter Redmine would ignore is an
            error, at the cost of one or two extra requests per Helpdesk
            filter. Any other key is refused,
            naming what it objected to. Each value is one scalar -- a string,
            number, date or datetime, never a list, a dict, ``None`` or a
            ``bool`` (write a yes/no filter as ``"1"``); ``include`` is the
            exception, taking a list. ``limit`` and ``offset`` may be passed
            here too -- some clients wrap every parameter into ``filters`` --
            and are moved onto the named parameters so their bounds apply,
            rather than overriding them.
        include_helpdesk_ticket: Add ``helpdesk_ticket`` to each issue
            (default: False): the customer ``contact``, ``source``, ``vote``,
            dates, and ``reaction_time``, ``first_response_time`` and
            ``resolve_time`` in seconds, null until the plugin computes them.
            It is null for an issue that is not a ticket, and an ``error`` for
            every issue of a project where the caller may not read tickets.
            Needs ``REDMINE_HELPDESK_TICKETS_ENABLED=true``. Costs one request
            per 100 issues plus one per project among them.
        include_parent: Return each issue's ``parent`` as ``{"id", "subject",
            "tracker"}`` instead of the id only (default: False). ``subject``
            and ``tracker`` are null when Redmine does not return the parent,
            usually because the caller may not see it. If the lookup fails they
            are null too and that ``parent`` carries an ``error``; the issues
            are still returned. Costs one request per 100 distinct parents that
            are not already in the result, so none if no issue has a parent.

    Returns:
        List[Dict] (default) or Dict with 'issues' and 'pagination' keys.
        Issues are limited to prevent token overflow (25,000 token MCP limit).

    Examples:
        >>> await list_redmine_issues(project_id=1)
        [{"id": 1, "subject": "Issue 1", ...}, ...]

        >>> await list_redmine_issues(project_id="my-project", status_id=1)
        [{"id": 2, "subject": "Open issue", ...}, ...]

        >>> await list_redmine_issues(
        ...     project_id=1, limit=25, offset=50, include_pagination_info=True
        ... )
        {
            "issues": [...],
            "pagination": {"total": 150, "has_next": True, "next_offset": 75, ...}
        }

        >>> await list_redmine_issues(
        ...     project_id=1, fields=["id", "subject", "status"]
        ... )
        [{"id": 1, "subject": "Bug fix", "status": {...}}, ...]

        >>> await list_redmine_issues(
        ...     project_id=1,
        ...     fields=["id", "custom_fields", "relations"],
        ...     include_relations=True,
        ... )
        [{"id": 1, "custom_fields": [...], "relations": [...]}, ...]

    Performance:
        - Memory efficient: Uses server-side pagination
        - Further reduce tokens: Use fields parameter for minimal data transfer
        - Time efficient: Typically <500ms for limit=25
    """

    # Before anything else, and before the cleanup task: a refused call should
    # cost nothing, and `filters` reaches python-redmine's decode branches, so
    # this is the gate rather than a tidiness check.
    filters_error = _reject_issue_filters(filters)
    if filters_error:
        return {"error": filters_error}
    helpdesk_filters = helpdesk_filters_in(filters or {})
    if helpdesk_filters:
        # ``filters`` overrides the named parameter.
        scope = filters.get("project_id", project_id)
        if scope is None or not str(scope).strip():
            return {
                "error": (
                    f"filters['{helpdesk_filters[0]}'] needs a project_id: across "
                    "projects, Redmine also matches tickets in projects where you "
                    "may not read tickets."
                )
            }
    want_helpdesk_ticket = wants_helpdesk_ticket(include_helpdesk_ticket, fields)
    if want_helpdesk_ticket and not _is_helpdesk_tickets_enabled():
        return dict(_HELPDESK_TICKETS_DISABLED_ERROR)

    # Ensure cleanup task is started (lazy initialization)
    await _ensure_cleanup_started()

    def _run():
        nonlocal filters, limit, offset
        try:
            # A client that wraps every parameter into `filters` puts the
            # window there. Move it onto the named parameters before the merge,
            # so the validation below applies to it: the merged dict is spread
            # last, so a `limit` left in it would win over the capped value.
            if isinstance(filters, dict):
                for _key in _ISSUE_WINDOW_KEYS:
                    if _key not in filters:
                        continue
                    if _key == "limit":
                        limit = filters.pop(_key)
                    else:
                        offset = filters.pop(_key)

            # Build Redmine API filter dict from explicit parameters
            redmine_api_filters: Dict[str, Any] = {}
            if project_id is not None:
                redmine_api_filters["project_id"] = project_id
            if status_id is not None:
                redmine_api_filters["status_id"] = status_id
            if tracker_id is not None:
                redmine_api_filters["tracker_id"] = tracker_id
            if assigned_to_id is not None:
                redmine_api_filters["assigned_to_id"] = assigned_to_id
            if priority_id is not None:
                redmine_api_filters["priority_id"] = priority_id
            if fixed_version_id is not None:
                redmine_api_filters["fixed_version_id"] = fixed_version_id
            if sort is not None:
                redmine_api_filters["sort"] = sort
            # Merge additional arbitrary Redmine filters if provided
            if filters:
                redmine_api_filters.update(filters)

            # A registered extension's filter can need a companion parameter
            # to be honoured at all -- Easy Redmine's set_filter=1 is what
            # engages its query engine. Merged only when that filter is in
            # this call, and never over a value the caller set, so a request
            # naming none of them goes out exactly as it does today.
            for name, params in extension_issue_query_filters().items():
                if name not in redmine_api_filters:
                    continue
                for key, value in params.items():
                    redmine_api_filters.setdefault(key, value)

            # Naming either in `fields` implies the flag, so a caller does not
            # have to set both and get an empty key for their trouble.
            selected = fields if isinstance(fields, (list, tuple)) else []
            want_custom_fields = include_custom_fields or "custom_fields" in selected
            want_relations = include_relations or "relations" in selected

            if want_relations:
                # Relations need an explicit include; custom field values come
                # back unconditionally. Normalized first because python-redmine
                # accepts `include` as a list too, and stringifying one would
                # put a Python repr on the wire and lose the caller's includes.
                parts = _normalize_csv_list(redmine_api_filters.get("include"))
                if "relations" not in parts:
                    parts.append("relations")
                redmine_api_filters["include"] = ",".join(parts)

            filters = redmine_api_filters

            # Log request for monitoring
            filter_keys = list(filters.keys()) if filters else []
            logging.info(
                "Pagination request: limit=%s, offset=%s, filters=%s",
                limit,
                offset,
                filter_keys,
            )

            # Validate and sanitize parameters
            if limit is not None:
                if not isinstance(limit, int):
                    try:
                        limit = int(limit)
                    except (ValueError, TypeError):
                        logging.warning(
                            f"Invalid limit type {type(limit)}, using default 25"
                        )
                        limit = 25

                if limit <= 0:
                    logging.debug(f"Limit {limit} <= 0, returning empty result")
                    empty_result = []
                    if include_pagination_info:
                        empty_result = {
                            "issues": [],
                            "pagination": {
                                "total": 0,
                                "limit": limit,
                                "offset": offset,
                                "count": 0,
                                "has_next": False,
                                "has_previous": False,
                                "next_offset": None,
                                "previous_offset": None,
                            },
                        }
                    return empty_result

                # Cap at reasonable maximum
                original_limit = limit
                limit = min(limit, 1000)
                if original_limit > limit:
                    logging.warning(
                        "Limit %s exceeds maximum 1000, capped to %s",
                        original_limit,
                        limit,
                    )

            # Validate offset
            if not isinstance(offset, int) or offset < 0:
                logging.warning(f"Invalid offset {offset}, reset to 0")
                offset = 0

            if limit is None:
                limit = 25

            # One client for the whole call: in the per-user modes each new one
            # opens its own connection.
            client = _get_redmine_client()
            filters, ignored = _apply_helpdesk_filters(client, filters)
            if ignored:
                return {
                    "error": (
                        f"Redmine ignored the '{ignored}' filter, so the result "
                        "would have been every issue. It applies only with the "
                        "RedmineUP Helpdesk plugin installed, the Helpdesk module "
                        "enabled on the project, and the view_helpdesk_tickets "
                        "permission there (under OAuth, also granted to the token)."
                    )
                }

            # Use python-redmine ResourceSet native pagination
            # Server-side filtering more efficient than client-side.
            # The limit is passed through whole: python-redmine pages a
            # limit above 100 itself, in chunks of 100, so capping the
            # request here would silently truncate the rows while the
            # pagination envelope reported the window actually asked for.
            redmine_filters = {
                "offset": offset,
                "limit": limit,
                **filters,
            }

            # Get paginated issues from Redmine
            logging.debug(f"Calling issue.filter with: {redmine_filters}")
            issues = client.issue.filter(**redmine_filters)

            # Convert ResourceSet to list (triggers server-side pagination)
            issues_list = list(issues)
            logging.debug(
                "Retrieved %s issues with offset=%s, limit=%s",
                len(issues_list),
                offset,
                limit,
            )

            # Convert to dictionaries with optional field selection
            result_issues = [
                _issue_to_dict_selective(
                    issue,
                    fields,
                    include_custom_fields=want_custom_fields,
                    include_relations=want_relations,
                )
                for issue in issues_list
            ]

            if want_helpdesk_ticket and issues_list:
                error = add_helpdesk_tickets(client, issues_list, result_issues)
                if error:
                    return error

            if include_parent:
                _add_parent_details(client, issues_list, result_issues)

            # Handle metadata response format
            if include_pagination_info:
                # The total rides the response the rows already came from:
                # python-redmine reads ``total_count`` off the first page's
                # envelope, and iterating the set above is what populated
                # it. A response carrying no usable number (raised, or not
                # an int) reports ``null`` rather than an estimate.
                total_count = None
                try:
                    total_count = _payload_int(issues.total_count, minimum=0)
                except Exception as e:
                    logging.debug(f"No total_count on the response: {e}")

                pagination_info = _pagination_info(
                    limit=limit,
                    offset=offset,
                    count=len(result_issues),
                    total=total_count,
                )

                result = {"issues": result_issues, "pagination": pagination_info}

                logging.info(
                    f"Returning paginated response: {len(result_issues)} issues, "
                    f"total={total_count}"
                )
                return result

            # Log success and return simple list
            logging.info(f"Successfully retrieved {len(result_issues)} issues")
            return result_issues

        except Exception as e:
            return _handle_redmine_error(e, "listing issues")

    return await in_thread(_run)


@mcp.tool()
@offloaded
def search_redmine_issues(
    query: str,
    limit: Annotated[int, Field(ge=1, le=1000)] = 25,
    offset: Annotated[int, Field(ge=0)] = 0,
    include_pagination_info: bool = False,
    fields: Optional[List[str]] = None,
    scope: Optional[str] = None,
    open_issues: bool = False,
    options: Optional[Dict[str, Any]] = None,
) -> Union[List[Dict[str, Any]], Dict[str, Any]]:
    """Search Redmine issues matching a query string with pagination support.

    Performs text search across issues using the Redmine Search API
    (/search.json), then transparently hydrates the matching ids via
    /issues.json so structured fields (subject, status, priority, project,
    assigned_to, author, timestamps) are populated in the response. The
    follow-up fetch is skipped when ``fields`` only requests id and/or
    description, which /search.json can serve on its own.

    Supports server-side pagination to prevent MCP token overflow.

    Args:
        query: Text to search for in issues.
        limit: Maximum number of issues to return (default: 25, max: 1000).
        offset: Number of issues to skip for pagination (default: 0).
        include_pagination_info: Return structured response with pagination
            metadata (default: False).
        fields: List of field names to include in results (default: all).
            Available: id, subject, description, project, status, priority,
            tracker, author, assigned_to, created_on, updated_on,
            custom_fields. Naming ``custom_fields`` hydrates the results
            through the issues endpoint, which renders the values. There is
            no ``relations``: this tool never asks for that include, so the
            key could only ever come back empty.
        scope: Search scope. Values: "all", "my_project", "subprojects".
        open_issues: Search only open issues (default: False).
        options: Additional Redmine Search API parameters as a dict.

    Returns:
        List[Dict] (default) or Dict with 'issues' and 'pagination' keys.
        Issues are limited to prevent token overflow (25,000 token MCP limit).

    Examples:
        >>> await search_redmine_issues("bug fix")
        [{"id": 1, "subject": "Bug in login", ...}, ...]

        >>> await search_redmine_issues(
        ...     "performance", limit=10, offset=0, include_pagination_info=True
        ... )
        {
            "issues": [...],
            "pagination": {"total": None, "limit": 10, "has_next": True, ...}
        }

        >>> await search_redmine_issues("urgent", fields=["id", "subject", "status"])
        [{"id": 1, "subject": "Critical bug", "status": {...}}, ...]

        >>> await search_redmine_issues("bug", scope="my_project", open_issues=True)
        [{"id": 1, "subject": "Open bug in my project", ...}, ...]

    Note:
        The Redmine Search API does not provide total_count, so the
        pagination metadata reports ``total: null`` ("not reported") and
        ``has_next`` falls back to the full-page inference: true whenever
        the page came back full, which is only ever optimistic and costs
        one wasted request at worst.

        Search API Limitations: The Search API supports text search with
        scope and open_issues filters only. For advanced filtering by
        project_id, status_id, priority_id, etc., use list_redmine_issues()
        instead, which uses the Issues API with full filter support.

    Performance:
        - Memory efficient: Uses server-side pagination
        - Further reduce tokens: Use fields parameter for minimal data transfer
    """

    try:
        # Build search options dict from explicit parameters
        search_options: Dict[str, Any] = {}
        if scope is not None:
            search_options["scope"] = scope
        if open_issues:
            search_options["open_issues"] = open_issues
        # Merge additional arbitrary search options if provided
        if options:
            search_options.update(options)
        options = search_options

        # Log request for monitoring
        option_keys = list(options.keys()) if options else []
        logging.info(
            f"Search request: query='{query}', limit={limit}, "
            f"offset={offset}, options={option_keys}"
        )

        # Validate and sanitize limit parameter
        if limit is not None:
            if not isinstance(limit, int):
                try:
                    limit = int(limit)
                except (ValueError, TypeError):
                    logging.warning(
                        f"Invalid limit type {type(limit)}, using default 25"
                    )
                    limit = 25

            if limit <= 0:
                logging.debug(f"Limit {limit} <= 0, returning empty result")
                empty_result = []
                if include_pagination_info:
                    empty_result = {
                        "issues": [],
                        "pagination": {
                            "total": None,
                            "limit": limit,
                            "offset": offset,
                            "count": 0,
                            "has_next": False,
                            "has_previous": False,
                            "next_offset": None,
                            "previous_offset": None,
                        },
                    }
                return empty_result

            # Cap at reasonable maximum
            original_limit = limit
            limit = min(limit, 1000)
            if original_limit > limit:
                logging.warning(
                    f"Limit {original_limit} exceeds maximum 1000, "
                    f"capped to {limit}"
                )

        # Validate offset
        if not isinstance(offset, int) or offset < 0:
            logging.warning(f"Invalid offset {offset}, reset to 0")
            offset = 0

        if limit is None:
            limit = 25

        # Pass offset and limit to Redmine Search API
        search_params = {"offset": offset, "limit": limit, **options}

        # Perform search with pagination
        logging.debug(
            f"Calling _get_redmine_client().issue.search with: {search_params}"
        )
        results = _get_redmine_client().issue.search(query, **search_params)

        if results is None:
            results = []

        # Convert results to list
        issues_list = list(results)
        logging.debug(
            f"Retrieved {len(issues_list)} issues with "
            f"offset={offset}, limit={limit}"
        )

        # /search.json returns only id and description. Re-fetch via
        # /issues.json so structured fields (subject, status, priority,
        # project, assigned_to, author, timestamps) are populated.
        if _search_needs_hydration(fields):
            issues_list = _hydrate_search_results(issues_list)
            logging.debug(
                f"Hydrated {len(issues_list)} search results via /issues.json"
            )
        else:
            issues_list = [_SparseSearchRow(issue) for issue in issues_list]

        # Convert to dictionaries with optional field selection
        result_issues = [
            _issue_to_dict_selective(issue, fields) for issue in issues_list
        ]

        # Handle metadata response format
        if include_pagination_info:
            # The Search API reports no total_count, so ``total`` is null
            # ("not reported") and ``has_next`` falls back to the shared
            # helper's full-page inference.
            pagination_info = _pagination_info(
                limit=limit,
                offset=offset,
                count=len(result_issues),
                total=None,
            )

            result = {"issues": result_issues, "pagination": pagination_info}

            logging.info(
                f"Returning paginated search response: " f"{len(result_issues)} issues"
            )
            return result

        # Log success and return simple list
        logging.info(f"Successfully searched and retrieved {len(result_issues)} issues")
        return result_issues

    except Exception as e:
        return _handle_redmine_error(e, f"searching issues with query '{query}'")


@mcp.tool()
async def create_redmine_issue(
    project_id: int,
    subject: str,
    description: str = "",
    fields: Optional[Union[Dict[str, Any], str]] = None,
    extra_fields: Optional[Union[Dict[str, Any], str]] = None,
    uploads: Optional[List[Dict[str, Any]]] = None,
    description_upload_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a new issue in Redmine. Open a ticket, file a bug,
    submit a feature request, log a support case, or report a task.

    Use this tool to create a single issue with a subject and optional
    description, plus any standard or custom fields (``tracker_id``,
    ``status_id``, ``priority_id``, ``assigned_to_id``,
    ``fixed_version_id``, ``parent_issue_id``, ``start_date``,
    ``due_date``, custom field values, etc.). For duplicating an
    existing issue see ``copy_issue``; for editing an existing issue
    see ``update_redmine_issue``.

    Compatibility notes:
    - Supports serialized ``fields`` payload (JSON object string)
    - Supports optional ``extra_fields`` payload as object/JSON string
    - Retries once with auto-filled required custom fields if Redmine reports
      relevant validation errors on required custom fields (e.g. blank/invalid)
      and
      ``REDMINE_AUTOFILL_REQUIRED_CUSTOM_FIELDS=true``.
    - When ``REDMINE_TAGS_ENABLED=true``, a ``tag_list`` key in ``fields``
      (list of names or comma-separated string) sets AlphaNodes
      additional_tags tags on the new issue. Requires the
      ``create_issue_tags``/``edit_issue_tags`` permission; silently ignored
      when the feature is disabled (default).
    - A custom field goes in ``fields`` by name (``{"Department": "Sales"}``)
      or by id as ``cf_<id>`` (``{"cf_2": "Sales"}``), the ids being those
      ``list_project_issue_custom_fields`` returns. Either form is checked
      against the project's fields first, and nothing is written when it
      fails: an id the project does not enable is refused, and so is a name
      that matches no field and has spaces or capitals or is within a typo
      of a field name. The refusal names the project's fields.
    - Any other snake_case ``fields`` key is sent as a top-level attribute,
      which Redmine ignores without an error if it does not know it. Such
      keys are listed in ``unverified_fields``, omitted when there are none.

    Args:
        project_id: Project the issue belongs to (numeric ID).
        subject: The issue's title.
        description: The issue's description. Optional. Mutually exclusive
            with ``description_upload_id``.
        description_upload_id: Take the whole description from a file staged
            with ``create_upload_ticket``, decoded as UTF-8, instead of
            writing it out here. Available when ``create_upload_ticket`` is
            listed, and then the way to open an issue with a long
            description. At creation the text is new by definition, and a
            long one written into this argument is produced a token at a
            time with nothing to check it against -- the same failure
            ``content_base64`` has for attachments. The staged file travels
            from disk to this server in one request. No checksum goes with
            it: there is no prior text to guard, and the bytes never passed
            through the conversation. Mutually exclusive with
            ``description``.
        fields: Standard and custom fields, as an object or a JSON object
            string. A custom field is keyed by its name or by ``cf_<id>``.
            Attachments do not go here -- see ``uploads``.
        extra_fields: Further fields, merged into ``fields``. Object or JSON
            object string.
        uploads: Files to attach to the new issue. Maximum 10 items, 50 MiB
            each. Every item carries exactly one content source:

            - ``upload_id``: a file already staged with
              ``create_upload_ticket``, when ``create_upload_ticket`` is
              listed: then it is the way to send a file that lives on the
              caller's own machine. The caller POSTs the bytes to the
              ticket's ``upload_url`` in one request, so they travel from
              disk to this server directly and are never written into a
              tool argument. Without it, a server running on the caller's
              machine reads the file through ``file_path``.
            - ``source_url``: an HTTP(S) URL this server downloads from.
              Preferred whenever the file is already reachable at one,
              since it spares the caller the bytes entirely.
            - ``content_base64``: the file's bytes, base64-encoded. For
              content the caller **generated** and that is small -- a short
              CSV, an SVG, a note. Not for a file on disk: there is no way
              to pipe a file into a tool argument, so this payload is
              written out character by character by the model, and a long
              one does not reliably survive that. Pass ``sha256`` with it.
            - ``file_path``: a path read on **this server's own**
              filesystem, inside ``ATTACHMENTS_DIR`` or a directory listed
              in ``REDMINE_MCP_UPLOAD_FILE_ROOTS``. It reaches the caller's
              own files only where the server runs on the caller's machine;
              against a server on a different host a caller-side path
              cannot be read, whatever the roots are set to.
            - ``filename``: the name the attachment gets. Required with
              ``content_base64``; derived from the URL or
              ``Content-Disposition`` for ``source_url``, from the basename
              for ``file_path``, and from the ticket for ``upload_id``.
            - ``sha256`` and ``size_bytes``: optional integrity claims,
              checked after the content is resolved and before anything
              reaches Redmine. Worth passing with ``content_base64``, where
              a mangled payload would otherwise be attached silently.
            - ``content_type`` and ``description``: optional, per item.
    """

    if _is_read_only_mode():
        return dict(_READ_ONLY_ERROR)

    try:
        issue_fields = _parse_create_issue_fields(fields)
    except ValueError as e:
        return {"error": str(e)}

    try:
        parsed_extra_fields = _parse_optional_object_payload(
            extra_fields, "extra_fields"
        )
    except ValueError as e:
        return {"error": str(e)}

    if parsed_extra_fields:
        issue_fields.update(parsed_extra_fields)

    # A description in the payload would be dropped for the default of the
    # parameter below, and the issue would be created empty with nothing said
    # about it (#333). update_redmine_issue has no such parameter and takes the
    # description in its fields, so carrying that habit over here is easy to do.
    # Refused the way a misplaced "uploads" is, rather than silently discarded.
    #
    # Truthiness rather than "was it passed": an empty one carries no text, and
    # refusing it would only reject a call that loses nothing.
    if issue_fields.get("description"):
        return {
            "error": (
                "Put the description in the dedicated 'description' parameter, "
                "not in 'fields' or 'extra_fields'."
            )
        }

    # Prevent callers from overriding explicit positional parameters. Unlike the
    # description, these carry no text of their own: both are required
    # positionally, so the value that wins is present either way.
    issue_fields.pop("project_id", None)
    issue_fields.pop("subject", None)
    issue_fields.pop("description", None)
    issue_fields.pop("extra_fields", None)

    if "uploads" in issue_fields:
        return {
            "error": (
                "Put attachments in the dedicated 'uploads' parameter, not in "
                "'fields' or 'extra_fields'."
            )
        }

    # The same two ways of setting a long description the update path has,
    # minus the one that has no meaning here: at creation there is no prior
    # text to patch (#326). Checked before the uploads are resolved, since
    # an argument error costs nothing to report and that step does I/O.
    #
    # Truthiness rather than "was it passed": ``description`` is a string
    # with a default of ``""``, so an empty one is indistinguishable from an
    # omitted one and refusing it would only reject a harmless call.
    if description and description_upload_id:
        return {
            "error": (
                "Set the description one way at a time; got description, "
                "description_upload_id."
            )
        }

    if description_upload_id:
        staged_text, staged_error = _text_from_staged_upload(
            description_upload_id,
            "description",
            owner=await resolve_staged_upload_owner(),
        )
        if staged_error is not None:
            return staged_error
        # Read into the parameter the create call already closes over, so
        # both the first attempt and the required-custom-field retry send it.
        description = staged_text

    upload_descriptors: List[Dict[str, Any]] = []
    if uploads:
        upload_descriptors, upload_error = await _build_upload_descriptors(uploads)
        if upload_error is not None:
            return upload_error

    # Extract tag_list (additional_tags plugin) before custom-field resolution
    # so it is never mistaken for a same-named custom field. Dropped silently
    # when the feature is disabled, mirroring the agile story_points handling.
    tag_list = None
    tags_create_needed = False
    if _is_tags_enabled():
        if "tag_list" in issue_fields:
            tag_list = _normalize_tag_list(issue_fields.pop("tag_list"))
            tags_create_needed = True
    else:
        issue_fields.pop("tag_list", None)

    def _run():
        nonlocal issue_fields
        # Resolve name-keyed custom fields (e.g. fields={"Department": "..."})
        # to id-keyed custom_fields entries Redmine expects. See #123 for
        # the cross-tool parity rationale.
        try:
            issue_fields = _map_named_custom_fields_for_create(project_id, issue_fields)
        except ValueError as e:
            return {"error": str(e)}

        try:
            create_kwargs = dict(issue_fields)
            if tags_create_needed:
                create_kwargs["tag_list"] = tag_list
            if upload_descriptors:
                create_kwargs["uploads"] = upload_descriptors
            issue = _get_redmine_client().issue.create(
                project_id=project_id,
                subject=subject,
                description=description,
                **create_kwargs,
            )
            if upload_descriptors:
                fetched = _get_redmine_client().issue.get(
                    issue.id, include="attachments,journals"
                )
                return _augment_with_upload_result(_issue_to_dict(fetched), fetched)
            return _issue_to_dict(issue)
        except ValidationError as e:
            if not _is_required_custom_field_autofill_enabled():
                return _augment_validation_error_with_field_hint(
                    _handle_redmine_error(e, f"creating issue in project {project_id}"),
                    str(e),
                )

            missing_names = _extract_missing_required_field_names(str(e))
            if not missing_names:
                return _augment_validation_error_with_field_hint(
                    _handle_redmine_error(e, f"creating issue in project {project_id}"),
                    str(e),
                )

            try:
                retry_fields = _augment_fields_with_required_custom_fields(
                    project_id=project_id,
                    issue_fields=issue_fields,
                    missing_field_names=missing_names,
                )

                # Retry only when we have actually augmented payload.
                if retry_fields == issue_fields:
                    return _augment_validation_error_with_field_hint(
                        _handle_redmine_error(
                            e, f"creating issue in project {project_id}"
                        ),
                        str(e),
                    )

                logger.info(
                    "Retrying issue creation with auto-filled custom fields: %s",
                    missing_names,
                )
                retry_create_kwargs = dict(retry_fields)
                if tags_create_needed:
                    retry_create_kwargs["tag_list"] = tag_list
                if upload_descriptors:
                    retry_create_kwargs["uploads"] = upload_descriptors
                issue = _get_redmine_client().issue.create(
                    project_id=project_id,
                    subject=subject,
                    description=description,
                    **retry_create_kwargs,
                )
                if upload_descriptors:
                    fetched = _get_redmine_client().issue.get(
                        issue.id, include="attachments,journals"
                    )
                    return _augment_with_upload_result(_issue_to_dict(fetched), fetched)
                return _issue_to_dict(issue)
            except Exception as retry_error:
                # The retry failure may also be a ValidationError; surface the
                # field hint when applicable so the caller still gets recovery
                # context even when autofill couldn't satisfy all required fields.
                return _augment_validation_error_with_field_hint(
                    _handle_redmine_error(
                        retry_error, f"creating issue in project {project_id}"
                    ),
                    str(retry_error),
                )
        except ResourceNotFoundError:
            # A 404 on a create POST is anomalous: the issue may have been created
            # anyway. The 404 generally comes from the deployment or from Redmine
            # itself rather than a genuinely missing resource (e.g. a sub-URI or
            # Passenger deployment, a reverse proxy, or a plugin or controller
            # filter on the create path), so Redmine can process the POST while the
            # client ultimately sees a 404. Returning the bare "not found" message
            # invites blind retries and risks silent duplicate issues (see #146), so
            # warn the caller to verify first.
            logger.warning(
                "create issue returned HTTP 404 for project %s; the issue may have "
                "been created. The 404 likely originates from the deployment or "
                "Redmine itself (a sub-URI/Passenger setup, a reverse proxy, or a "
                "plugin or controller filter on the create path) rather than a "
                "missing resource.",
                project_id,
            )
            return {
                "error": (
                    "Redmine returned HTTP 404 for the create request, but the issue "
                    "may have been created anyway. This usually originates from the "
                    "deployment or from Redmine itself rather than a missing "
                    "resource (for example a sub-URI/Passenger deployment, a reverse "
                    "proxy, or a plugin or controller filter on the create path). "
                    "Before retrying, check Redmine for a newly created issue to "
                    "avoid creating a duplicate."
                )
            }
        except Exception as e:
            return _handle_redmine_error(e, f"creating issue in project {project_id}")

    result = await in_thread(_run)
    # ``_run`` rebinds ``issue_fields`` to the resolved payload, so this sees
    # what was sent.
    if isinstance(result, dict) and "error" not in result:
        unverified = _unverified_issue_fields(issue_fields)
        if unverified:
            result["unverified_fields"] = unverified
    return result


def _normalized_newlines(text: str) -> str:
    """Collapse CRLF and lone CR to LF, for comparison only."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _apply_text_edits(
    current: str,
    edits: Any,
    expected_sha256: Optional[str],
    label: str,
) -> tuple[Optional[str], Optional[Dict[str, Any]]]:
    """Apply ``{find, replace}`` pairs to a text, server-side (#314).

    Redmine replaces a long field wholesale -- there is no patch endpoint --
    so the finished text has to come from somewhere. Having the *model*
    produce it means writing out every character of, say, a 50 KB
    description: slow, because output is generated sequentially, and lossy,
    because a long transcription drops text (the same failure as #305, an
    order of magnitude up). Sending the edits instead keeps the payload to
    the passage that actually changed.

    Each ``find`` must match exactly once in the text as it stands *after*
    the preceding edits. Zero matches means the caller is working from a
    different version than it thinks; more than one means the edit is
    ambiguous and could land in the wrong place. Both refuse the whole call,
    because a half-applied patch is worse than none.

    Matching is done with line endings normalized. Redmine's web UI saves
    CRLF, and a caller writing a multi-line ``find`` with plain newlines
    would otherwise never match text it is looking straight at. The stored
    convention is restored on the way out, so patching a field does not
    silently rewrite every line ending in it.

    Returns ``(new_text, None)`` or ``(None, {"error": ...})``.
    """
    if expected_sha256:
        if not isinstance(expected_sha256, str):
            return None, {"error": f"{label}_expected_sha256 must be a hex string."}
        actual = hashlib.sha256(current.encode("utf-8")).hexdigest()
        if actual != expected_sha256.strip().lower():
            return None, {
                "error": (
                    f"{label} has changed since it was read: expected sha256 "
                    f"{expected_sha256.strip().lower()}, found {actual}. Read "
                    "it again and rebase the edits, rather than overwriting "
                    f"someone else's change -- {actual} is the digest the "
                    f"rebased call should carry, and it is reported as "
                    f"{label}_sha256 on the read."
                )
            }

    if not isinstance(edits, list) or not edits:
        return None, {"error": f"{label}_edits must be a non-empty list."}

    had_crlf = "\r\n" in current
    text = _normalized_newlines(current)
    for index, edit in enumerate(edits):
        if not isinstance(edit, dict):
            return None, {"error": f"{label}_edits[{index}] must be an object."}
        find = edit.get("find")
        replace = edit.get("replace")
        if not isinstance(find, str) or find == "":
            return None, {
                "error": f"{label}_edits[{index}]: 'find' must be a non-empty string."
            }
        if not isinstance(replace, str):
            return None, {
                "error": f"{label}_edits[{index}]: 'replace' must be a string."
            }

        find = _normalized_newlines(find)
        replace = _normalized_newlines(replace)
        occurrences = text.count(find)
        if occurrences == 0:
            return None, {
                "error": (
                    f"{label}_edits[{index}]: 'find' does not occur in the "
                    f"current {label}. Nothing was changed. Read the current "
                    "text and base the edit on it."
                )
            }
        if occurrences > 1:
            return None, {
                "error": (
                    f"{label}_edits[{index}]: 'find' occurs {occurrences} times, "
                    "so the edit is ambiguous. Nothing was changed. Include "
                    "enough surrounding text to make it unique."
                )
            }
        text = text.replace(find, replace, 1)

    if had_crlf:
        text = text.replace("\n", "\r\n")
    return text, None


def _text_from_staged_upload(
    upload_id: str, label: str, owner: Optional[str] = None
) -> tuple[Optional[str], Optional[Dict[str, Any]]]:
    """Read a staged upload as the new text for a long field (#314).

    The counterpart to patching. Where the whole text really is new, the
    caller writes it to a file, sends it with the ticket route from #306, and
    names the ``upload_id`` here -- so the field's content travels from disk
    to this server instead of being written out into a tool argument. That
    also composes with how an oversized read already comes back: the client
    spills it to a file the caller can edit in place, and this is the way
    back.

    ``owner`` is the caller's identity, from ``resolve_staged_upload_owner``
    in an async tool or ``resolve_staged_upload_owner_blocking`` in an
    offloaded one. This stays synchronous so it can run in either, which is
    why it is handed the owner rather than working it out.

    Returns ``(text, None)`` or ``(None, {"error": ...})``.
    """
    content_bytes, _, staged_error = _upload_store.read_staged(upload_id, owner=owner)
    if staged_error is not None:
        return None, staged_error
    try:
        return content_bytes.decode("utf-8"), None
    except UnicodeDecodeError as exc:
        return None, {
            "error": (
                f"The file staged for {label} is not valid UTF-8 ({exc}). "
                f"A {label} is text; upload it encoded as UTF-8."
            )
        }


# Submitted issue attributes whose effect can be read off the re-fetched issue
# without guessing at how Redmine normalises them, mapped to the reference
# Redmine returns them under.
_UNAPPLIED_REF_FIELDS = {
    "project_id": "project",
    "tracker_id": "tracker",
    "status_id": "status",
    "priority_id": "priority",
    "category_id": "category",
    "fixed_version_id": "fixed_version",
    "assigned_to_id": "assigned_to",
    "parent_issue_id": "parent",
}
_ISO_DATE = re.compile(r"\A\d{4}-\d{2}-\d{2}\Z")
# A submitted value this check does not know how Redmine will read, so it
# makes no claim about it either way.
_UNCHECKED = object()


def _submitted_id(value: Any) -> Any:
    """An id as Redmine would store it, ``None`` for a clear, else unchecked.

    A project identifier, ``"me"`` or ``"#12"`` is resolved by Redmine in ways
    the re-fetched issue cannot confirm, so they are left alone.
    """
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return _UNCHECKED
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            return int(text)
    return _UNCHECKED


def _submitted_hours(value: Any) -> Any:
    """Hours as a float, ``None`` for a clear, else unchecked.

    Redmine also accepts ``"1h30"`` and ``"1:30"`` (``String#to_hours``);
    those are left alone rather than re-implemented here.
    """
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return _UNCHECKED
    try:
        return float(value)
    except (TypeError, ValueError):
        return _UNCHECKED


_RAILS_FLAGS = {"1": True, "true": True, "0": False, "false": False}


def _submitted_flag(value: Any) -> Any:
    """A boolean in the spellings Rails casts, else unchecked."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        return _RAILS_FLAGS.get(value.strip().lower(), _UNCHECKED)
    return _UNCHECKED


def _custom_value_set(value: Any) -> Any:
    """A custom field value as the set of non-blank strings Redmine keeps.

    Mirrors ``FieldFormat::Base#set_custom_field_value``: every value is
    stored as its Ruby ``to_s`` (``true`` as ``"true"``), and a multiple value
    drops blanks and duplicates. A set also lets a single value compare equal
    to a one-element list. A hash -- a file custom field takes an upload token
    and stores the attachment id -- is not stored as sent, so it is left
    unchecked.
    """
    items = value if isinstance(value, (list, tuple)) else [value]
    normalised = set()
    for item in items:
        if item is None:
            continue
        if isinstance(item, (dict, list, tuple)):
            return _UNCHECKED
        if isinstance(item, bool):
            item = "true" if item else "false"
        text = _normalized_newlines(str(item))
        if text != "":
            normalised.add(text)
    return frozenset(normalised)


def _same_custom_value(wanted: frozenset, current: Any) -> bool:
    stored = _custom_value_set(current)
    if stored is _UNCHECKED or wanted == stored:
        return True
    # ``normalize_float`` swaps the caller's locale decimal separator for
    # ``.``, so ``1,5`` is stored as ``1.5``; and Python and Ruby spell some
    # floats differently (``1e+16`` against ``1.0e+16``).
    if len(wanted) == len(stored) == 1:
        try:
            submitted = next(iter(wanted)).replace(",", ".")
            return float(submitted) == float(next(iter(stored)))
        except ValueError:
            return False
    return False


def _unapplied_update_fields(
    submitted: Dict[str, Any], payload: Dict[str, Any]
) -> List[str]:
    """Submitted fields the re-fetched issue does not carry.

    Redmine discards several kinds of write without an error, so ``save``
    succeeds with the field unchanged: a status the workflow does not allow,
    a tracker or project outside the allowed targets, anything
    ``delete_unsafe_attributes`` removes (a field the workflow makes
    read-only, a disabled core field, a date, priority or done ratio derived
    from subtasks), and a custom field the user may not edit
    (``Issue#safe_attributes=``). Comparing what was sent with what came back
    is the only way to see it, and costs nothing: the issue is re-fetched for
    the response anyway.

    ``payload`` is the re-fetched issue as Redmine sent it (``raw()``), not
    the serialized dict or the resource attributes: python-redmine turns a
    date-shaped custom field value into a date even on a text field, and the
    serializer wraps the description in boundary tags.

    Only fields whose stored form is predictable are checked, so a value
    Redmine merely normalises is never reported: ids, dates, ``done_ratio``,
    numeric ``estimated_hours``, ``is_private``, ``subject``, ``description``
    (line endings aside) and custom field values by id, reported as
    ``cf_<id>``. Anything else -- ``notes``, ``uploads``, watchers, a project
    identifier, keys this server routes elsewhere -- is not checked.
    """
    unapplied: List[str] = []
    for key, value in submitted.items():
        if key in _UNAPPLIED_REF_FIELDS:
            # python-redmine sends an ``assigned_to_id`` of 0 as a clear.
            if key == "assigned_to_id" and value == 0 and value is not False:
                value = None
            wanted = _submitted_id(value)
            if wanted is _UNCHECKED:
                continue
            ref = payload.get(_UNAPPLIED_REF_FIELDS[key])
            if wanted != (ref.get("id") if isinstance(ref, dict) else None):
                unapplied.append(key)
        elif key in ("start_date", "due_date"):
            if value is None or value == "":
                wanted = None
            elif isinstance(value, str) and _ISO_DATE.match(value.strip()):
                wanted = value.strip()
            else:
                continue
            if wanted != payload.get(key):
                unapplied.append(key)
        elif key == "done_ratio":
            wanted = _submitted_id(value)
            if wanted is _UNCHECKED or wanted is None:
                continue
            if wanted != payload.get(key):
                unapplied.append(key)
        elif key == "estimated_hours":
            wanted = _submitted_hours(value)
            if wanted is _UNCHECKED:
                continue
            current = payload.get(key)
            if wanted is None:
                applied = current is None
            else:
                # Rails maps ``:float`` to a single-precision column on MySQL,
                # so 2.3 can read back as 2.2999999523; Redmine shows hours to
                # two decimals, so anything closer than that is the same value.
                applied = (
                    isinstance(current, (int, float))
                    and abs(float(current) - wanted) < 0.005
                )
            if not applied:
                unapplied.append(key)
        elif key == "is_private":
            wanted = _submitted_flag(value)
            if wanted is _UNCHECKED:
                continue
            if wanted != bool(payload.get(key)):
                unapplied.append(key)
        elif key == "subject":
            if isinstance(value, str) and value != payload.get(key):
                unapplied.append(key)
        elif key == "description":
            if value is None:
                value = ""
            if not isinstance(value, str):
                continue
            current = payload.get(key)
            current = current if isinstance(current, str) else ""
            if _normalized_newlines(value) != _normalized_newlines(current):
                unapplied.append(key)
        elif key == "custom_fields" and isinstance(value, list):
            current_values = {
                str(entry.get("id")): entry.get("value")
                for entry in payload.get("custom_fields") or []
                if isinstance(entry, dict)
            }
            for entry in value:
                if not isinstance(entry, dict) or entry.get("id") is None:
                    continue
                wanted = _custom_value_set(entry.get("value"))
                if wanted is _UNCHECKED:
                    continue
                field_id = str(entry["id"])
                # Absent from the response means not visible to this user,
                # and a field that is not visible is not editable either.
                if field_id not in current_values or not _same_custom_value(
                    wanted, current_values[field_id]
                ):
                    unapplied.append(f"cf_{field_id}")
    return unapplied


_WRITABLE_TIME_ENTRY_KEYS = (
    "hours",
    "activity_id",
    "comments",
    "spent_on",
    "custom_fields",
)


def _validate_issue_time_entry(
    time_entry: Any,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Validate and normalize a top-level ``time_entry`` payload for issue update."""
    if not isinstance(time_entry, dict) or not time_entry:
        return None, {
            "error": (
                "'time_entry' must be a non-empty object with at least 'hours'. "
                'Example: {"hours": 0.5, "activity_id": 9, "comments": "Fix"}'
            )
        }

    unknown = [k for k in time_entry if k not in _WRITABLE_TIME_ENTRY_KEYS]
    if unknown:
        return None, {
            "error": (
                "Unknown key(s) in 'time_entry': "
                f"{', '.join(sorted(str(k) for k in unknown))}. Accepted keys are: "
                f"{', '.join(_WRITABLE_TIME_ENTRY_KEYS)}."
            )
        }

    hours = time_entry.get("hours")
    if hours is None:
        return None, {"error": "'time_entry.hours' is required."}
    hours_error = _validate_hours(hours)
    if hours_error is not None:
        return None, {"error": f"'time_entry.hours': {hours_error}"}

    payload: Dict[str, Any] = {"hours": hours}

    activity_id = time_entry.get("activity_id")
    if activity_id is not None:
        if not _is_positive_int(activity_id):
            return None, {
                "error": "'time_entry.activity_id' must be a positive integer."
            }
        payload["activity_id"] = activity_id

    comments = time_entry.get("comments")
    if comments is not None:
        if not isinstance(comments, str):
            return None, {"error": "'time_entry.comments' must be a string."}
        payload["comments"] = comments

    spent_on = time_entry.get("spent_on")
    if spent_on is not None:
        if not isinstance(spent_on, str) or not _ISO_DATE.match(spent_on):
            return None, {
                "error": "'time_entry.spent_on' must be a string in YYYY-MM-DD format."
            }
        try:
            date.fromisoformat(spent_on)
        except ValueError:
            return None, {
                "error": f"'time_entry.spent_on' is not a valid date: {spent_on!r}."
            }
        payload["spent_on"] = spent_on

    custom_fields = time_entry.get("custom_fields")
    if custom_fields is not None:
        if not isinstance(custom_fields, list):
            return None, {"error": "'time_entry.custom_fields' must be a list."}
        normalized_cf: List[Dict[str, Any]] = []
        for idx, item in enumerate(custom_fields):
            if (
                not isinstance(item, dict)
                or not set(item) <= {"id", "value"}
                or not _is_positive_int(item.get("id"))
                or "value" not in item
            ):
                return None, {
                    "error": (
                        f"'time_entry.custom_fields[{idx}]' must be an object with "
                        "positive integer 'id' and 'value' keys only."
                    )
                }
            normalized_cf.append({"id": item["id"], "value": item["value"]})
        payload["custom_fields"] = normalized_cf

    return payload, None


_LOG_TIME_INVALID_HINT = (
    "Redmine rejected 'time_entry' with 'Log time is invalid'. "
    "'activity_id' is required unless Redmine has a default time entry "
    "activity; call list_time_entry_activities with the issue's project_id "
    "to find a valid activity_id, and check any required time entry fields."
)


def _issue_spent_hours(issue: Any) -> Optional[float]:
    """Return numeric ``spent_hours`` from an issue's raw payload, or ``None``."""
    if issue is None:
        return None
    try:
        raw = issue.raw()
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    value = raw.get("spent_hours")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    hours = float(value)
    return hours if math.isfinite(hours) else None


def _augment_update_validation_error(
    envelope: Dict[str, Any], error_message: str, has_time_entry: bool
) -> Dict[str, Any]:
    """Add ``time_entry`` activity guidance for ``Log time is invalid``."""
    if not has_time_entry or "log time is invalid" not in (error_message or "").lower():
        return _augment_validation_error_with_field_hint(envelope, error_message)

    message = error_message or ""
    if "Validation failed:" in message:
        message = message.split("Validation failed:", 1)[1]
    remaining_parts = [
        part.strip()
        for part in message.split(",")
        if part.strip() and part.strip().lower() != "log time is invalid"
    ]
    remaining_message = ", ".join(remaining_parts)
    augmented = (
        _augment_validation_error_with_field_hint(envelope, remaining_message)
        if remaining_message
        else dict(envelope)
    )
    existing_hint = augmented.get("hint")
    augmented["hint"] = (
        f"{existing_hint} {_LOG_TIME_INVALID_HINT}"
        if existing_hint
        else _LOG_TIME_INVALID_HINT
    )
    return augmented


def _submit_issue_update(
    client: Any,
    issue_id: int,
    update_kwargs: Dict[str, Any],
    time_entry_payload: Optional[Dict[str, Any]],
) -> None:
    """Send an issue update, attaching top-level ``time_entry`` when given."""
    if time_entry_payload is None:
        client.issue.update(issue_id, **update_kwargs)
        return
    issue_manager = client.issue
    issue_body = (
        issue_manager.resource_class.bulk_decode(update_kwargs, issue_manager)
        if update_kwargs
        else {}
    )
    url = f"{client.url.rstrip('/')}/issues/{issue_id}.json"
    client.engine.request(
        "put",
        url,
        data={"issue": issue_body, "time_entry": time_entry_payload},
    )


@mcp.tool()
async def update_redmine_issue(
    issue_id: int,
    fields: Dict[str, Any],
    uploads: Optional[List[Dict[str, Any]]] = None,
    description_edits: Optional[List[Dict[str, str]]] = None,
    description_expected_sha256: Optional[str] = None,
    description_upload_id: Optional[str] = None,
    last_seen_journal_id: Optional[int] = None,
    time_entry: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Update an existing Redmine issue.

    In addition to standard Redmine fields, a ``status_name`` key may be
    provided in ``fields``. When present and ``status_id`` is not supplied, the
    function will look up the corresponding status ID and use it for the update.

    When ``REDMINE_AGILE_ENABLED=true``, RedmineUP Agile fields may also be set:
    ``story_points``, ``agile_sprint_id`` (set to ``0``/null to remove the issue
    from its sprint), and ``position`` (also accepted as ``agile_position``). Each
    may be given top-level in ``fields`` or nested under an ``agile_data_attributes``
    dict. They are routed to the Agile plugin endpoint separately rather than
    through the standard Redmine update; untouched agile fields are preserved (the
    update happens in place, so setting only the sprint does not clear
    ``story_points``/``position``). The returned issue is augmented with the
    resulting ``story_points``, ``agile_sprint_id``, and ``agile_position`` so the
    change can be verified from the response. When ``REDMINE_AGILE_ENABLED=false``
    (default), these agile keys are silently ignored.

    When ``REDMINE_TAGS_ENABLED=true``, a ``tag_list`` key may be provided in
    ``fields`` to set the issue's AlphaNodes additional_tags tags. Accepts a
    list of tag names or a comma-separated string; ``[]`` clears all tags. It
    is handled before custom-field resolution so it is never mistaken for a
    same-named custom field, and requires the ``create_issue_tags`` (new tags)
    or ``edit_issue_tags`` (existing tags only) permission. When
    ``REDMINE_TAGS_ENABLED=false`` (default), ``tag_list`` is silently ignored.

    A custom field goes in ``fields`` by name (``{"Department": "Sales"}``)
    or by id as ``cf_<id>`` (``{"cf_2": "Sales"}``); both are translated into
    the ``custom_fields`` entries Redmine expects. Either form is checked
    against the project's fields first, and nothing is written when it
    fails: an id the project does not enable is refused, and so is a name
    that matches no field and has spaces or capitals or is within a typo of
    a field name. The refusal names the project's fields.

    Redmine discards some writes without an error -- a status the workflow
    does not allow, a field the workflow makes read-only, a custom field the
    user may not edit. When that happens the returned issue carries
    ``unapplied_fields``, the submitted fields it does not reflect: the call
    changed less than it asked for, while anything else in it, such as a
    note, was still written. Custom fields are named ``cf_<id>``, and a status
    set by name is reported as ``status_name``. The key is omitted when every
    checked field landed. Only ids, dates, ``done_ratio``, numeric
    ``estimated_hours``, ``is_private``, ``subject``, ``description``,
    custom field values and ``time_entry`` (via ``spent_hours``) are checked,
    never notes, uploads, watchers or plugin fields. An unknown
    ``status_name`` is refused before anything is written.

    Any other snake_case key is sent as a top-level attribute, which Redmine
    ignores without an error if it does not know it. Such keys are listed in
    ``unverified_fields``, omitted when there are none. When ``time_entry`` is
    supplied, ``spent_hours`` is compared before and after the write: if it did
    not increase (for example, missing ``log_time`` permission in the project),
    ``time_entry`` is listed in ``unapplied_fields``; if ``spent_hours`` is
    absent from the issue payload (for example, missing ``view_time_entries``),
    ``time_entry`` is listed in ``unverified_fields``.

    Args:
        issue_id: The issue to update.
        fields: The fields to change, including ``notes`` for a comment. A
            custom field is keyed by its name or by ``cf_<id>``. Attachments
            do not go here -- see ``uploads``.
        uploads: Files to attach to the issue. Maximum 10 items, 50 MiB
            each. Every item carries exactly one content source:

            - ``upload_id``: a file already staged with
              ``create_upload_ticket``, when ``create_upload_ticket`` is
              listed: then it is the way to send a file that lives on the
              caller's own machine. The caller POSTs the bytes to the
              ticket's ``upload_url`` in one request, so they travel from
              disk to this server directly and are never written into a
              tool argument. Without it, a server running on the caller's
              machine reads the file through ``file_path``.
            - ``source_url``: an HTTP(S) URL this server downloads from.
              Preferred whenever the file is already reachable at one,
              since it spares the caller the bytes entirely.
            - ``content_base64``: the file's bytes, base64-encoded. For
              content the caller **generated** and that is small -- a short
              CSV, an SVG, a note. Not for a file on disk: there is no way
              to pipe a file into a tool argument, so this payload is
              written out character by character by the model, and a long
              one does not reliably survive that. Pass ``sha256`` with it.
            - ``file_path``: a path read on **this server's own**
              filesystem, inside ``ATTACHMENTS_DIR`` or a directory listed
              in ``REDMINE_MCP_UPLOAD_FILE_ROOTS``. It reaches the caller's
              own files only where the server runs on the caller's machine;
              against a server on a different host a caller-side path
              cannot be read, whatever the roots are set to.
            - ``filename``: the name the attachment gets. Required with
              ``content_base64``; derived from the URL or
              ``Content-Disposition`` for ``source_url``, from the basename
              for ``file_path``, and from the ticket for ``upload_id``.
            - ``sha256`` and ``size_bytes``: optional integrity claims,
              checked after the content is resolved and before anything
              reaches Redmine. Worth passing with ``content_base64``, where
              a mangled payload would otherwise be attached silently.
            - ``content_type`` and ``description``: optional, per item.

            An attachment referenced from the description or a note as
            ``attachment:"name.png"`` is rendered inline by Redmine.
        description_edits: Change the description by naming what to replace,
            instead of sending the whole text. A list of
            ``{"find": ..., "replace": ...}``, applied in order on this
            server. **Prefer this for anything long.** Redmine has no patch
            endpoint, so a full ``description`` means writing every
            character of it into this argument: slow, because that text is
            generated one token at a time, and unreliable, because a long
            transcription drops text. Each ``find`` must occur exactly once
            in the text as it stands after the preceding edits -- zero
            matches or several refuse the whole call and change nothing, so
            include enough surrounding text to be unambiguous. Mutually
            exclusive with a ``description`` in ``fields``.
        description_expected_sha256: The hex digest the description had when
            it was read -- **echo back the ``description_sha256`` that
            ``get_redmine_issue`` returns**; do not hash what you read, since
            the description is wrapped in boundary tags whose id changes on
            every call. Verified before any edit is applied, and a mismatch
            refuses the call rather than overwriting whatever changed in
            between, naming the current digest so the retry can carry it.
            Worth passing whenever the read and the write are not in the
            same breath.
        description_upload_id: Take the whole description from a file staged
            with ``create_upload_ticket``, decoded as UTF-8. For when the
            text really is all new rather than edited: the content travels
            from disk to this server instead of through the conversation.
            Available when ``create_upload_ticket`` is listed. Mutually
            exclusive with the other two ways of setting it.
        last_seen_journal_id: Highest journal id the caller has seen for this
            issue (from ``get_redmine_issue``'s ``newest_journal_id`` or a prior
            ``update_redmine_issue``'s ``journal_id``). Before writing, the
            issue's journals are read; if the id is not a journal id of this
            issue or newer entries exist (including by the caller's own user),
            the call is refused with ``code: "STALE_JOURNAL"``, the newest few
            entries, and ``newest_journal_id``. Private notes the caller cannot
            see are not checked; a note deleted or made private after the read
            causes one refusal whose ``newest_journal_id`` lets the retry
            succeed. Set ``REDMINE_MCP_REQUIRE_LAST_SEEN_JOURNAL_ID=true`` to
            refuse omitted values when the issue has journals. When active, the
            result returns ``journal_id`` and any ``new_journals`` that landed
            between read and write.
        time_entry: Optional time entry sent as a top-level ``time_entry``
            object on ``PUT /issues/:id.json`` so Redmine saves it in the same
            transaction as the issue update (required by plugins such as
            ``redmine_enforce_time_entry`` on status transitions). Accepted
            keys: ``hours`` (required positive number), ``activity_id``
            (positive int; required unless Redmine has a default time entry
            activity -- use ``list_time_entry_activities`` with the issue's
            ``project_id``), ``comments`` (optional string), ``spent_on``
            (optional ``YYYY-MM-DD`` string), and ``custom_fields`` (optional
            list).
    """

    if _is_read_only_mode():
        return dict(_READ_ONLY_ERROR)

    if "uploads" in fields:
        return {
            "error": (
                "Put attachments in the dedicated 'uploads' parameter, not in "
                "'fields'."
            )
        }

    if "time_entry" in fields:
        return {
            "error": (
                "Put time entry fields in the dedicated 'time_entry' parameter, "
                "not in 'fields'."
            )
        }

    time_entry_payload: Optional[Dict[str, Any]] = None
    if time_entry is not None:
        time_entry_payload, time_entry_error = _validate_issue_time_entry(time_entry)
        if time_entry_error is not None:
            return time_entry_error

    update_fields = dict(fields)

    # Two ways to set a long description without writing it out into a tool
    # argument: patch what changed, or point at a file already staged on this
    # server (#314). Both are exclusive with a literal ``description``.
    description_sources = [
        name
        for name, given in (
            ("description in fields", "description" in update_fields),
            ("description_edits", description_edits is not None),
            ("description_upload_id", bool(description_upload_id)),
        )
        if given
    ]
    if len(description_sources) > 1:
        return {
            "error": (
                "Set the description one way at a time; got "
                + ", ".join(description_sources)
                + "."
            )
        }

    require_last_seen = _is_last_seen_journal_id_required()
    check_journals = last_seen_journal_id is not None or require_last_seen
    prefetched_issue: Any = None
    if check_journals:

        def _read_journals() -> Any:
            return _get_redmine_client().issue.get(issue_id, include="journals")

        try:
            prefetched_issue = await in_thread(_read_journals)
        except Exception as exc:  # noqa: BLE001 - surfaced as an error dict
            return _handle_redmine_error(
                exc,
                f"reading issue {issue_id} to check its journals",
                {"resource_type": "issue", "resource_id": issue_id},
            )
        stale_error = _check_last_seen_journal_id(
            issue_id, prefetched_issue, last_seen_journal_id, require_last_seen
        )
        if stale_error is not None:
            return stale_error

    upload_descriptors: List[Dict[str, Any]] = []
    if uploads:
        upload_descriptors, upload_error = await _build_upload_descriptors(uploads)
        if upload_error is not None:
            return upload_error

    if description_upload_id:
        staged_text, staged_error = _text_from_staged_upload(
            description_upload_id,
            "description",
            owner=await resolve_staged_upload_owner(),
        )
        if staged_error is not None:
            return staged_error
        update_fields["description"] = staged_text

    if description_edits is not None:
        if prefetched_issue is not None:
            current_issue = prefetched_issue
        else:

            def _read_description() -> Any:
                return _get_redmine_client().issue.get(issue_id)

            try:
                current_issue = await in_thread(_read_description)
            except Exception as exc:  # noqa: BLE001 - surfaced as an error dict
                return _handle_redmine_error(
                    exc,
                    f"reading issue {issue_id} to patch its description",
                    {"resource_type": "issue", "resource_id": issue_id},
                )
            prefetched_issue = current_issue

        patched, patch_error = _apply_text_edits(
            getattr(current_issue, "description", "") or "",
            description_edits,
            description_expected_sha256,
            "description",
        )
        if patch_error is not None:
            return patch_error
        update_fields["description"] = patched

    # Extract agile fields — python-redmine's core update does not understand
    # ``agile_data_attributes``, so they must be routed to the RedmineUP Agile
    # plugin endpoint separately. Each writable field may be given either
    # top-level (like ``story_points``) or nested under an ``agile_data_attributes``
    # dict; the nested form mirrors the raw plugin payload. The writable fields are
    # ``story_points``, ``agile_sprint_id`` (sprint / board membership; ``0``/null
    # removes the issue from its sprint), and ``position`` (read back as
    # ``agile_position``, accepted under either name). Explicit key-presence checks
    # so a null/0 value still triggers the write, and ``_apply_agile_data`` carries
    # untouched fields forward so a subset update never nulls the rest.
    agile_attrs: Dict[str, Any] = {}
    if _is_agile_enabled():
        nested = update_fields.pop("agile_data_attributes", None)
        sources = [update_fields]
        if nested is not None:
            # Reject unusable nested payloads rather than dropping them. A
            # silently ignored write is the failure mode #193 reported: the tool
            # reports success while nothing changed.
            if not isinstance(nested, dict):
                return {
                    "error": (
                        "'agile_data_attributes' must be an object, got "
                        f"{type(nested).__name__}. Example: "
                        '{"agile_data_attributes": {"agile_sprint_id": 5}}'
                    )
                }
            unknown = [k for k in nested if k not in _WRITABLE_AGILE_KEYS]
            if unknown:
                return {
                    "error": (
                        "Unknown key(s) in 'agile_data_attributes': "
                        f"{', '.join(sorted(unknown))}. Writable agile fields "
                        f"are: {', '.join(_WRITABLE_AGILE_KEYS)}."
                    )
                }
            sources.append(nested)
        for source in sources:
            for key in _WRITABLE_AGILE_KEYS:
                if key in source:
                    value = source[key] if source is nested else source.pop(key)
                    # ``agile_position`` is the read alias; the plugin writes
                    # ``position``.
                    write_key = "position" if key == "agile_position" else key
                    agile_attrs[write_key] = value
    else:
        for key in _WRITABLE_AGILE_KEYS:
            update_fields.pop(key, None)
        update_fields.pop("agile_data_attributes", None)
    agile_update_needed = bool(agile_attrs)

    # Extract tag_list (additional_tags plugin) before custom-field resolution
    # so it is never mistaken for a same-named custom field. Explicit key
    # presence check so tag_list=[] (clear all tags) still triggers the update.
    tag_list = None
    tags_update_needed = False
    if _is_tags_enabled():
        if "tag_list" in update_fields:
            tag_list = _normalize_tag_list(update_fields.pop("tag_list"))
            tags_update_needed = True
    else:
        update_fields.pop("tag_list", None)

    def _run():
        nonlocal update_fields
        # A status set by name is reported under the key the caller used.
        status_named = False
        # Convert status name to id if requested
        if "status_name" in update_fields and "status_id" not in update_fields:
            raw_name = str(update_fields.pop("status_name"))
            name = raw_name.lower()
            status_named = True
            try:
                statuses = list(_get_redmine_client().issue_status.all())
            except Exception as e:
                # The write goes ahead without the status, and the result
                # reports ``status_name`` as not applied.
                logger.warning(f"Error resolving status name '{name}': {e}")
            else:
                for status in statuses:
                    if getattr(status, "name", "").lower() == name:
                        update_fields["status_id"] = status.id
                        break
                else:
                    # Dropping it and writing the rest would report success
                    # for a status change that was never sent (#193).
                    known = ", ".join(
                        str(getattr(status, "name", "")) for status in statuses
                    )
                    return {
                        "error": (
                            f"Unknown status_name {raw_name!r}. Nothing was "
                            f"changed. Known statuses: {known or 'none'}."
                        )
                    }

        def _with_unapplied(result: Dict[str, Any], issue: Any) -> Dict[str, Any]:
            # Compared with what the caller asked for, after name resolution
            # but before any required-field autofill a retry adds.
            unverified = _unverified_issue_fields(update_fields)
            try:
                payload = issue.raw()
            except Exception:
                payload = None
            unapplied: List[str] = []
            if isinstance(payload, dict):
                unapplied = _unapplied_update_fields(update_fields, payload)
                if status_named:
                    if "status_id" not in update_fields:
                        # The lookup failed, so no status was sent at all.
                        unapplied.append("status_name")
                    unapplied = [
                        "status_name" if key == "status_id" else key
                        for key in unapplied
                    ]
            if time_entry_payload is not None:
                after_spent = _issue_spent_hours(issue)
                if after_spent is None or before_spent_hours is None:
                    if "time_entry" not in unverified:
                        unverified.append("time_entry")
                else:
                    expected = float(time_entry_payload["hours"])
                    tolerance = min(0.005, expected / 2.0)
                    if after_spent < before_spent_hours + expected - tolerance:
                        unapplied.append("time_entry")
            if unverified:
                result["unverified_fields"] = unverified
            # Omitted when empty, like ``unmapped_fields`` beside it.
            if unapplied:
                result["unapplied_fields"] = unapplied
            return result

        def _fetch_updated_result(
            did_write: bool, sent_fields: Optional[Dict[str, Any]] = None
        ) -> Dict[str, Any]:
            if upload_descriptors:
                updated_issue = _get_redmine_client().issue.get(
                    issue_id, include="attachments,journals"
                )
                result = _augment_with_upload_result(
                    _issue_to_dict(updated_issue, include_custom_fields=True),
                    updated_issue,
                )
            elif check_journals:
                updated_issue = _get_redmine_client().issue.get(
                    issue_id, include="journals"
                )
                result = _issue_to_dict(updated_issue, include_custom_fields=True)
                result["journal_id"] = _newest_journal_id(updated_issue)
            else:
                updated_issue = _get_redmine_client().issue.get(issue_id)
                result = _issue_to_dict(updated_issue, include_custom_fields=True)
            if check_journals:
                new_journals = _new_journals_after_update(
                    updated_issue,
                    last_seen_journal_id,
                    update_fields.get("notes"),
                    did_write,
                    sent_fields=sent_fields,
                )
                if new_journals:
                    result["new_journals"] = new_journals
            if agile_update_needed:
                result = _augment_with_agile_data(issue_id, result)
            return _with_unapplied(result, updated_issue)

        before_issue: Any = None
        before_spent_hours: Optional[float] = None
        try:
            did_write = bool(
                update_fields
                or upload_descriptors
                or tags_update_needed
                or agile_update_needed
                or time_entry_payload
            )
            update_kwargs: Dict[str, Any] = {}
            if (
                update_fields
                or upload_descriptors
                or tags_update_needed
                or time_entry_payload
            ):
                # As on create: a name that cannot be resolved, or a lookup
                # that cannot run, is the caller's to fix, and nothing has
                # been written yet -- not an error in the update itself.
                try:
                    update_fields = _map_named_custom_fields_for_update(
                        issue_id, update_fields
                    )
                except ValueError as e:
                    return {"error": str(e)}
                if time_entry_payload is not None:
                    before_issue = prefetched_issue
                    if before_issue is None:
                        try:
                            before_issue = _get_redmine_client().issue.get(issue_id)
                        except Exception:
                            before_issue = None
                    before_spent_hours = _issue_spent_hours(before_issue)
                update_kwargs = dict(update_fields)
                if tags_update_needed:
                    update_kwargs["tag_list"] = tag_list
                if upload_descriptors:
                    update_kwargs["uploads"] = upload_descriptors
                _submit_issue_update(
                    _get_redmine_client(),
                    issue_id,
                    update_kwargs,
                    time_entry_payload,
                )
            if agile_update_needed:
                try:
                    _apply_agile_data(issue_id, agile_attrs)
                except Exception as agile_e:
                    return _handle_redmine_error(
                        agile_e,
                        f"updating agile fields for issue {issue_id}",
                        {"resource_type": "issue", "resource_id": issue_id},
                    )
            return _fetch_updated_result(did_write, update_kwargs)
        except ValidationError as e:
            has_time_entry = time_entry_payload is not None
            if not _is_required_custom_field_autofill_enabled():
                return _augment_update_validation_error(
                    _handle_redmine_error(
                        e,
                        f"updating issue {issue_id}",
                        {"resource_type": "issue", "resource_id": issue_id},
                    ),
                    str(e),
                    has_time_entry=has_time_entry,
                )

            missing_names = _extract_missing_required_field_names(str(e))
            if has_time_entry:
                missing_names = [
                    name for name in missing_names if name.lower() != "log time"
                ]
            if not missing_names:
                return _augment_update_validation_error(
                    _handle_redmine_error(
                        e,
                        f"updating issue {issue_id}",
                        {"resource_type": "issue", "resource_id": issue_id},
                    ),
                    str(e),
                    has_time_entry=has_time_entry,
                )

            try:
                issue = (
                    before_issue
                    if before_issue is not None
                    else _get_redmine_client().issue.get(issue_id)
                )
                project = getattr(issue, "project", None)
                project_id = getattr(project, "id", None)
                if project_id is None:
                    return _augment_update_validation_error(
                        _handle_redmine_error(
                            e,
                            f"updating issue {issue_id}",
                            {"resource_type": "issue", "resource_id": issue_id},
                        ),
                        str(e),
                        has_time_entry=has_time_entry,
                    )

                retry_fields = _augment_fields_with_required_custom_fields(
                    project_id=project_id,
                    issue_fields=update_fields,
                    missing_field_names=missing_names,
                )

                # Retry only when we have actually augmented payload.
                if retry_fields == update_fields:
                    return _augment_update_validation_error(
                        _handle_redmine_error(
                            e,
                            f"updating issue {issue_id}",
                            {"resource_type": "issue", "resource_id": issue_id},
                        ),
                        str(e),
                        has_time_entry=has_time_entry,
                    )

                logger.info(
                    "Retrying issue update with auto-filled custom fields: %s",
                    missing_names,
                )
                retry_kwargs = dict(retry_fields)
                if tags_update_needed:
                    retry_kwargs["tag_list"] = tag_list
                if upload_descriptors:
                    retry_kwargs["uploads"] = upload_descriptors
                _submit_issue_update(
                    _get_redmine_client(),
                    issue_id,
                    retry_kwargs,
                    time_entry_payload,
                )
                if agile_update_needed:
                    try:
                        _apply_agile_data(issue_id, agile_attrs)
                    except Exception as agile_e:
                        return _handle_redmine_error(
                            agile_e,
                            f"updating agile fields for issue {issue_id}",
                            {"resource_type": "issue", "resource_id": issue_id},
                        )
                return _fetch_updated_result(True, retry_kwargs)
            except Exception as retry_error:
                return _augment_update_validation_error(
                    _handle_redmine_error(
                        retry_error,
                        f"updating issue {issue_id}",
                        {"resource_type": "issue", "resource_id": issue_id},
                    ),
                    str(retry_error),
                    has_time_entry=has_time_entry,
                )
        except Exception as e:
            return _handle_redmine_error(
                e,
                f"updating issue {issue_id}",
                {"resource_type": "issue", "resource_id": issue_id},
            )

    return await in_thread(_run)


@mcp.tool()
@offloaded
def copy_issue(
    issue_id: int,
    project_id: Optional[Union[str, int]] = None,
    subject: Optional[str] = None,
    link_original: bool = True,
    copy_subtasks: bool = True,
    copy_attachments: bool = True,
    field_overrides: Optional[Union[Dict[str, Any], str]] = None,
) -> Dict[str, Any]:
    """Duplicate an existing Redmine issue with optional field overrides.

    Uses Redmine's native copy mechanism (``copy_from`` parameter) which
    preserves the original issue's fields while allowing selected overrides.

    Args:
        issue_id: ID of the source issue to copy.
        project_id: Target project for the new issue (ID or identifier).
            Defaults to the source issue's project when omitted.
        subject: Optional new subject for the copy. Defaults to the source
            issue's subject when omitted.
        link_original: When True (default), creates a ``copied_to``/
            ``copied_from`` relation between the original and the copy.
        copy_subtasks: When True (default), the source issue's subtasks are
            recursively copied.
        copy_attachments: When True (default), attachments are copied to
            the new issue.
        field_overrides: Optional dict (or JSON object string) of field
            values to override on the copy (e.g.,
            ``{"assigned_to_id": 5, "description": "..."}``). ``uploads``
            is refused: attachments come from the source issue
            (``copy_attachments``), and new files are attached afterwards
            with ``update_redmine_issue``.

    Returns:
        Dictionary containing the newly created issue. On failure a dict
        with an ``"error"`` key is returned.
    """

    if _is_read_only_mode():
        return dict(_READ_ONLY_ERROR)

    try:
        overrides = _parse_optional_object_payload(field_overrides, "field_overrides")
    except ValueError as e:
        return {"error": str(e)}

    # Prevent accidental overwrite of resolved positional-like params.
    overrides.pop("issue_id", None)
    overrides.pop("copy_from", None)

    # python-redmine decodes an ``uploads`` value by reading each item's
    # ``path`` off this server's filesystem and posting it to /uploads.json,
    # with none of the root checks the real upload path applies. A copy's
    # attachments come from the source issue (``copy_attachments``).
    if "uploads" in overrides:
        return {
            "error": (
                "field_overrides may not contain 'uploads'. A copy takes its "
                "attachments from the source issue (copy_attachments); attach "
                "new files afterwards with update_redmine_issue's 'uploads' "
                "parameter."
            )
        }

    if project_id is not None:
        overrides["project_id"] = project_id
    if subject is not None:
        overrides["subject"] = subject

    # python-redmine's copy() does `include or ('subtasks', 'attachments')`
    # (managers/standard.py:22-32) — meaning an EMPTY tuple is falsy and
    # silently falls back to copying both. We must pass a sentinel list
    # ['none'] when both flags are False so the library sees truthy input
    # without actually including subtasks or attachments.
    # Any other non-empty input (e.g. ['none']) produces no matching
    # copy_* parameter and therefore copies nothing.
    include_parts: List[str] = []
    if copy_subtasks:
        include_parts.append("subtasks")
    if copy_attachments:
        include_parts.append("attachments")
    if not include_parts:
        # Sentinel prevents the library's default-fallback. "none" is not a
        # recognized include, so no copy_none=1 is added to the request.
        include_parts = ["none"]
    include_tuple = tuple(include_parts)

    try:
        new_issue = _get_redmine_client().issue.copy(
            issue_id,
            link_original=link_original,
            include=include_tuple,
            **overrides,
        )
        return _issue_to_dict(new_issue, include_custom_fields=True)
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"copying issue {issue_id}",
            {"resource_type": "issue", "resource_id": issue_id},
        )


@offloaded
def _list_issue_relations_action(
    issue_id: Optional[int] = None,
    **_: Any,
) -> Union[List[Dict[str, Any]], Dict[str, Any]]:
    if issue_id is None:
        return {"error": "issue_id is required for action 'list'"}
    try:
        relations = _get_redmine_client().issue_relation.filter(issue_id=issue_id)
        return [_issue_relation_to_dict(r) for r in _iter_capped(relations)]
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"listing relations for issue {issue_id}",
            {"resource_type": "issue", "resource_id": issue_id},
        )


@offloaded
def _create_issue_relation_action(
    issue_id: Optional[int] = None,
    issue_to_id: Optional[int] = None,
    relation_type: Optional[str] = None,
    delay: Optional[int] = None,
    **_: Any,
) -> Dict[str, Any]:
    if issue_id is None:
        return {"error": "issue_id is required for action 'create'"}
    if issue_to_id is None:
        return {"error": "issue_to_id is required for action 'create'"}

    _rt = relation_type if relation_type is not None else "relates"
    if _rt not in _VALID_ISSUE_RELATION_TYPES:
        return {
            "error": (
                f"Invalid relation_type '{_rt}'. Must be one of: "
                f"{', '.join(sorted(_VALID_ISSUE_RELATION_TYPES))}."
            )
        }

    try:
        params: Dict[str, Any] = {
            "issue_id": issue_id,
            "issue_to_id": issue_to_id,
            "relation_type": _rt,
        }
        if delay is not None:
            params["delay"] = delay
        relation = _get_redmine_client().issue_relation.create(**params)
        return _issue_relation_to_dict(relation)
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"creating relation from issue {issue_id} to {issue_to_id}",
            {"resource_type": "issue", "resource_id": issue_id},
        )


@offloaded
def _delete_issue_relation_action(
    relation_id: Optional[int] = None,
    **_: Any,
) -> Dict[str, Any]:
    if relation_id is None:
        return {"error": "relation_id is required for action 'delete'"}

    try:
        _get_redmine_client().issue_relation.delete(relation_id)
        return {"success": True, "deleted_relation_id": relation_id}
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"deleting relation {relation_id}",
            {"resource_type": "relation", "resource_id": relation_id},
        )


@mcp.tool()
@action_dispatch(
    {
        "list": ActionMode.READ,
        "create": ActionMode.WRITE,
        "delete": ActionMode.DELETE,
    }
)
async def manage_issue_relation(
    action: Literal["list", "create", "delete"],
    issue_id: Optional[int] = None,
    issue_to_id: Optional[int] = None,
    relation_id: Optional[int] = None,
    relation_type: Optional[str] = None,
    delay: Optional[int] = None,
) -> Union[List[Dict[str, Any]], Dict[str, Any]]:
    """List, create, or delete a Redmine issue relation.

    Args:
        action: One of: ``list``, ``create``, ``delete``.
        issue_id: Source issue ID. Required for ``list`` and ``create``.
        issue_to_id: Target issue ID. Required for ``create``.
        relation_id: Relation ID. Required for ``delete``.
        relation_type: One of: ``relates``, ``duplicates``, ``duplicated``,
            ``blocks``, ``blocked``, ``precedes``, ``follows``,
            ``copied_to``, ``copied_from``. Defaults to ``relates`` for
            ``create``.
        delay: Delay in days for ``precedes`` / ``follows`` relations.

    Returns:
        ``list``: list of relation dicts.
        ``create``: relation dict.
        ``delete``: ``{"success": True, "deleted_relation_id": ...}``.
        On error: ``{"error": "..."}``.
    """
    return {
        "list": _list_issue_relations_action,
        "create": _create_issue_relation_action,
        "delete": _delete_issue_relation_action,
    }


@mcp.tool()
@offloaded
def list_subtasks(
    issue_id: int,
) -> Union[List[Dict[str, Any]], Dict[str, Any]]:
    """List subtasks (child issues) of a given Redmine issue.

    Retrieves all issues whose ``parent_issue_id`` equals the given
    ``issue_id``. To create a new subtask, use ``create_redmine_issue``
    with the ``parent_issue_id`` field set.

    Args:
        issue_id: ID of the parent issue.

    Returns:
        List of child issue dictionaries. On failure a list containing a
        single dictionary with an ``"error"`` key is returned.
    """
    try:
        # Include closed subtasks as well (status_id=*) to match Redmine's
        # parent/child display.
        children = _get_redmine_client().issue.filter(
            parent_id=issue_id,
            status_id="*",
        )
        return [_issue_to_dict(c) for c in _iter_capped(children)]
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"listing subtasks for issue {issue_id}",
            {"resource_type": "issue", "resource_id": issue_id},
        )


@mcp.tool()
async def delete_redmine_issue(
    issue_id: Optional[int] = None,
    confirm_delete: bool = False,
    confirm_delete_with_children: bool = False,
) -> Dict[str, Any]:
    """Hard-delete an issue via ``DELETE /issues/{id}.json``.

    Issue deletion in Redmine is **irreversible** and cascades to the
    issue's children (subtasks), journals (comments), attachments,
    time entries, and inbound relations from issues that referenced
    it. To prevent accidental destruction, this tool refuses unless
    the caller passes ``confirm_delete=True``; the refusal envelope
    includes a structured ``impact`` preview (counts of cascaded
    items) so a caller can decide whether to proceed.

    If the issue has subtasks, ``confirm_delete=True`` alone is not
    enough -- the tool also requires ``confirm_delete_with_children=True``
    so the cascade-delete of subtasks is opt-in twice. This is the
    case most likely to surprise a caller.

    For other lifecycle operations on an issue, use:

    - ``create_redmine_issue`` to create
    - ``update_redmine_issue`` to edit fields (including status,
      priority, custom fields)
    - ``copy_issue`` to duplicate
    - ``get_redmine_issue`` to read

    Args:
        issue_id: ID of the issue to delete. Must be a positive
            integer.
        confirm_delete: When ``False`` (default), the tool refuses
            and returns an impact preview. Pass ``True`` to actually
            delete.
        confirm_delete_with_children: When the issue has subtasks,
            ``confirm_delete=True`` alone refuses with
            ``CHILDREN_PRESENT``. Pass this flag too to opt in to
            cascade-deleting the subtasks.

    Returns:
        On refusal: an error envelope with ``code``
        (``CONFIRMATION_REQUIRED`` or ``CHILDREN_PRESENT``),
        ``hint``, and ``impact`` (counts of cascaded items).

        On success: ``{"success": True, "deleted_issue_id": N,
        "cascade_deleted": {...counts}}``.

        On 404: ``{"error", "code": "NOT_FOUND", "upstream_status":
        404, "issue_id"}``.

        Blocked in read-only mode (``REDMINE_MCP_READ_ONLY=true``) and in
        no-delete mode (``REDMINE_MCP_DISABLE_DELETE=true``).
    """
    from redminelib.exceptions import ResourceNotFoundError

    if _is_read_only_mode():
        return dict(_READ_ONLY_ERROR)
    if _is_delete_disabled():
        return dict(_DELETE_DISABLED_ERROR)
    await _ensure_cleanup_started()

    if not _is_positive_int(issue_id):
        return {"error": "issue_id must be a positive integer."}

    def _run():
        # Fetch the issue + lightweight cascade hints. Redmine returns all
        # four included collections inline, so the preview costs one request --
        # but only if the payload is what gets read. The resource attributes
        # re-fetch instead: ``relations`` always does, and ``children`` does
        # whenever Redmine omitted the key, which it does for every leaf issue
        # (``render_api_issue_children`` returns early on ``issue.leaf?``).
        # Subtask count stays best-effort: an absent ``children`` key counts as
        # 0 for the preview, which is what the omission means. The actual
        # delete cascades the same way regardless. See _included_list.
        try:
            issue = _get_redmine_client().issue.get(
                issue_id,
                include="journals,attachments,relations,children",
            )
        except ResourceNotFoundError:
            return {
                "error": f"Issue {issue_id} not found.",
                "code": "NOT_FOUND",
                "upstream_status": 404,
                "issue_id": issue_id,
            }
        except Exception as e:
            return _handle_redmine_error(
                e,
                f"fetching issue {issue_id} for delete",
                {"resource_type": "issue", "resource_id": issue_id},
            )

        children = _included_list(issue, "children")
        journals = _included_list(issue, "journals")
        attachments = _included_list(issue, "attachments")
        relations = _included_list(issue, "relations")

        # Redmine has no time_entries include for an issue, so unlike the four
        # counts above this one genuinely needs its own request.
        try:
            time_entries_count: Optional[int] = len(
                list(getattr(issue, "time_entries", None) or [])
            )
        except (ForbiddenError, AuthError):
            # Needs view_time_entries, which reading the issue does not imply.
            # Reported as unknown rather than 0: this previews an irreversible
            # cascade, and 0 would understate it.
            logging.warning(
                "Cannot read time entries for issue %s; reporting the count as "
                "unknown in the delete preview.",
                issue_id,
            )
            time_entries_count = None
        except Exception as e:
            return _handle_redmine_error(
                e,
                f"counting time entries for issue {issue_id}",
                {"resource_type": "issue", "resource_id": issue_id},
            )

        impact: Dict[str, Any] = {
            "issue_id": issue_id,
            "subject": getattr(issue, "subject", ""),
            "children_count": len(children),
            "journals_count": len(journals),
            "attachments_count": len(attachments),
            "relations_count": len(relations),
            "time_entries_count": time_entries_count,
        }

        if not confirm_delete:
            return {
                "error": (
                    f"Refusing to delete issue {issue_id} without "
                    "explicit confirmation."
                ),
                "code": "CONFIRMATION_REQUIRED",
                "hint": (
                    "Issue deletion in Redmine is irreversible and cascades "
                    "to children, journals, attachments, time entries, and "
                    "inbound relations from issues that reference this one. "
                    "Re-invoke with confirm_delete=True to proceed."
                ),
                "impact": impact,
            }

        if children and not confirm_delete_with_children:
            return {
                "error": (
                    f"Refusing to delete issue {issue_id}: it has "
                    f"{len(children)} subtask(s) which would be "
                    "cascade-deleted by Redmine."
                ),
                "code": "CHILDREN_PRESENT",
                "hint": (
                    "Re-invoke with confirm_delete_with_children=True to "
                    "proceed with the cascade, or reassign / delete the "
                    "children first if you want to keep them."
                ),
                "impact": impact,
            }

        try:
            _get_redmine_client().issue.delete(issue_id)
        except ResourceNotFoundError:
            return {
                "error": f"Issue {issue_id} not found.",
                "code": "NOT_FOUND",
                "upstream_status": 404,
                "issue_id": issue_id,
            }
        except Exception as e:
            return _handle_redmine_error(
                e,
                f"deleting issue {issue_id}",
                {"resource_type": "issue", "resource_id": issue_id},
            )

        return {
            "success": True,
            "deleted_issue_id": issue_id,
            "cascade_deleted": impact,
        }

    return await in_thread(_run)


@offloaded
def _add_issue_watcher_action(
    issue_id: Optional[int] = None,
    user_id: Optional[int] = None,
    **_: Any,
) -> Dict[str, Any]:
    if not _is_positive_int(issue_id):
        return {"error": "issue_id must be a positive integer."}
    if not _is_positive_int(user_id):
        return {"error": "user_id must be a positive integer."}

    try:
        issue = _get_redmine_client().issue.get(issue_id)
        issue.watcher.add(user_id)
        return {"success": True, "issue_id": issue_id, "user_id": user_id}
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"adding watcher {user_id} on issue {issue_id}",
            {"resource_type": "issue", "resource_id": issue_id},
        )


@offloaded
def _remove_issue_watcher_action(
    issue_id: Optional[int] = None,
    user_id: Optional[int] = None,
    **_: Any,
) -> Dict[str, Any]:
    if not _is_positive_int(issue_id):
        return {"error": "issue_id must be a positive integer."}
    if not _is_positive_int(user_id):
        return {"error": "user_id must be a positive integer."}

    try:
        issue = _get_redmine_client().issue.get(issue_id)
        issue.watcher.remove(user_id)
        return {"success": True, "issue_id": issue_id, "user_id": user_id}
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"removing watcher {user_id} on issue {issue_id}",
            {"resource_type": "issue", "resource_id": issue_id},
        )


@mcp.tool()
@action_dispatch(
    {
        "add": ActionMode.WRITE,
        "remove": ActionMode.WRITE,
    }
)
async def manage_issue_watcher(
    action: Literal["add", "remove"],
    issue_id: int,
    user_id: int,
) -> Dict[str, Any]:
    """Add or remove a watcher on a Redmine issue. Requires Redmine 2.3.0+.

    Args:
        action: One of: ``add``, ``remove``.
        issue_id: ID of the issue.
        user_id: ID of the user to add or remove as a watcher.

    Returns:
        ``{"success": True, "issue_id": ..., "user_id": ...}`` on success.
        On error: ``{"error": "..."}``.
    """
    return {
        "add": _add_issue_watcher_action,
        "remove": _remove_issue_watcher_action,
    }


@offloaded
def _edit_issue_note_action(
    journal_id: Optional[int] = None,
    notes: Optional[str] = None,
    private_notes: Optional[bool] = None,
    notes_upload_id: Optional[str] = None,
    notes_edits: Optional[List[Dict[str, str]]] = None,
    notes_expected_sha256: Optional[str] = None,
    issue_id: Optional[int] = None,
    **_: Any,
) -> Dict[str, Any]:
    sources = [
        name
        for name, given in (
            ("notes", notes is not None),
            ("notes_upload_id", bool(notes_upload_id)),
            ("notes_edits", notes_edits is not None),
        )
        if given
    ]
    if not sources:
        staged = (
            "notes_upload_id for a note staged with create_upload_ticket, "
            if _public_base_url() is not None
            else ""
        )
        return {
            "error": (
                f"action 'edit' needs the new text: notes, {staged}or "
                "notes_edits to change part of a long one in place."
            )
        }
    if len(sources) > 1:
        return {
            "error": ("Set the note one way at a time; got " + ", ".join(sources) + ".")
        }

    from_upload = bool(notes_upload_id)
    if from_upload:
        # Already in a worker thread, so the blocking form of the lookup.
        staged, staged_error = _text_from_staged_upload(
            notes_upload_id, "notes", owner=resolve_staged_upload_owner_blocking()
        )
        if staged_error is not None:
            return staged_error
        notes = staged

    from_edits = notes_edits is not None
    if from_edits:
        # Patching needs the note as it stands, and Redmine serves no endpoint
        # for a single journal -- `GET /issues/:id?include=journals` is the
        # only way to read one. Hence the extra id, asked for only here (#317).
        if issue_id is None:
            return {
                "error": (
                    "notes_edits needs issue_id as well: patching reads the "
                    "note first, and Redmine offers no endpoint for a single "
                    "journal -- it can only be read through its issue."
                )
            }
        try:
            issue = _get_redmine_client().issue.get(issue_id, include="journals")
        except Exception as exc:  # noqa: BLE001 - surfaced as an error dict
            return _handle_redmine_error(
                exc,
                f"reading issue {issue_id} to patch journal {journal_id}",
                {"resource_type": "issue", "resource_id": issue_id},
            )

        current = None
        for journal in _included_resources(issue, "journals"):
            if getattr(journal, "id", None) == journal_id:
                current = getattr(journal, "notes", "") or ""
                break
        if current is None:
            # Covers "no such journal" and "not on this issue" alike, and
            # deliberately does not claim the journal does not exist: a
            # private note is absent from this response entirely without the
            # "View private notes" permission, so a real id can still be
            # missing here.
            return {
                "error": (
                    f"Journal {journal_id} is not among the journals of issue "
                    f"{issue_id} that are visible to you, so nothing was "
                    "changed. Check that both ids belong together -- and note "
                    "that a private note does not appear at all without the "
                    "'View private notes' permission, so a journal that "
                    "exists can still be unreachable here."
                )
            }

        patched, patch_error = _apply_text_edits(
            current, notes_edits, notes_expected_sha256, "notes"
        )
        if patch_error is not None:
            return patch_error
        notes = patched

    # Redmine destroys a journal whose text is cleared when it carries no
    # field changes, so an edit to blank text is a delete in disguise.
    if not (notes or "").strip() and _is_delete_disabled():
        return {
            **_DELETE_DISABLED_ERROR,
            "hint": (
                "Clearing a note's text makes Redmine delete the note, so "
                "an edit to empty text is refused while deletes are disabled."
            ),
        }

    try:
        params: Dict[str, Any] = {"notes": notes}
        if private_notes is not None:
            params["private_notes"] = bool(private_notes)
        _get_redmine_client().issue_journal.update(journal_id, **params)
        result: Dict[str, Any] = {
            "success": True,
            "journal_id": journal_id,
            "private_notes": (
                bool(private_notes) if private_notes is not None else None
            ),
        }
        if from_upload or from_edits:
            # A note that arrived as a file, or was changed in place, is one
            # the caller never wrote out,
            # so echoing it back would put the whole thing in the conversation
            # after all -- the cost this route exists to avoid (#317).
            result["notes_length"] = len(notes)
            result["notes_sha256"] = hashlib.sha256(notes.encode("utf-8")).hexdigest()
        else:
            result["notes"] = notes
        return result
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"editing journal {journal_id}",
            {"resource_type": "journal", "resource_id": journal_id},
        )


@offloaded
def _set_private_issue_note_action(
    journal_id: Optional[int] = None,
    is_private: Optional[bool] = None,
    **_: Any,
) -> Dict[str, Any]:
    if is_private is None:
        return {"error": "is_private is required for action 'set_private'"}
    try:
        _get_redmine_client().issue_journal.update(
            journal_id, private_notes=bool(is_private)
        )
        return {
            "success": True,
            "journal_id": journal_id,
            "private_notes": bool(is_private),
        }
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"updating privacy of journal {journal_id}",
            {"resource_type": "journal", "resource_id": journal_id},
        )


@mcp.tool()
@action_dispatch(
    {
        "edit": ActionMode.WRITE,
        "set_private": ActionMode.WRITE,
    }
)
async def manage_issue_note(
    action: Literal["edit", "set_private"],
    journal_id: int,
    notes: Optional[str] = None,
    private_notes: Optional[bool] = None,
    is_private: Optional[bool] = None,
    notes_upload_id: Optional[str] = None,
    notes_edits: Optional[List[Dict[str, str]]] = None,
    notes_expected_sha256: Optional[str] = None,
    issue_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Edit text or toggle privacy of a Redmine journal (issue note).

    Both actions are writes and are blocked in read-only mode.

    Args:
        action: One of: ``edit``, ``set_private``.
        journal_id: ID of the journal entry (required for both actions).
        notes: New notes text for ``edit``; may be an empty string to clear
            the note. Mutually exclusive with ``notes_upload_id``, and one
            of the two is required.
        notes_upload_id: Take the new note from a file staged with
            ``create_upload_ticket``, decoded as UTF-8. Available when
            ``create_upload_ticket`` is listed, and then **preferred for a
            long note**: the text travels from disk to this server instead
            of being written out into this argument, which is slow for a
            long one and drops characters. The response then reports
            ``notes_length`` and ``notes_sha256`` rather than echoing the
            note back, since echoing it would put the whole thing in the
            conversation after all.
        notes_edits: Change part of a long note in place instead of
            sending the whole thing: a list of ``{"find": ..., "replace":
            ...}``, applied in order on this server. Each ``find`` must
            occur exactly once in the note as it stands after the preceding
            edits; zero matches or several refuse the whole call and change
            nothing. Requires ``issue_id``, and is mutually exclusive with
            ``notes`` and ``notes_upload_id``.
        notes_expected_sha256: The hex digest the note had when it was read
            -- echo back the ``notes_sha256`` that ``get_redmine_issue``
            and ``get_private_notes`` report on each journal; do not hash
            the ``notes`` you read, since they are wrapped in boundary tags
            whose id changes on every call. Checked before any edit is
            applied, and a mismatch refuses the call instead of overwriting
            whatever changed in between.
        issue_id: The issue the journal belongs to. **Required with
            ``notes_edits`` and ignored otherwise**: patching reads the note
            first, and Redmine offers no endpoint for a single journal, so
            it can only be read through its issue. A ``journal_id`` that is
            not among that issue's visible journals is refused and nothing
            is written.
        private_notes: Optionally toggle private flag during ``edit``.
        is_private: Required for ``set_private`` -- ``True`` to mark
            private, ``False`` to make public.

    Returns:
        ``edit``: ``{"success": True, "journal_id": ..., "notes": ...,
        "private_notes": ...}``, or with ``notes_upload_id`` or
        ``notes_edits``
        ``{"success": True, "journal_id": ..., "notes_length": ...,
        "notes_sha256": ..., "private_notes": ...}``.
        ``set_private``: ``{"success": True, "journal_id": ...,
        "private_notes": <bool>}``.
        On error: ``{"error": "..."}``.
    """
    return {
        "edit": _edit_issue_note_action,
        "set_private": _set_private_issue_note_action,
    }


@mcp.tool()
@offloaded
def get_private_notes(
    issue_id: int, include_journal_values: bool = False
) -> List[Dict[str, Any]]:
    """Retrieve only the private notes/journals of a Redmine issue.

    Fetches the issue's journals and filters for entries where
    ``private_notes`` is true. The authenticated user must have the
    "View private notes" permission for non-empty results.

    Args:
        issue_id: ID of the issue.
        include_journal_values: Return the before/after text of any field
            changes on these journals in full rather than by length. See
            ``get_redmine_issue`` for why the default is ``False``.

    Returns:
        List of private journal dictionaries, each containing ``id``,
        ``user``, ``notes``, ``created_on``, and ``private_notes: true``.
        On failure a list with a single ``"error"`` dict is returned.
    """
    try:
        issue = _get_redmine_client().issue.get(issue_id, include="journals")
        private: List[Dict[str, Any]] = []
        for journal in _included_resources(issue, "journals"):
            if not bool(getattr(journal, "private_notes", False)):
                continue
            # Skip entries with no notes body (private detail-only records).
            if not getattr(journal, "notes", ""):
                continue
            private.append(
                _journal_to_dict(
                    journal,
                    include_private_flag=True,
                    include_journal_values=include_journal_values,
                )
            )
        return private
    except Exception as e:
        return [
            _handle_redmine_error(
                e,
                f"fetching private notes for issue {issue_id}",
                {"resource_type": "issue", "resource_id": issue_id},
            )
        ]


@offloaded
def _list_issue_categories_action(
    project_id: Optional[Union[str, int]] = None,
    **_: Any,
) -> Union[List[Dict[str, Any]], Dict[str, Any]]:
    if project_id is None:
        return {"error": "project_id is required for action 'list'"}
    try:
        categories = _get_redmine_client().issue_category.filter(project_id=project_id)
        return [_issue_category_to_dict(c) for c in _iter_capped(categories)]
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"listing issue categories for project {project_id}",
            {"resource_type": "project", "resource_id": project_id},
        )


@offloaded
def _create_issue_category_action(
    project_id: Optional[Union[str, int]] = None,
    name: Optional[str] = None,
    assigned_to_id: Optional[int] = None,
    **_: Any,
) -> Dict[str, Any]:
    if project_id is None:
        return {"error": "project_id is required for action 'create'"}
    if not name or not name.strip():
        return {"error": "Category 'name' is required."}

    try:
        params: Dict[str, Any] = {
            "project_id": project_id,
            "name": name.strip(),
        }
        if assigned_to_id is not None:
            params["assigned_to_id"] = assigned_to_id
        category = _get_redmine_client().issue_category.create(**params)
        return _issue_category_to_dict(category)
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"creating issue category in project {project_id}",
            {"resource_type": "project", "resource_id": project_id},
        )


@offloaded
def _update_issue_category_action(
    category_id: Optional[int] = None,
    name: Optional[str] = None,
    assigned_to_id: Optional[int] = None,
    **_: Any,
) -> Dict[str, Any]:
    if category_id is None:
        return {"error": "category_id is required for action 'update'"}

    update_params: Dict[str, Any] = {}
    if name is not None:
        stripped = name.strip()
        if not stripped:
            return {"error": "Category 'name' cannot be empty."}
        update_params["name"] = stripped
    if assigned_to_id is not None:
        update_params["assigned_to_id"] = assigned_to_id

    if not update_params:
        return {"error": "No fields provided for update."}

    try:
        client = _get_redmine_client()
        client.issue_category.update(category_id, **update_params)
        updated = client.issue_category.get(category_id)
        return _issue_category_to_dict(updated)
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"updating issue category {category_id}",
            {"resource_type": "issue_category", "resource_id": category_id},
        )


@offloaded
def _delete_issue_category_action(
    category_id: Optional[int] = None,
    reassign_to_id: Optional[int] = None,
    **_: Any,
) -> Dict[str, Any]:
    if category_id is None:
        return {"error": "category_id is required for action 'delete'"}

    try:
        params: Dict[str, Any] = {}
        if reassign_to_id is not None:
            params["reassign_to_id"] = reassign_to_id
        _get_redmine_client().issue_category.delete(category_id, **params)
        return {
            "success": True,
            "deleted_category_id": category_id,
            "reassigned_to_id": reassign_to_id,
        }
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"deleting issue category {category_id}",
            {"resource_type": "issue_category", "resource_id": category_id},
        )


@mcp.tool()
@action_dispatch(
    {
        "list": ActionMode.READ,
        "create": ActionMode.WRITE,
        "update": ActionMode.WRITE,
        "delete": ActionMode.DELETE,
    }
)
async def manage_issue_category(
    action: Literal["list", "create", "update", "delete"],
    project_id: Optional[Union[str, int]] = None,
    category_id: Optional[int] = None,
    name: Optional[str] = None,
    assigned_to_id: Optional[int] = None,
    reassign_to_id: Optional[int] = None,
) -> Union[List[Dict[str, Any]], Dict[str, Any]]:
    """List, create, update, or delete a Redmine issue category.

    Args:
        action: One of: ``list``, ``create``, ``update``, ``delete``.
        project_id: Project ID or identifier. Required for ``list`` and
            ``create``.
        category_id: Category ID. Required for ``update`` and ``delete``.
        name: Category name. Required for ``create``, optional for
            ``update`` (cannot be blank).
        assigned_to_id: Default assignee user ID. Optional for ``create``
            and ``update``.
        reassign_to_id: Reassign existing issues to this category ID on
            ``delete``. Optional.

    Returns:
        ``list``: list of category dicts.
        ``create``/``update``: category dict.
        ``delete``: ``{"success": True, "deleted_category_id": ...,
        "reassigned_to_id": ...}``.
        On error: ``{"error": "..."}``.
    """
    return {
        "list": _list_issue_categories_action,
        "create": _create_issue_category_action,
        "update": _update_issue_category_action,
        "delete": _delete_issue_category_action,
    }
