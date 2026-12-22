from __future__ import annotations

from app.capabilities.governance.events.webhooks import _pinned_target


def test_pinned_target_uses_validated_ip_and_preserves_host_and_sni() -> None:
    target, headers, extensions = _pinned_target(
        "https://api.example.test:8443/hook?x=1#frag", ["93.184.216.34"]
    )
    assert target == "https://93.184.216.34:8443/hook?x=1"
    assert headers == {"Host": "api.example.test:8443"}
    assert extensions == {"sni_hostname": "api.example.test"}

    default_target, default_headers, default_ext = _pinned_target(
        "https://api.example.test/hook", ["93.184.216.34"]
    )
    assert default_target == "https://93.184.216.34/hook"
    assert default_headers == {"Host": "api.example.test"}
    assert default_ext == {"sni_hostname": "api.example.test"}


def test_pinned_target_keeps_literal_ip_and_unresolved_url_unchanged() -> None:
    assert _pinned_target("http://127.0.0.1:8080/hook", ["127.0.0.1"])[0] == "http://127.0.0.1:8080/hook"
    assert _pinned_target("https://api.example.test/hook", []) == (
        "https://api.example.test/hook",
        {},
        {},
    )
