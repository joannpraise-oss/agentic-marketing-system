import pytest


def preflight(client, origin):
    return client.options("/me", headers={
        "Origin": origin,
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization",
    })


@pytest.mark.parametrize("origin", [
    "https://app.brkeven.com", "https://brkeven.com", "https://www.brkeven.com", "http://localhost:5173",
])
def test_brkeven_sites_are_allowed(client, origin):
    resp = preflight(client, origin)

    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == origin


def test_the_retired_vercel_ui_is_refused(client):
    resp = preflight(client, "https://agentic-marketing-ui.vercel.app")

    assert resp.status_code == 400
    assert "access-control-allow-origin" not in resp.headers
