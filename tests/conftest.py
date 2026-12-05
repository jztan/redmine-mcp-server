"""
Configuration file for pytest.

This file configures pytest markers and test settings for the Redmine MCP server tests.
"""

import os
import sys

import pytest


def _integration_run() -> bool:
    """True only when the invocation explicitly targets integration tests.

    Unit runs use ``-m "not integration"`` and the release/full run uses no
    marker; both must be hermetic. The integration-only run (``-m integration``)
    needs the developer's real ``.env`` config, so we leave it alone.
    """
    argv = sys.argv
    for i, arg in enumerate(argv):
        if arg == "-m" and i + 1 < len(argv):
            return argv[i + 1].strip() == "integration"
        if arg.startswith("-m") and len(arg) > 2:
            return arg[2:].strip() == "integration"
    return False


# Hermeticity guard (must run before any test module imports _client).
#
# A developer's local ``.env`` can define REDMINE_URL + credentials that point
# at a running Redmine. _client loads ``.env`` at import via load_dotenv() and
# re-runs it on every importlib.reload(), so simply deleting these vars in a
# fixture does not hold: the next reload re-adds them. python-dotenv defaults to
# override=False, so pre-seeding the vars as empty strings here makes every
# load_dotenv() a no-op for them. Empty strings read as "unconfigured" by both
# _build_legacy_client() and the /health probe (all checks are truthy tests),
# which is exactly what the unit tests assume.
#
# The address and transport vars get the same treatment, so whether
# create_upload_ticket is listed (#480) and what URLs look like do not depend
# on the PUBLIC_HOST/SERVER_HOST in a developer's .env. A blank PUBLIC_HOST
# reads as unset; tests that need an address set one themselves.
if not _integration_run():
    for _var in (
        "REDMINE_URL",
        "REDMINE_API_KEY",
        "REDMINE_USERNAME",
        "REDMINE_PASSWORD",
        "PUBLIC_HOST",
        "SERVER_HOST",
        "REDMINE_MCP_TRANSPORT",
    ):
        os.environ[_var] = ""


def pytest_configure(config):
    """Configure pytest with custom markers."""
    config.addinivalue_line(
        "markers",
        "integration: mark tests as integration tests (require Redmine)",
    )
    config.addinivalue_line(
        "markers",
        "unit: mark tests as unit tests (use mocks, no external dependencies)",
    )


@pytest.fixture(scope="session", autouse=True)
def setup_test_environment():
    """Set up test environment before running tests."""
    import os
    import sys

    # Add src to Python path if not already there
    src_path = os.path.join(os.path.dirname(__file__), "..", "src")
    if src_path not in sys.path:
        sys.path.insert(0, src_path)

    # Set test environment variable
    os.environ["TESTING"] = "true"

    yield

    # Cleanup after tests
    if "TESTING" in os.environ:
        del os.environ["TESTING"]


@pytest.fixture
def mock_env_vars(monkeypatch):
    """Fixture to mock environment variables for testing."""
    monkeypatch.setenv("REDMINE_URL", "https://test-redmine.example.com")
    monkeypatch.setenv("REDMINE_USERNAME", "test_user")
    monkeypatch.setenv("REDMINE_PASSWORD", "test_password")
    monkeypatch.setenv("SERVER_HOST", "0.0.0.0")
    monkeypatch.setenv("SERVER_PORT", "8000")


@pytest.fixture
def mock_api_key_env(monkeypatch):
    """Fixture to mock API key authentication environment."""
    monkeypatch.setenv("REDMINE_URL", "https://test-redmine.example.com")
    monkeypatch.setenv("REDMINE_API_KEY", "test_api_key_12345")
    monkeypatch.setenv("SERVER_HOST", "0.0.0.0")
    monkeypatch.setenv("SERVER_PORT", "8000")
    # Remove username/password if they exist
    monkeypatch.delenv("REDMINE_USERNAME", raising=False)
    monkeypatch.delenv("REDMINE_PASSWORD", raising=False)


@pytest.fixture(autouse=True)
def _reset_legacy_client_cache_between_tests():
    """Keep the per-thread legacy client cache from leaking across tests.

    Tests patch ``_client._legacy_client`` to None to force a rebuild. Without
    this, a client cached in a worker thread by an earlier test would be
    returned instead (issue #216).
    """
    from redmine_mcp_server import _client

    _client._reset_legacy_client_cache()
    yield
    _client._reset_legacy_client_cache()


@pytest.fixture(autouse=True)
def _restore_mcp_transforms():
    """Undo the visibility transforms a test adds to the shared FastMCP server.

    ``mcp.enable``/``mcp.disable`` append a transform on every call and never
    drop one, and each lookup walks the whole chain recursively. Production
    applies plugin visibility once at startup, but the suite applies it (and
    reloads ``main``, which applies it again) hundreds of times, so without
    this the chain outgrows Python's recursion limit once enough plugin
    families exist. Skipped until ``server`` is imported so cold-start import
    tests still see a fresh interpreter state.
    """
    server = sys.modules.get("redmine_mcp_server.server")
    mcp = getattr(server, "mcp", None)
    saved = list(mcp._transforms) if mcp is not None else None
    yield
    if mcp is not None:
        mcp._transforms[:] = saved


@pytest.fixture(autouse=True)
def _reset_stdio_runtime():
    """Forget a stdio run a test started (#480).

    The flag is process-wide; left set, every later address check answers
    "none" and URL-mode tests fail far from the cause.
    """
    yield
    from redmine_mcp_server._env import _reset_stdio_runtime as _reset

    _reset()


@pytest.fixture
def all_plugin_tools_visible():
    """Re-enable every plugin family on the shared FastMCP instance.

    Importing ``redmine_mcp_server.main`` applies plugin visibility with the
    unit-suite environment (all flags off), which hides plugin tools from
    ``list_tools()``, and with no address configured it hides
    ``create_upload_ticket`` too. Tests that enumerate the full surface use
    this fixture
    so their result does not depend on which test imported main first.
    """
    from redmine_mcp_server import server as _server
    from redmine_mcp_server._address_visibility import enable_address_gated_tools
    from redmine_mcp_server._plugin_visibility import enable_all_plugin_tools

    enable_all_plugin_tools(_server.mcp)
    enable_address_gated_tools(_server.mcp)
    yield


@pytest.fixture(autouse=True)
def _offline_text_formatting(monkeypatch):
    """Keep text-formatting detection off the network (#440).

    ``tools/list`` resolves the formatting; in ``auto`` mode that would fetch
    an issue page from whatever REDMINE_URL a test patched in. Every test
    gets a fresh resolver whose detector always fails, so results default
    to ``unknown`` and nothing is cached across tests. Tests of detection
    itself build their own resolver.
    """
    from redmine_mcp_server import _text_formatting

    async def _never_detects(cred, *, base_url):
        return None

    monkeypatch.delenv("REDMINE_TEXT_FORMATTING", raising=False)
    monkeypatch.setattr(
        _text_formatting,
        "RESOLVER",
        _text_formatting.TextFormattingResolver(detector=_never_detects),
    )
    yield
