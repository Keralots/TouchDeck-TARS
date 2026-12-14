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
        self.data: list[dict] = []
        self.states: dict[str, dict] = {}
        self.forecast: list[dict] = []

    async def _call_service(
        self, service: str, entity_id: str, data: dict | None = None
    ) -> None:
        self.called.append((service, entity_id))
        self.data.append(data or {})

    async def _forecast(self, entity_id: str) -> list[dict]:
        return self.forecast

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
    assert schemas["read_sensor"]["parameters"]["properties"]["sensor"]["enum"] == [
        "office"
    ]
    assert "get_climate" not in schemas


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
    result = await home.dispatch("read_sensor", {"sensor": "office"})
    assert "25.9°C" in result
    assert "52.3%" in result
    assert "25.900000" not in result


async def test_a_dead_sensor_is_reported_not_invented():
    home = make()
    home.states = {
        "sensor.office_temperature": {"state": "unavailable", "attributes": {}},
        "sensor.office_humidity": {"state": "41", "attributes": {}},
    }
    result = await home.dispatch("read_sensor", {"sensor": "office"})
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


# ------------------------------------------------- lights, media, sensors, ...

WIDER = {
    "base_url": "http://ha.invalid:8123",
    "token": "secret",
    "switches": {
        "backlight": {
            "entity_id": "light.monitor_rgb_lights",
            "description": "RGB backlight.",
            "brightness": True,
            "color": True,
        },
        "led_bars": {
            "entity_id": "light.monitor_light_bars",
            "description": "Monitor light bars.",
            "brightness": True,
        },
        "desk_lamp": {"entity_id": "switch.lamp", "description": "Desk lamp."},
    },
    "media": {
        "speaker": {
            "entity_id": "media_player.powernode",
            "description": "Speaker.",
            "max_volume": 0.6,
        }
    },
    "vacuums": {
        "vacuum": {
            "entity_id": "vacuum.robot",
            "description": "Robot vacuum.",
            "battery": "sensor.robot_battery",
        }
    },
    "buttons": {
        "radio_rmf_fm": {
            "entity_id": "button.ir_radio_station",
            "description": "RMF FM.",
        }
    },
    "sensors": {
        "pc": {"entity_id": "binary_sensor.pc_running", "description": "the office PC"},
        "office_power": {"entity_id": "sensor.office_power", "description": "office power"},
        "weather": {"entity_id": "weather.home", "description": "the weather at home"},
    },
}


def make_wider() -> FakeHome:
    built = build(WIDER)
    assert built is not None
    return FakeHome(
        base_url=built.base_url,
        token=built.token,
        switches=built.switches,
        covers=built.covers,
        climate=built.climate,
        media=built.media,
        vacuums=built.vacuums,
        buttons=built.buttons,
        sensors=built.sensors,
    )


def test_only_lights_declared_dimmable_are_offered_to_set_light():
    """The desk lamp is a relay. Offering it a brightness would be a promise
    the hardware cannot keep."""
    schemas = {t["function"]["name"]: t["function"] for t in make_wider().tool_schemas()}
    device = schemas["set_light"]["parameters"]["properties"]["device"]
    assert device["enum"] == ["backlight", "led_bars"]


async def test_a_colour_becomes_rgb_in_the_gateway_not_in_the_model():
    """Seen on 2026-10-03: "set my PC backlight to green" had nowhere to go,
    and TARS told the user to use the vendor software."""
    home = make_wider()
    result = await home.dispatch(
        "set_light", {"device": "backlight", "color": "green", "brightness": 40}
    )
    assert result.startswith("OK")
    assert home.called == [("light.turn_on", "light.monitor_rgb_lights")]
    assert home.data == [{"rgb_color": [0, 255, 0], "brightness_pct": 40}]


async def test_a_white_only_light_refuses_a_colour():
    home = make_wider()
    result = await home.dispatch("set_light", {"device": "led_bars", "color": "red"})
    assert result.startswith("REFUSED")
    assert home.called == []


async def test_a_relay_cannot_be_dimmed_even_by_an_invented_call():
    home = make_wider()
    result = await home.dispatch("set_light", {"device": "desk_lamp", "brightness": 10})
    assert result.startswith("REFUSED")
    assert home.called == []


async def test_volume_never_goes_past_the_configured_ceiling():
    """A misheard "volume a hundred" must not be able to wake the street."""
    home = make_wider()
    result = await home.dispatch(
        "set_media", {"device": "speaker", "action": "set_volume", "volume": 100}
    )
    assert home.data == [{"volume_level": 0.6}]
    assert "most TARS is allowed" in result


async def test_louder_is_one_step_from_where_it_is():
    home = make_wider()
    home.states["media_player.powernode"] = {
        "state": "playing",
        "attributes": {"volume_level": 0.37},
    }
    await home.dispatch("set_media", {"device": "speaker", "action": "volume_up"})
    assert home.data == [{"volume_level": 0.47}]


async def test_mute_is_a_flag_not_a_volume_of_zero():
    home = make_wider()
    await home.dispatch("set_media", {"device": "speaker", "action": "mute"})
    assert home.called == [("media_player.volume_mute", "media_player.powernode")]
    assert home.data == [{"is_volume_muted": True}]


async def test_the_vacuum_goes_home_by_its_own_service():
    home = make_wider()
    result = await home.dispatch(
        "set_vacuum", {"device": "vacuum", "action": "return_home"}
    )
    assert result.startswith("OK")
    assert home.called == [("vacuum.return_to_base", "vacuum.robot")]


async def test_a_button_press_admits_infrared_cannot_confirm():
    home = make_wider()
    result = await home.dispatch("press_button", {"button": "radio_rmf_fm"})
    assert home.called == [("button.press", "button.ir_radio_station")]
    assert "no confirmation" in result


async def test_a_running_pc_is_described_as_running_not_as_on():
    home = make_wider()
    home.states["binary_sensor.pc_running"] = {
        "state": "on",
        "attributes": {"device_class": "running"},
    }
    result = await home.dispatch("read_sensor", {"sensor": "pc"})
    assert result == "OK: the office PC -- running"


async def test_a_power_reading_carries_its_unit():
    home = make_wider()
    home.states["sensor.office_power"] = {
        "state": "383.0",
        "attributes": {"unit_of_measurement": "W"},
    }
    result = await home.dispatch("read_sensor", {"sensor": "office_power"})
    assert result == "OK: office power -- 383 W"


async def test_weather_says_now_today_and_tomorrow():
    home = make_wider()
    home.states["weather.home"] = {
        "state": "partlycloudy",
        "attributes": {
            "temperature": 16.6,
            "temperature_unit": "C",
            "wind_speed": 4.3,
            "wind_speed_unit": "km/h",
        },
    }
    home.forecast = [
        {"condition": "cloudy", "temperature": 17.8, "templow": 15.1,
         "precipitation_probability": 0.0},
        {"condition": "rainy", "temperature": 18.8, "templow": 13.1,
         "precipitation_probability": 80.0},
        {"condition": "sunny", "temperature": 25, "templow": 9,
         "precipitation_probability": 0},
    ]
    result = await home.dispatch("read_sensor", {"sensor": "weather"})
    assert "now partly cloudy, 16.6C" in result
    assert "today cloudy, 15.1 to 17.8C" in result
    assert "tomorrow rainy" in result and "80%" in result
    # Two days is a voice answer; six is a lecture.
    assert "sunny" not in result


async def test_light_state_names_the_colour_instead_of_reading_numbers():
    home = make_wider()
    home.states["light.monitor_rgb_lights"] = {
        "state": "on",
        "attributes": {
            "brightness": 102,
            "rgb_color": [3, 250, 10],
            "color_mode": "rgb",
        },
    }
    result = await home.dispatch("get_device_state", {"device": "backlight"})
    assert result == "OK: backlight is on, brightness 40%, colour green"


async def test_vacuum_state_includes_its_battery():
    home = make_wider()
    home.states["vacuum.robot"] = {"state": "docked", "attributes": {"status": "Charging"}}
    home.states["sensor.robot_battery"] = {"state": "99"}
    result = await home.dispatch("get_device_state", {"device": "vacuum"})
    assert result == "OK: vacuum is docked (charging), battery 99%"


async def test_a_reading_cannot_be_written_and_a_button_cannot_be_read():
    home = make_wider()
    switched = await home.dispatch("set_switch", {"device": "pc", "state": "off"})
    read = await home.dispatch("read_sensor", {"sensor": "radio_rmf_fm"})
    assert switched.startswith("REFUSED")
    assert read.startswith("REFUSED")
    assert home.called == []


def test_a_key_shared_by_a_sensor_and_a_device_is_refused_at_load():
    raw = {**WIDER, "sensors": {"backlight": {"entity_id": "sensor.x"}}}
    with pytest.raises(ValueError, match="used twice"):
        build(raw)


def test_the_persona_is_told_what_each_light_can_do():
    """Without it TARS said "I can only switch it on and off" -- true at the
    time, and exactly what must stop being said once colour exists."""
    text = make_wider().describe()
    assert "- backlight: RGB backlight. [on/off, brightness, colour]" in text
    assert "- led_bars: Monitor light bars. [on/off, brightness]" in text
    assert "- colours:" in text
    assert "- readings: the office PC" in text


def test_a_sentence_names_its_device_by_alias_with_or_without_diacritics():
    home = make()
    assert home.mentioned("Czas na film!") == "cinema"
    assert home.mentioned("Can you set the desk lamp to green?") == "desk_lamp"
    assert home.mentioned("How are you?") is None


def test_the_longest_alias_wins_and_a_tie_names_nothing():
    raw = {
        **ALLOWLIST,
        "switches": {
            "a": {"entity_id": "switch.a", "aliases": ["lampa", "lampa w salonie"]},
            "b": {"entity_id": "switch.b", "aliases": ["lampa"]},
        },
    }
    home = build(raw)
    assert home.mentioned("Zgaś lampę w salonie") is None  # "lampę" is not "lampa"
    assert home.mentioned("lampa w salonie off") == "a"
    assert home.mentioned("lampa") is None


async def test_the_picker_reads_states_through_a_template_when_api_states_fails():
    class BrokenStates(HomeAssistant):
        async def _request(self, method, path, body=None, *, text=False):
            if path == "/api/states":
                raise HomeAssistantError("500: Internal Server Error")
            assert path == "/api/template" and text
            assert '["cover", "light"]' in body["template"]
            return '[{"entity_id": "light.desk", "state": "on", "attributes": {}}]'

    home = BrokenStates(base_url="http://ha.invalid", token="t")
    states = await home.list_states(["light", "cover", "light"])
    assert [s["entity_id"] for s in states] == ["light.desk"]
