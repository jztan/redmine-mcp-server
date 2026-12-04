"""fastmcp listen streams are off: the server never publishes list changes."""

from redmine_mcp_server.server import mcp


def _caps(protocol_version):
    # The options fastmcp itself passes when it answers a client.
    server = mcp._mcp_server
    return server.get_capabilities(
        server.notification_options, {}, protocol_version=protocol_version
    )


def test_listen_streams_off():
    # Read the real server object: the fastmcp setting is process-wide and
    # only takes effect when an instance is built.
    assert mcp._mcp_server.subscriptions is None


def test_modern_protocol_advertises_no_list_changes():
    caps = _caps("2026-07-28")
    assert caps.tools.list_changed is False
    assert caps.prompts.list_changed is False
    assert caps.resources.list_changed is False
    assert caps.resources.subscribe is False


def test_handshake_protocol_unchanged():
    # fastmcp advertises listChanged to handshake-era clients regardless of
    # the listen setting; pinned so a change there is noticed.
    caps = _caps("2025-11-25")
    assert caps.tools.list_changed is True
    assert caps.resources.subscribe is False
