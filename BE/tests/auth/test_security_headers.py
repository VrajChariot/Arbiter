from app.main import app
from app.security.headers import SecurityHeadersMiddleware


async def test_json_api_gets_full_header_set(client):
    r = await client.get("/api/auth/me")
    assert r.status_code == 401
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["content-security-policy"] == "default-src 'none'; frame-ancestors 'none'"
    assert r.headers["cache-control"] == "no-store"


async def test_non_json_response_gets_baseline_without_csp(client):
    # The OpenAPI docs are HTML; the locked-down CSP must not break them.
    r = await client.get("/docs")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert "content-security-policy" not in r.headers


def test_middleware_is_registered():
    assert any(m.cls is SecurityHeadersMiddleware for m in app.user_middleware)
