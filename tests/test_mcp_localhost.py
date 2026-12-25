"""`localhost` MCP servers are reached over 127.0.0.1 (no 2 s wait on a refused ::1)."""

import socket

from litetui import mcp_client


def test_localhost_goes_over_ipv4_when_something_listens_there():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    server = mcp_client.HTTPMCPServer("x", {"url": f"http://localhost:{port}/mcp"}, None, None)
    try:
        assert server._connect_url() == f"http://127.0.0.1:{port}/mcp"
    finally:
        srv.close()
    other = mcp_client.HTTPMCPServer("x", {"url": "http://example.invalid/mcp"}, None, None)
    assert other._connect_url() == "http://example.invalid/mcp"
    gone = mcp_client.HTTPMCPServer("x", {"url": f"http://localhost:{port}/mcp"}, None, None)
    assert gone._connect_url() == f"http://localhost:{port}/mcp"      # nothing there: unchanged
