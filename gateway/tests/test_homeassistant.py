"""The allowlist is the whole point of this module, so most of these tests
are about what TARS *cannot* do.

The house has 1339 entities including a 3D printer and a dishwasher. If the
boundary leaks, the failure is physical.
"""

from __future__ import annotations

import pytest

from tars.homeassistant import HomeAssistant, HomeAssistantError, build

ALLOWLIST = {
    "base_url": "http://ha.invalid:8123",
    "token": "secret",
    "switches": {
        "cinema": {
            "entity_id": "input_boolean.kino_mode",
            "description": "Cinema mode.",
            "aliases": ["czas na film", "kino"],
        },
        "desk_lamp": {
            "entity_id": "switch.tasmota_a1b2c3_switch_relay_4",
            "description": "The desk lamp in the office.",
        },
    },
    "covers": {
        "blinds": {
            "entity_ids": ["cover.big", "cover.small"],
            "description": "Both office blinds.",
        }
    },
    "climate": {
        "office": {
            "description": "the office",
            "temperature": "sensor.office_temperature",
            "humidity": "sensor.office_humidity",
        }
    },
}


class FakeHome(HomeAssistant):
    """Records service calls instead of making them."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.called: list[tuple[str, str]] = []
        self.states: dict[str, dict] = {}

    async def _call_service(self, service: str, entity_id: str) -> None:
        self.called.append((service, entity_id))

    async def _state_of(self, entity_id: str) -> dict:
        try:
            return self.states[entity_id]
        except KeyError:
            raise HomeAssistantError(f"404: {entity_id}") from None


def make() -> FakeHome:
    built = build(ALLOWLIST)
    assert built is not None
    return FakeHome(
        base_url=built.base_url,
        token=built.token,
        switches=built.switches,
        covers=built.covers,
        climate=built.climate,
    )


# ------------------------------------------------------------------ the fence


async def test_unlisted_entity_cannot_be_reached_by_name():
    home = make()
    # The model inventing a plausible key must not switch anything.
    result = await home.dispatch("set_switch", {"device": "printer", "state": "off"})
    assert result.startswith("REFUSED")
    assert home.called == []


async def test_raw_entity_id_is_not_a_device_name():
    home = make()
    result = await home.dispatch(
        "set_switch", {"device": "switch.tasmota_3", "state": "off"}
    )
    assert result.startswith("REFUSED")
    assert home.called == []


def test_schema_never_mentions_an_entity_id():
    home = make()
    blob = repr(home.tool_schemas())
    assert "input_boolean.kino_mode" not in blob
    assert "switch.tasmota" not in blob
    assert "cover.big" not in blob
    # ...but the logical names and their Polish aliases are all there.
    assert "cinema" in blob
    assert "czas na film" in blob


def test_schema_enumerates_exactly_the_allowlist():
    schemas = {t["function"]["name"]: t["function"] for t in make().tool_schemas()}
    assert schemas["set_switch"]["parameters"]["properties"]["device"]["enum"] == [
        "cinema",
        "desk_lamp",
    ]
    assert schemas["set_cover"]["parameters"]["properties"]["action"]["enum"] == [
        "close",
        "open",
        "stop",
    ]
    assert schemas["get_climate"]["parameters"]["properties"]["place"]["enum"] == [
        "office"
    ]


def test_a_key_in_two_tables_is_refused_at_load():
    # get_device_state takes one enum across both tables, so a duplicate key
    # would resolve to whichever dict happened to be searched first.
    raw = {
        "base_url": "http://ha.invalid:8123",
        "token": "t",
        "switches": {"blinds": {"entity_id": "switch.x"}},
        "covers": {"blinds": {"entity_id": "cover.y"}},
    }
    with pytest.raises(ValueError, match="used twice"):
        build(raw)


def test_disabled_block_yields_no_client():
    assert build({**ALLOWLIST, "enabled": False}) is None
    assert build(None) is None


# --------------------------------------------------------------------- acting


async def test_switch_on_maps_to_the_right_domain_service():
    home = make()
    result = await home.dispatch("set_switch", {"device": "cinema", "state": "on"})
    assert result.startswith("OK")
    assert home.called == [("input_boolean.turn_on", "input_boolean.kino_mode")]


async def test_one_name_can_drive_several_entities():
    home = make()
    await home.dispatch("set_cover", {"device": "blinds", "action": "close"})
    assert home.called == [
        ("cover.close_cover", "cover.big"),
        ("cover.close_cover", "cover.small"),
    ]


async def test_a_switch_cannot_be_opened():
    home = make()
    result = await home.dispatch("set_cover", {"device": "desk_lamp", "action": "open"})
    assert result.startswith("REFUSED")
    assert home.called == []


async def test_a_bad_state_is_refused_before_the_call():
    home = make()
    result = await home.dispatch("set_switch", {"device": "cinema", "state": "maybe"})
    assert result.startswith("REFUSED")
    assert home.called == []


# -------------------------------------------------------------------- reading


async def test_climate_rounds_off_sensor_noise():
    home = make()
    home.states = {
        "sensor.office_temperature": {
            "state": "25.900000000000002",
            "attributes": {"unit_of_measurement": "°C"},
        },
        "sensor.office_humidity": {
            "state": "52.3",
            "attributes": {"unit_of_measurement": "%"},
        },
    }
    result = await home.dispatch("get_climate", {"place": "office"})
    assert "25.9°C" in result
    assert "52.3%" in result
    assert "25.900000" not in result


async def test_a_dead_sensor_is_reported_not_invented():
    home = make()
    home.states = {
        "sensor.office_temperature": {"state": "unavailable", "attributes": {}},
        "sensor.office_humidity": {"state": "41", "attributes": {}},
    }
    result = await home.dispatch("get_climate", {"place": "office"})
    assert "temperature unavailable" in result
    assert "humidity 41.0" in result


async def test_disagreeing_entities_are_both_reported():
    home = make()
    home.states = {
        "cover.big": {"state": "open", "attributes": {"current_position": 100}},
        "cover.small": {"state": "closed", "attributes": {"current_position": 0}},
    }
    result = await home.dispatch("get_device_state", {"device": "blinds"})
    assert "open at 100%" in result
    assert "closed at 0%" in result


async def test_an_unreachable_house_is_a_sentence_not_an_exception():
    home = make()
    # No states registered, so _state_of raises -- dispatch must absorb it.
    result = await home.dispatch("get_device_state", {"device": "blinds"})
    assert result.startswith("FAILED")


async def test_a_refusal_does_not_blame_the_network():
    """TARS must not say the lamp is unreachable when the truth is that he is
    not allowed to touch it. Different cause, different sentence."""
    home = make()
    refused = await home.dispatch("set_switch", {"device": "dishwasher", "state": "on"})
    assert "did not respond" not in refused
    assert "not something TARS controls" in refused
