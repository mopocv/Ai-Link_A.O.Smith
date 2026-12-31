"""Category 17 electric water heater regressions using a minimal status snapshot."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from custom_components.ailink_aosmith import AOSmithDataUpdateCoordinator, _merge_device_status
from custom_components.ailink_aosmith.api import AOSmithAPI, AOSmithAPIError
from custom_components.ailink_aosmith import climate, water_heater, switch, fan, number, sensor
from custom_components.ailink_aosmith.const import DOMAIN
from custom_components.ailink_aosmith.protocol import extract_output_data, is_ewh, ewh_command
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory


def status(**values):
    output = {
        "deviceModel": "EWH-HGCWi",
        "powerStatus": "1",
        "realTemp": "45",
        "heatingTemp": "55",
        "workModel": "0",
        "heatStatus": "0",
        "errorCode": "0",
        "protectLevel": "P1",
        "mesotherm": "0",
        "mesothermTemp": "50",
        "increaseCapacity": "0",
        "instantHeating": "0",
        "peekValley": "0",
        "pvStartTime": "22:00",
        "pvEndTime": "6:00",
        "disinfection": "0",
        "aes": "0",
        "preheatStatus1": "0",
        "preheatStatus2": "0",
        "timerOneStartTime": "7:00",
        "timerOneEndTime": "8:00",
        "timerTwoStartTime": "18:00",
        "timerTwoEndTime": "19:00",
    }
    output.update(values)
    return {
        "deviceId": "test-ewh",
        "deviceCategory": "17",
        "productMajorClassCode": "17",
        "productModel": "EWH-HGCWi",
        "productName": "电热水器",
        "devState": 1,
        "appDeviceStatusInfoEntity": {
            "statusInfo": {
                "events": [{"identifier": "post", "outputData": output}],
                "profile": {"deviceType": "EWH-HGCWi", "productType": "17"},
            }
        },
    }


def detail(**values):
    """A detail response with no homepage category and a top-level report."""
    data = status(**values)
    data.pop("deviceCategory")
    data["statusInfo"] = data.pop("appDeviceStatusInfoEntity")["statusInfo"]
    return data


def translations(language):
    path = Path(__file__).parents[1] / "custom_components/ailink_aosmith/translations"
    return json.loads((path / f"{language}.json").read_text(encoding="utf-8"))


class EWHTests(unittest.IsolatedAsyncioTestCase):
    def coordinator(self, data=None):
        c = object.__new__(AOSmithDataUpdateCoordinator)
        c._command_lock = asyncio.Lock()
        c.api = SimpleNamespace(
            async_get_device_status=AsyncMock(return_value=data or status()),
            async_send_command=AsyncMock(),
        )
        c.data = {"test-ewh": data or status()}
        c.config_entry = None
        c.async_set_updated_data = lambda data: setattr(c, "data", data)
        return c

    async def entities(self, platform, data=None, language=None):
        c = self.coordinator(data)
        if language:
            c.translation = translations(language)
        hass = SimpleNamespace(data={DOMAIN: {"entry": c}})
        entry = SimpleNamespace(entry_id="entry", options={})
        entities = []
        await platform.async_setup_entry(hass, entry, lambda items, *args: entities.extend(items))
        return c, entities

    def test_is_ewh_uses_category_or_major_class(self):
        self.assertTrue(is_ewh({"deviceCategory": "17"}))
        self.assertTrue(is_ewh({"deviceCategory": 17}))
        self.assertTrue(is_ewh({"productMajorClassCode": "17"}))
        self.assertTrue(is_ewh(status()))
        self.assertFalse(is_ewh({"deviceCategory": "19"}))
        self.assertFalse(is_ewh({"deviceCategory": "24", "productModel": "LL1GBQ24-E10"}))
        self.assertFalse(is_ewh({}))

    def test_ewh_event_without_identifier_never_overrides_post_or_matches_alarm(self):
        data = detail(realTemp=14)
        events = data["statusInfo"]["events"]
        events[0].pop("identifier")
        self.assertEqual(extract_output_data(data)["realTemp"], 14)
        self.assertEqual(extract_output_data({"deviceCategory": "19", "statusInfo": data["statusInfo"]}), {})
        events.append({"identifier": "post", "outputData": {"realTemp": 15}})
        self.assertEqual(extract_output_data(data), {"realTemp": 15})
        events.pop()
        events[0]["identifier"] = "alarm"
        self.assertEqual(extract_output_data(data), {})

    def test_ewh_command_all_supported_branches(self):
        cases = [
            ("ewh_power", {"value": 1}, {"powerStatus": "1"}, {"powerStatus": 1}),
            ("ewh_power", {"value": 0}, {"powerStatus": "0"}, {"powerStatus": 0}),
            ("ewh_temperature", {"temperature": 55}, {"Temperature": "55"}, {"heatingTemp": 55}),
            ("ewh_temperature", {"temperature": 35}, {"Temperature": "35"}, {"heatingTemp": 35}),
            ("ewh_temperature", {"temperature": 85}, {"Temperature": "85"}, {"heatingTemp": 85}),
            ("ewh_disinfection", {"value": 1}, {"Disinfection": "1"}, {"disinfection": 1}),
            (
                "ewh_mesotherm",
                {"value": 1},
                {"Mesotherm": {"OnOff": "1", "Temperature": "50"}},
                {"mesotherm": 1},
            ),
            ("ewh_max", {"value": 1}, {"Max": "1"}, {"increaseCapacity": 1}),
            ("ewh_instant", {"value": 0}, {"instantHeating": "0"}, {"instantHeating": 0}),
            (
                "ewh_peek_valley",
                {"value": 1},
                {"PeakValley": {"OnOff": "1", "OpenTime": "22:00", "CloseTime": "6:00"}},
                {"peekValley": 1},
            ),
            (
                "ewh_timer_one",
                {"value": 1},
                {"TimerOne": {"OnOff": "1", "OpenTime": "7:00", "CloseTime": "8:00"}},
                {"preheatStatus1": 1},
            ),
            (
                "ewh_timer_two",
                {"value": 1},
                {"TimerTwo": {"OnOff": "1", "OpenTime": "18:00", "CloseTime": "19:00"}},
                {"preheatStatus2": 1},
            ),
        ]
        for identifier, inputs, cloud_inputs, expected in cases:
            with self.subTest(identifier=identifier, inputs=inputs):
                self.assertEqual(
                    ewh_command(status(), identifier, inputs),
                    ("SetElectricWaterHeater", cloud_inputs, expected),
                )

    def test_ewh_command_passthrough_defaults_and_rejections(self):
        missing_times = status(pvStartTime=None, pvEndTime=None, timerOneStartTime=None,
                               timerOneEndTime="", timerTwoStartTime=None, timerTwoEndTime=None)
        self.assertEqual(
            ewh_command(missing_times, "ewh_peek_valley", {"value": 0})[1],
            {"PeakValley": {"OnOff": "0", "OpenTime": "0:00", "CloseTime": "0:00"}},
        )
        self.assertEqual(
            ewh_command(missing_times, "ewh_timer_one", {"value": 0})[1]["TimerOne"]["CloseTime"],
            "0:00",
        )
        self.assertEqual(
            ewh_command(status(workModel="4"), "ewh_max", {"value": 1}),
            ("SetElectricWaterHeater", {"Max": "1"}, {"increaseCapacity": 1}),
        )

        rejections = [
            (status(), "ewh_temperature", {"temperature": 34}),
            (status(), "ewh_temperature", {"temperature": 86}),
            (status(), "ewh_temperature", {"temperature": 55.5}),
            (status(workModel="4"), "ewh_temperature", {"temperature": 55}),
            (status(disinfection="1"), "ewh_temperature", {"temperature": 55}),
            (status(mesothermTemp=None), "ewh_mesotherm", {"value": 1}),
            (status(workModel="4"), "ewh_max", {"value": 0}),
            ({**status(), "devState": 0}, "ewh_power", {"value": 1}),
            ({**status(), "devState": "0"}, "ewh_temperature", {"temperature": 55}),
            ({"deviceCategory": "19", "devState": 1}, "ewh_power", {"value": 1}),
            (status(), "ewh_power", {"value": 2}),
            (status(), "HeaterMode", {"value": 1}),
            (status(), "ewh_aes", {"value": 1}),
            (status(), "temperature", {"temperature": 55}),
        ]
        for data, identifier, inputs in rejections:
            with self.subTest(identifier=identifier, inputs=inputs):
                with self.assertRaises(ValueError):
                    ewh_command(data, identifier, inputs)

    async def test_discovery_includes_category_17(self):
        for container in ("devInfoItemInfoList", "roomInfoItemInfoList"):
            devices = [
                {"deviceId": "gas", "deviceCategory": "19"},
                status(),
                {"deviceId": "major-only", "productMajorClassCode": "17", "productModel": "EWH-HGCWi"},
            ]
            info = {container: devices if container == "devInfoItemInfoList" else [{"deviceList": devices}]}
            api = AOSmithAPI("fake-token", "fake-user", "fake-family")
            api._post_json = AsyncMock(return_value={"status": 200, "info": info})
            self.assertEqual(
                [d["deviceId"] for d in await api.async_get_devices()],
                ["gas", "test-ewh", "major-only"],
            )

    def test_schedule_and_mesotherm_toggles_preserve_reported_values(self):
        for value in (0, 1):
            self.assertEqual(
                ewh_command(status(mesothermTemp="45.5"), "ewh_mesotherm", {"value": value})[1],
                {"Mesotherm": {"OnOff": str(value), "Temperature": "45.5"}},
            )
            data = status(pvStartTime="23:59", pvEndTime="00:00")
            self.assertEqual(
                ewh_command(data, "ewh_peek_valley", {"value": value})[1],
                {"PeakValley": {"OnOff": str(value), "OpenTime": "23:59", "CloseTime": "00:00"}},
            )
        self.assertEqual(
            ewh_command(status(workModel=3), "ewh_max", {"value": 0})[1], {"Max": "0"}
        )

    async def test_missing_or_malformed_schedule_never_overwrites_device_settings(self):
        incomplete = detail()
        extract_output_data(incomplete).pop("timerTwoStartTime")
        cases = [
            (incomplete, "ewh_timer_two", 0),
            (detail(timerOneStartTime=None, timerOneEndTime=""), "ewh_timer_one", 1),
            (detail(timerTwoEndTime=""), "ewh_timer_two", 0),
            (detail(pvStartTime="24:00"), "ewh_peek_valley", 1),
            (detail(pvEndTime="6:60"), "ewh_peek_valley", 0),
            (detail(timerOneEndTime=800), "ewh_timer_one", 1),
        ]
        for data, command, value in cases:
            with self.subTest(command=command, value=value):
                c = self.coordinator()
                c.api.async_get_device_status.return_value = data
                with self.assertRaisesRegex(HomeAssistantError, "Schedule"):
                    await c.async_command("test-ewh", command, {"value": value}, {})
                c.api.async_send_command.assert_not_awaited()

    async def test_water_heater_maps_reported_fields(self):
        _, entities = await self.entities(water_heater)
        self.assertEqual(len(entities), 1)
        heater = entities[0]
        self.assertEqual(heater.unique_id, "test-ewh_ewh_water_heater")
        self.assertTrue(heater.is_on)
        self.assertEqual(heater.current_operation, "electric")
        self.assertEqual(heater.state, "electric")
        self.assertEqual(heater.current_temperature, 45)
        self.assertEqual(heater.target_temperature, 55)
        self.assertEqual((heater.min_temp, heater.max_temp), (35, 85))
        self.assertEqual(
            heater.supported_features,
            water_heater.WaterHeaterEntityFeature.ON_OFF
            | water_heater.WaterHeaterEntityFeature.TARGET_TEMPERATURE
            | water_heater.WaterHeaterEntityFeature.OPERATION_MODE,
        )
        self.assertEqual(heater.operation_list, ["off", "electric"])
        attrs = heater.extra_state_attributes
        for key in (
            "realTemp",
            "heatingTemp",
            "workModel",
            "heatStatus",
            "errorCode",
            "protectLevel",
            "mesotherm",
            "increaseCapacity",
            "instantHeating",
            "peekValley",
            "aes",
            "disinfection",
        ):
            self.assertIn(key, attrs)
        c, entities = await self.entities(water_heater, status(powerStatus="0"))
        self.assertFalse(entities[0].is_on)
        self.assertEqual(entities[0].state, "off")

    async def test_water_heater_actions_use_ewh_identifiers(self):
        c, entities = await self.entities(water_heater)
        c.async_command = AsyncMock()
        await entities[0].async_set_temperature(temperature=60)
        c.async_command.assert_awaited_once_with(
            "test-ewh", "ewh_temperature", {"temperature": 60}, {"heatingTemp": 60}
        )
        await entities[0].async_turn_off()
        c.async_command.assert_awaited_with("test-ewh", "ewh_power", {"value": 0}, {"powerStatus": 0})
        await entities[0].async_turn_on()
        c.async_command.assert_awaited_with("test-ewh", "ewh_power", {"value": 1}, {"powerStatus": 1})
        await entities[0].async_set_operation_mode("electric")
        c.async_command.assert_awaited_with("test-ewh", "ewh_power", {"value": 1}, {"powerStatus": 1})
        await entities[0].async_set_operation_mode("off")
        c.async_command.assert_awaited_with("test-ewh", "ewh_power", {"value": 0}, {"powerStatus": 0})
        with self.assertRaises(ValueError):
            await entities[0].async_set_operation_mode("gas")

    async def test_unknown_fields_recover_without_reloading_platforms(self):
        data = status(powerStatus=2, instantHeating="2", heatingTemp="--")
        extract_output_data(data).pop("realTemp")
        _, heaters = await self.entities(water_heater, data)
        self.assertIsNone(heaters[0].is_on)
        self.assertIsNone(heaters[0].current_operation)
        c, switches = await self.entities(switch, data)
        c.last_update_success = True
        instant = next(e for e in switches if e.unique_id.endswith("_instant"))
        self.assertIsNone(instant.is_on)
        self.assertFalse(instant.available)
        c.data["test-ewh"] = status(instantHeating=1)
        self.assertTrue(instant.available)
        self.assertTrue(instant.is_on)
        with patch.object(sensor, "async_load_translation", AsyncMock(return_value=translations("en"))):
            c, sensors = await self.entities(sensor, data)
        mapped = {e._sensor_key: e for e in sensors}
        self.assertIsNone(mapped["realTemp"].native_value)
        self.assertIsNone(mapped["heatingTemp"].native_value)
        c.data["test-ewh"] = detail(realTemp="14", heatingTemp="85")
        self.assertEqual(mapped["realTemp"].native_value, 14)
        self.assertEqual(mapped["heatingTemp"].native_value, 85)

    async def test_ewh_switch_translations_and_independent_readbacks(self):
        fields = {
            "ewh_disinfection": ("disinfection", "Disinfection"),
            "ewh_mesotherm": ("mesotherm", "Medium temperature"),
            "ewh_instant": ("instantHeating", "Instant heating"),
            "ewh_max": ("increaseCapacity", "Capacity boost"),
            "ewh_peek_valley": ("peekValley", "Peak and off-peak scheduling"),
            "ewh_timer_one": ("preheatStatus1", "Timer 1"),
            "ewh_timer_two": ("preheatStatus2", "Timer 2"),
        }
        c, switches = await self.entities(switch, language="en")
        c.async_command = AsyncMock()
        by_id = {e.unique_id: e for e in switches}
        for command, (field, name) in fields.items():
            with self.subTest(command=command):
                entity = by_id[f"test-ewh_{command}"]
                self.assertEqual(entity.name, f"电热水器 {name}")
                c.data["test-ewh"] = status(**{field: "1"})
                self.assertEqual([e for e in switches if e.is_on], [entity])
                await entity.async_turn_off()
                c.async_command.assert_awaited_with("test-ewh", command, {"value": 0}, {field: 0})
        zh, localized = await self.entities(switch, language="zh-Hans")
        self.assertEqual([e.unique_id for e in localized], list(by_id))
        for entity in localized:
            key = entity.unique_id.removeprefix("test-ewh_")
            self.assertEqual(entity.name, "电热水器 " + zh.translation["entity"]["switch"][key]["name"])

    async def test_ewh_switches_generated_and_is_on(self):
        c, entities = await self.entities(switch)
        self.assertEqual(len(entities), 7)
        by_id = {entity.unique_id: entity for entity in entities}
        expected = {
            "test-ewh_ewh_disinfection": ("电热水器 消毒", False, "mdi:shield-check"),
            "test-ewh_ewh_mesotherm": ("电热水器 中温", False, "mdi:thermometer-water"),
            "test-ewh_ewh_instant": ("电热水器 速热", False, "mdi:flash"),
            "test-ewh_ewh_max": ("电热水器 增容", False, "mdi:arrow-expand"),
            "test-ewh_ewh_peek_valley": ("电热水器 峰谷", False, "mdi:chart-timeline-variant"),
            "test-ewh_ewh_timer_one": ("电热水器 定时一", False, "mdi:timer"),
            "test-ewh_ewh_timer_two": ("电热水器 定时二", False, "mdi:timer-outline"),
        }
        self.assertEqual(set(by_id), set(expected))
        for unique_id, (name, on, icon) in expected.items():
            entity = by_id[unique_id]
            self.assertEqual(entity.name, name)
            self.assertEqual(entity.is_on, on)
            self.assertEqual(entity.icon, icon)
        c.data["test-ewh"] = status(
            disinfection="1",
            mesotherm="1",
            instantHeating="1",
            increaseCapacity="1",
            peekValley="1",
            preheatStatus1="1",
            preheatStatus2="1",
        )
        for entity in entities:
            self.assertTrue(entity.is_on)
        c.async_command = AsyncMock()
        await by_id["test-ewh_ewh_disinfection"].async_turn_on()
        c.async_command.assert_awaited_once_with(
            "test-ewh", "ewh_disinfection", {"value": 1}, {"disinfection": 1}
        )

    async def test_no_gas_or_boiler_controls_for_ewh(self):
        for platform in (climate, fan, number):
            _, entities = await self.entities(platform)
            self.assertEqual(entities, [])

    async def test_ewh_sensors_use_own_fields(self):
        cfg = translations("zh-Hans")
        with patch.object(sensor, "async_load_translation", AsyncMock(return_value=cfg)):
            _, entities = await self.entities(sensor)
        values = {e._sensor_key: e.native_value for e in entities}
        self.assertEqual(values["realTemp"], 45)
        self.assertEqual(values["heatingTemp"], 55)
        self.assertEqual(values["heatStatus"], "未加热")
        self.assertEqual(values["workModel"], 0)
        self.assertEqual(values["errorCode"], 0)
        self.assertEqual(values["protectLevel"], "P1")
        self.assertNotIn("outWaterTemp", values)
        self.assertNotIn("waterTEMP", values)
        names = {e._sensor_key: e.name for e in entities}
        self.assertEqual(names["realTemp"], "当前水温")
        self.assertEqual(names["heatingTemp"], "设定温度")
        by_key = {e._sensor_key: e for e in entities}
        self.assertTrue(by_key["heatingTemp"].entity_registry_enabled_default)
        self.assertFalse(by_key["workModel"].entity_registry_enabled_default)
        self.assertFalse(by_key["protectLevel"].entity_registry_enabled_default)
        self.assertEqual(by_key["errorCode"].entity_category, EntityCategory.DIAGNOSTIC)
        self.assertEqual(by_key["protectLevel"].entity_category, EntityCategory.DIAGNOSTIC)
        self.assertEqual(values["heatStatus"], "未加热")

    async def test_mixed_household_keeps_separate_mappings_and_raw_ids(self):
        cfg = translations("en")
        c = self.coordinator(status(errorCode="E1", extra=8))
        c.data["gas"] = {"deviceCategory": 19, "statusInfo": {"outputData": {"errorCode": "G1"}}}
        hass = SimpleNamespace(data={DOMAIN: {"entry": c}})
        entry = SimpleNamespace(entry_id="entry", options={"enable_raw_sensors": True})
        entities = []
        with patch.object(sensor, "async_load_translation", AsyncMock(return_value=cfg)):
            await sensor.async_setup_entry(hass, entry, lambda items, *args: entities.extend(items))
        by_id = {entity.unique_id: entity for entity in entities}
        self.assertEqual(len(by_id), len(entities))
        for device, category, code in (("test-ewh", "ewh_sensor", "E1"), ("gas", "sensor", "G1")):
            error = by_id[f"ailink_aosmith_{device}_errorCode"]
            self.assertEqual(error.name, cfg["entity"][category]["errorCode"]["name"])
            self.assertEqual(error.native_value, code)
            self.assertNotIn(f"ailink_aosmith_raw_{device}_errorCode", by_id)
        self.assertEqual(by_id["ailink_aosmith_raw_test-ewh_extra"].native_value, 8)
        self.assertNotIn("ailink_aosmith_gas_realTemp", by_id)

    async def test_ewh_commands_use_category17_set_electric(self):
        cases = [
            ("ewh_power", {"value": 1}, {"powerStatus": "1"}, {"powerStatus": 1}),
            ("ewh_temperature", {"temperature": 60}, {"Temperature": "60"}, {"heatingTemp": 60}),
            ("ewh_disinfection", {"value": 1}, {"Disinfection": "1"}, {"disinfection": 1}),
            ("ewh_instant", {"value": 1}, {"instantHeating": "1"}, {"instantHeating": 1}),
        ]
        for identifier, inputs, command, updated in cases:
            c = self.coordinator()
            c.api.async_get_device_status.side_effect = [status(), status(**updated)]
            with patch("custom_components.ailink_aosmith.asyncio.sleep", AsyncMock()):
                await c.async_command("test-ewh", identifier, inputs, updated)
            c.api.async_send_command.assert_awaited_once_with(
                "test-ewh",
                "SetElectricWaterHeater",
                command,
                device_type="EWH-HGCWi",
                product_type="17",
            )
            c.api.async_send_command.reset_mock()

    async def test_invalid_or_offline_commands_never_sent(self):
        cases = [
            (status(), "ewh_temperature", {"temperature": 86}),
            (status(), "ewh_temperature", {"temperature": 34}),
            (status(mesothermTemp=None), "ewh_mesotherm", {"value": 1}),
            (status(workModel=4), "ewh_max", {"value": 0}),
            ({**status(), "devState": 0}, "ewh_power", {"value": 1}),
            (status(), "HeaterMode", {"value": 1}),
        ]
        for data, identifier, inputs in cases:
            with self.subTest(identifier=identifier, inputs=inputs):
                c = self.coordinator(data)
                with self.assertRaises(HomeAssistantError):
                    await c.async_command("test-ewh", identifier, inputs, {})
                c.api.async_send_command.assert_not_awaited()

    async def test_fresh_report_replaces_cached_mode_and_schedule(self):
        for mode in ("4", None, "bad"):
            with self.subTest(mode=mode):
                c = self.coordinator(status(workModel=0))
                c.api.async_get_device_status.return_value = detail(workModel=mode, increaseCapacity=1)
                with self.assertRaisesRegex(HomeAssistantError, "Increase capacity"):
                    await c.async_command("test-ewh", "ewh_max", {"value": 0}, {})
                c.api.async_send_command.assert_not_awaited()

        c, switches = await self.entities(switch)
        timer = next(entity for entity in switches if entity.unique_id.endswith("timer_one"))
        times = {"timerOneStartTime": "9:00", "timerOneEndTime": "10:00"}
        before, after = detail(**times), detail(**times, preheatStatus1="1")
        before["statusInfo"] = json.dumps(before["statusInfo"])
        c.api.async_get_device_status.side_effect = [before, after]
        with patch("custom_components.ailink_aosmith.asyncio.sleep", AsyncMock()):
            await timer.async_turn_on()
        c.api.async_send_command.assert_awaited_once_with(
            "test-ewh", "SetElectricWaterHeater",
            {"TimerOne": {"OnOff": "1", "OpenTime": "9:00", "CloseTime": "10:00"}},
            device_type="EWH-HGCWi", product_type="17",
        )
        self.assertTrue(timer.is_on)
        self.assertEqual(c.data["test-ewh"]["deviceCategory"], "17")

    async def test_fresh_model_from_profile_and_status_shape_changes(self):
        before = detail()
        before.pop("productModel")
        extract_output_data(before).pop("deviceModel")
        before["statusInfo"]["events"][0].pop("identifier")
        before["statusInfo"] = json.dumps(before["statusInfo"])
        c, heaters = await self.entities(water_heater, before)
        self.assertEqual(heaters[0].device_info["model"], "EWH-HGCWi")
        c.api.async_get_device_status.side_effect = [before, status(heatingTemp=70)]
        with patch("custom_components.ailink_aosmith.asyncio.sleep", AsyncMock()):
            await heaters[0].async_set_temperature(temperature=70)
        c.api.async_send_command.assert_awaited_once_with(
            "test-ewh", "SetElectricWaterHeater", {"Temperature": "70"},
            device_type="EWH-HGCWi", product_type="17",
        )
        self.assertEqual(heaters[0].target_temperature, 70)

    async def test_entity_metadata_and_readings_use_the_same_report(self):
        data = status(realTemp="14")
        data.pop("productModel")
        data["statusInfo"] = {"profile": {"deviceType": "old"}, "outputData": {"realTemp": 20}}
        nested = data["appDeviceStatusInfoEntity"]["statusInfo"]
        nested["profile"]["deviceFirmware"] = [None, {"version": "a"}, {"type": "3", "version": "b"}]
        _, heaters = await self.entities(water_heater, data)
        heater = heaters[0]
        self.assertEqual(heater.current_temperature, 14)
        self.assertEqual(heater.device_info["model"], "EWH-HGCWi")
        self.assertEqual(heater.device_info["sw_version"], "b")
        nested["profile"] = None
        self.assertEqual(heater.device_info["model"], "EWH-HGCWi")
        self.assertIsNone(heater.device_info["sw_version"])

    async def test_polling_uses_new_report_and_isolates_identity_conflicts(self):
        c = self.coordinator()
        c.api.is_authenticated = True
        c.api.token_seconds_left = None
        home = status(realTemp=20)
        gas = {"deviceId": "gas", "deviceCategory": "19"}
        c.api.async_get_devices = AsyncMock(return_value=[home, gas])
        c.api.async_get_device_status.side_effect = [
            detail(realTemp=14), {**detail(), "deviceId": "gas"},
        ]
        data = await c._async_update_data()
        self.assertEqual(extract_output_data(data["test-ewh"])["realTemp"], 14)
        self.assertEqual(extract_output_data(home)["realTemp"], 20)
        self.assertFalse(data["gas"]["_status_available"])
        self.assertEqual(data["gas"]["deviceCategory"], "19")

    async def test_mismatched_or_empty_reports_cannot_authorize_writes(self):
        wrong_type, wrong_id = detail(), detail()
        wrong_type["statusInfo"]["profile"]["productType"] = "19"
        wrong_id["statusInfo"]["profile"]["deviceId"] = "other"
        for fresh in (
            wrong_type, wrong_id,
            {**detail(), "productMajorClassCode": "19"},
            {**detail(), "deviceId": "other"},
            {"devState": 1, "productModel": "EWH-HGCWi"},
            {**detail(), "statusInfo": "bad-json"},
        ):
            c = self.coordinator()
            c.api.async_get_device_status.return_value = fresh
            with self.assertRaises(HomeAssistantError):
                await c.async_command("test-ewh", "ewh_power", {"value": 0}, {})
            c.api.async_send_command.assert_not_awaited()

    async def test_homepage_fallback_is_read_only(self):
        c = self.coordinator()
        c.api.is_authenticated = True
        c.api.token_seconds_left = None
        gas = {"deviceCategory": 19, "deviceId": "gas", "statusInfo": {"outputData": {"waterTemp": 38}}}
        c.api.async_get_devices = AsyncMock(return_value=[status(), gas])
        c.api.async_get_device_status.side_effect = [
            {"productModel": "EWH-HGCWi", "devState": 1},
            {"productModel": "JSQ31-VJS", "devState": 1, "appDeviceStatusInfoEntity": {}},
            {"productModel": "EWH-HGCWi", "devState": 1},
            {"productModel": "JSQ31-VJS", "devState": 1},
        ]
        c.data = await c._async_update_data()
        self.assertEqual(extract_output_data(c.data["test-ewh"])["realTemp"], "45")
        self.assertEqual(extract_output_data(c.data["gas"])["waterTemp"], 38)
        with self.assertRaisesRegex(HomeAssistantError, "status is unavailable"):
            await c.async_command("test-ewh", "ewh_power", {"value": 1}, {"powerStatus": 1})
        with self.assertRaisesRegex(HomeAssistantError, "status is unavailable"):
            await c.async_command("gas", "temperature", {"temperature": 38}, {"waterTemp": 38})
        c.api.async_send_command.assert_not_awaited()

    async def test_gas_never_receives_electric_commands(self):
        for identifier in ("ewh_power", "SetElectricWaterHeater"):
            c = self.coordinator({"deviceCategory": 19, "productModel": "JSQ31-VJS",
                                  "statusInfo": {"outputData": {"powerStatus": 1}}})
            with self.assertRaisesRegex(HomeAssistantError, "EWH device identity"):
                await c.async_command("test-ewh", identifier, {"value": 0}, {})
            c.api.async_send_command.assert_not_awaited()

    async def test_offline_stale_or_foreign_report_cannot_confirm_and_write_is_not_retried(self):
        for reply in (
            {**detail(powerStatus=0), "devState": "0"},
            detail(powerStatus=1),
            {**detail(powerStatus=0), "deviceId": "other"},
            {**detail(powerStatus=0), "productMajorClassCode": "24"},
            {"devState": 1, "productModel": "EWH-HGCWi"},
        ):
            c = self.coordinator(status(powerStatus=0))
            c.api.async_get_device_status.side_effect = [status(powerStatus=1)] + [reply] * 4
            with patch("custom_components.ailink_aosmith.asyncio.sleep", AsyncMock()):
                with self.assertRaises(HomeAssistantError):
                    await c.async_command("test-ewh", "ewh_power", {"value": 0}, {"powerStatus": 1})
            c.api.async_send_command.assert_awaited_once()
            self.assertEqual(c.data["test-ewh"]["deviceId"], "test-ewh")

    async def test_missing_family_id_rejected_before_transport(self):
        api = AOSmithAPI("fake-token", "fake-user", " ")
        api._post_json = AsyncMock()
        with self.assertRaisesRegex(AOSmithAPIError, "family ID"):
            await api.async_send_command(
                "test-ewh", "SetElectricWaterHeater", {"powerStatus": "1"},
                device_type="EWH-HGCWi", product_type="17",
            )
        api._post_json.assert_not_awaited()

    async def test_api_category17_envelope_omits_top_level_device_id(self):
        api = AOSmithAPI("fake-token", "fake-user", "fake-family")
        api._post_json = AsyncMock(return_value={"status": 200})
        await api.async_send_command(
            "test-ewh",
            "SetElectricWaterHeater",
            {"powerStatus": "1"},
            device_type="EWH-HGCWi",
            product_type="17",
        )
        payload = api._post_json.call_args.args[1]
        profile = json.loads(payload["payLoad"])["profile"]
        self.assertEqual(profile, {"deviceId": "test-ewh", "productType": "17", "deviceType": "EWH-HGCWi"})
        self.assertEqual(json.loads(payload["payLoad"])["service"], {
            "identifier": "SetElectricWaterHeater", "inputData": {"powerStatus": "1"},
        })
        self.assertEqual((payload["appSource"], payload["commandSource"], payload["familyId"]),
                         (2, 1, "fake-family"))
        self.assertNotIn("deviceId", payload)
        self.assertFalse(api._post_json.call_args.kwargs["retry_auth"])

    def test_polling_keeps_homepage_report_when_detail_has_none(self):
        home = status()
        empty_detail = {
            "deviceId": "test-ewh",
            "productModel": "EWH-HGCWi",
            "devState": 1,
            "appDeviceStatusInfoEntity": {},
        }
        merged = _merge_device_status("test-ewh", home, empty_detail, allow_homepage=True)
        self.assertEqual(merged["appDeviceStatusInfoEntity"], home["appDeviceStatusInfoEntity"])
        self.assertEqual(extract_output_data(merged)["realTemp"], "45")
        # The command path must still refuse the homepage fallback.
        strict = _merge_device_status("test-ewh", home, empty_detail)
        self.assertEqual(strict.get("appDeviceStatusInfoEntity"), {})
        self.assertEqual(extract_output_data(strict), {})

    async def test_confirm_loop_skips_mismatched_reads_and_succeeds_later(self):
        c = self.coordinator()
        mismatched = {**detail(heatingTemp="60"), "deviceId": "other"}
        c.api.async_get_device_status.side_effect = [status(), mismatched, status(heatingTemp="60")]
        with patch("custom_components.ailink_aosmith.asyncio.sleep", AsyncMock()):
            await c.async_command("test-ewh", "ewh_temperature", {"temperature": 60}, {"heatingTemp": 60})
        c.api.async_send_command.assert_awaited_once_with(
            "test-ewh", "SetElectricWaterHeater", {"Temperature": "60"},
            device_type="EWH-HGCWi", product_type="17",
        )
        self.assertEqual(c.data["test-ewh"]["deviceId"], "test-ewh")

    async def test_confirm_never_regresses_concurrent_offline_mark(self):
        c = self.coordinator()
        confirm = detail(heatingTemp="60")
        confirm.pop("devState")
        c.api.async_get_device_status.side_effect = [status()] + [confirm] * 4
        c.data["test-ewh"] = {**status(), "devState": 0}
        with patch("custom_components.ailink_aosmith.asyncio.sleep", AsyncMock()):
            with self.assertRaisesRegex(HomeAssistantError, "did not confirm"):
                await c.async_command("test-ewh", "ewh_temperature", {"temperature": 60}, {"heatingTemp": 60})
        c.api.async_send_command.assert_awaited_once()
        self.assertEqual(c.data["test-ewh"]["devState"], 0)
