"""The settings panel: who gets in, what it saves, and what a save changes."""

from __future__ import annotations

import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from tars import admin as admin_module
from tars.config import (
    AudioConfig,
    Config,
    DeviceConfig,
    MemoryConfig,
    PersonaConfig,
    ProviderConfig,
    ServerConfig,
)
from tars.server import Gateway

PASSWORD = "correct horse"
H = {"X-TARS-Admin": "1"}

SWITCHES = {
    "desk_lamp": {"entity_id": "light.desk", "description": "The desk lamp.", "brightness": True},
}


def make_config(tmp_path, home: dict | None = None) -> Config:
    remote = {"base_url": "http://llm.invalid/v1", "model": "m", "api_key": "k"}
    return Config(
        server=ServerConfig(),
        audio=AudioConfig(),
        persona=PersonaConfig(humor=75, honesty=90, language="en"),
        asr=ProviderConfig(provider="openai_compatible", options=dict(remote)),
        llm=ProviderConfig(provider="openai_compatible", options=dict(remote)),
        tts=ProviderConfig(provider="edge", options={"effects": {"enabled": False}}),
        memory=MemoryConfig(path=str(tmp_path / "data" / "tars.db")),
        device=DeviceConfig(),
        root=tmp_path,
        home_assistant=home or {},
        router={"base_url": "http://llm.invalid/v1", "model": "r", "api_key": "k"},
    )


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("TARS_ADMIN_PASSWORD", PASSWORD)
    monkeypatch.setenv("HA_TOKEN", "ha-secret")
    monkeypatch.setattr(admin_module, "FAIL_DELAY", 0)

    async def no_check(self) -> None:
        return None

    monkeypatch.setattr(Gateway, "_check_home", no_check)


async def client_for(gateway: Gateway) -> TestClient:
    client = TestClient(TestServer(gateway.http_app()))
    await client.start_server()
    return client


async def logged_in(gateway: Gateway) -> TestClient:
    client = await client_for(gateway)
    r = await client.post("/admin/api/login", json={"password": PASSWORD}, headers=H)
    assert r.status == 200
    return client


@pytest.fixture
async def gateway(tmp_path, env):
    g = Gateway(make_config(tmp_path))
    yield g
    await g.aclose()


# ------------------------------------------------------------------ access


async def test_without_a_password_the_panel_does_not_exist(tmp_path, monkeypatch):
    monkeypatch.delenv("TARS_ADMIN_PASSWORD", raising=False)
    g = Gateway(make_config(tmp_path))
    client = await client_for(g)
    try:
        assert (await client.get("/admin/")).status == 404
        assert (await client.get("/admin/api/status")).status == 404
        # And /debug stays as open as it always was.
        assert (await client.get("/debug/persona")).status == 200
    finally:
        await client.close()
        await g.aclose()


async def test_the_api_needs_a_login(gateway):
    client = await client_for(gateway)
    try:
        assert (await client.get("/admin/")).status == 200
        assert (await client.get("/admin/api/status")).status == 401
        bad = await client.post("/admin/api/login", json={"password": "nope"}, headers=H)
        assert bad.status == 401
        assert (await client.get("/admin/api/status")).status == 401
    finally:
        await client.close()


async def test_a_login_opens_the_api_and_a_logout_closes_it(gateway):
    client = await logged_in(gateway)
    try:
        assert (await client.get("/admin/api/status")).status == 200
        await client.post("/admin/api/logout", headers=H)
        assert (await client.get("/admin/api/status")).status == 401
    finally:
        await client.close()


async def test_a_write_without_the_panel_header_is_refused(gateway):
    client = await logged_in(gateway)
    try:
        r = await client.put("/admin/api/persona", json={"humor": 10})
        assert r.status == 403
        r = await client.put(
            "/admin/api/persona", json={"humor": 10},
            headers={**H, "Origin": "http://evil.example"},
        )
        assert r.status == 403
        assert gateway.persona.humor == 75
    finally:
        await client.close()


async def test_repeated_wrong_passwords_lock_the_address_out(gateway):
    client = await client_for(gateway)
    try:
        for _ in range(admin_module.LOGIN_FAILURES):
            await client.post("/admin/api/login", json={"password": "x"}, headers=H)
        r = await client.post("/admin/api/login", json={"password": PASSWORD}, headers=H)
        assert r.status == 429
    finally:
        await client.close()


async def test_debug_endpoints_need_the_password_once_it_is_set(gateway):
    client = await client_for(gateway)
    try:
        assert (await client.get("/debug/persona")).status == 401
        r = await client.get("/debug/persona", headers={"Authorization": f"Bearer {PASSWORD}"})
        assert r.status == 200
        # The OTA route the boards use is not behind it.
        assert (await client.get("/xiaozhi/ota/")).status == 200
    finally:
        await client.close()


# ----------------------------------------------------------------- persona


async def test_a_saved_persona_survives_a_restart(tmp_path, env):
    g = Gateway(make_config(tmp_path))
    client = await logged_in(g)
    try:
        r = await client.put("/admin/api/persona", json={"style": "calm"}, headers=H)
        assert (await r.json())["humor"] == 20
        r = await client.put("/admin/api/persona", json={"humor": 35, "language": "auto"}, headers=H)
        assert r.status == 200
    finally:
        await client.close()
        await g.aclose()

    again = Gateway(make_config(tmp_path))
    try:
        assert (again.persona.style, again.persona.humor) == ("calm", 35)
        assert again.config.persona.language == "auto"
    finally:
        await again.aclose()


async def test_reset_returns_to_config_yaml(gateway):
    client = await logged_in(gateway)
    try:
        await client.put("/admin/api/persona", json={"style": "calm", "language": "pl"}, headers=H)
        r = await client.delete("/admin/api/persona", headers=H)
        state = await r.json()
        assert (state["style"], state["humor"], state["language"]) == ("classic", 75, "en")
        assert state["saved"] is False
        assert gateway.config.persona.language == "en"
    finally:
        await client.close()


async def test_an_unknown_language_is_refused(gateway):
    client = await logged_in(gateway)
    try:
        r = await client.put("/admin/api/persona", json={"language": "klingon"}, headers=H)
        assert r.status == 400
    finally:
        await client.close()


async def test_preview_returns_audio_for_the_browser(gateway, monkeypatch):
    class FakeTTS:
        async def synthesize(self, text, language=None):
            return b"encoded"

        async def aclose(self):
            pass

    async def fake_transcode(data, *, sample_rate, filter_chain=None):
        return b"\x00\x00" * 480

    gateway.tts = FakeTTS()
    monkeypatch.setattr(admin_module, "transcode", fake_transcode)
    client = await logged_in(gateway)
    try:
        r = await client.post("/admin/api/preview", json={"text": "Hello."}, headers=H)
        assert r.status == 200
        assert r.content_type == "audio/wav"
        assert (await r.read())[:4] == b"RIFF"
    finally:
        await client.close()


# ------------------------------------------------------------------ memory


async def test_memory_can_be_read_and_forgotten(gateway):
    await gateway.memory.append("aa:bb", "user", "Remember the blue mug.")
    await gateway.memory.append("aa:bb", "assistant", "Noted.")
    client = await logged_in(gateway)
    try:
        listing = await (await client.get("/admin/api/memory")).json()
        assert [d["device_id"] for d in listing["devices"]] == ["aa:bb"]
        rows = (await (await client.get("/admin/api/memory/aa:bb")).json())["rows"]
        assert [r["role"] for r in rows] == ["user", "assistant"]
        r = await client.delete("/admin/api/memory/aa:bb", headers=H)
        assert (await r.json())["removed"] == 2
    finally:
        await client.close()


async def test_aliases_are_saved_and_used_by_new_sessions(tmp_path, env):
    g = Gateway(make_config(tmp_path))
    client = await logged_in(g)
    try:
        r = await client.put("/admin/api/aliases", json={"aliases": {"deck": "board"}}, headers=H)
        assert r.status == 200
        assert g.config.memory.memory_id("DECK") == "board"
        bad = await client.put("/admin/api/aliases", json={"aliases": {"deck": "deck"}}, headers=H)
        assert bad.status == 400
    finally:
        await client.close()
        await g.aclose()
    again = Gateway(make_config(tmp_path))
    try:
        assert again.config.memory.aliases == {"deck": "board"}
    finally:
        await again.aclose()


# ---------------------------------------------------------- home assistant


async def test_a_saved_allowlist_switches_the_house_on_without_storing_the_token(tmp_path, env):
    g = Gateway(make_config(tmp_path))
    assert g.home is None
    client = await logged_in(g)
    try:
        r = await client.put(
            "/admin/api/home",
            json={"enabled": True, "base_url": "http://ha.invalid:8123", "switches": SWITCHES},
            headers=H,
        )
        state = await r.json()
        assert r.status == 200, state
        assert state["enabled"] and state["router"]
        assert "desk_lamp" in g.persona.house_devices
        assert g.home.token == "ha-secret"
        assert "ha-secret" not in json.dumps(state)
        assert "ha-secret" not in (tmp_path / "data" / "settings.json").read_text()
    finally:
        await client.close()
        await g.aclose()

    again = Gateway(make_config(tmp_path))
    try:
        assert again.home is not None and "desk_lamp" in again.home.switches
    finally:
        await again.aclose()


async def test_an_invalid_allowlist_changes_nothing(gateway):
    client = await logged_in(gateway)
    try:
        r = await client.put(
            "/admin/api/home",
            json={
                "base_url": "http://ha.invalid:8123",
                "switches": SWITCHES,
                "sensors": {"desk_lamp": {"entity_id": "sensor.x", "description": "x"}},
            },
            headers=H,
        )
        assert r.status == 400
        assert "used twice" in (await r.json())["error"]
        assert gateway.home is None
        assert gateway.settings.get("home_assistant") is None
    finally:
        await client.close()


async def test_house_control_without_a_token_is_refused(gateway, monkeypatch):
    monkeypatch.delenv("HA_TOKEN")
    client = await logged_in(gateway)
    try:
        r = await client.put(
            "/admin/api/home",
            json={"base_url": "http://ha.invalid:8123", "switches": SWITCHES},
            headers=H,
        )
        assert r.status == 400
    finally:
        await client.close()


async def test_broken_saved_settings_fall_back_to_config_yaml(tmp_path, env):
    data = tmp_path / "data"
    data.mkdir()
    (data / "settings.json").write_text(
        json.dumps({"home_assistant": {"base_url": "http://ha.invalid", "switches": {"x": {}}}})
    )
    g = Gateway(make_config(tmp_path))
    try:
        assert g.home is None
    finally:
        await g.aclose()


async def test_entities_are_offered_in_the_right_table(gateway, monkeypatch):
    class FakeClient:
        async def list_states(self, domains):
            assert "light" in domains and "automation" not in domains
            return [
                {"entity_id": "light.desk", "attributes": {"friendly_name": "Desk Lamp",
                                                           "supported_color_modes": ["hs"]}},
                {"entity_id": "light.bar", "attributes": {"supported_color_modes": ["brightness"]}},
                {"entity_id": "cover.big", "attributes": {"friendly_name": "Big blind"}},
            ]

        async def aclose(self):
            pass

    monkeypatch.setattr(admin_module, "build_home", lambda raw: FakeClient())
    client = await logged_in(gateway)
    try:
        r = await client.post("/admin/api/home/entities", json={"base_url": "http://ha.invalid"}, headers=H)
        found = {e["entity_id"]: e for e in (await r.json())["entities"]}
        assert set(found) == {"light.desk", "light.bar", "cover.big"}
        assert (found["light.desk"]["brightness"], found["light.desk"]["color"]) == (True, True)
        assert (found["light.bar"]["brightness"], found["light.bar"]["color"]) == (True, False)
        assert found["light.desk"]["key"] == "desk_lamp"
        assert found["cover.big"]["table"] == "covers"
        assert found["cover.big"]["description"] == "Big blind"
    finally:
        await client.close()
