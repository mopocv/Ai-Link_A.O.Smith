"""Gas heater, boiler and electric water heater protocols."""
import json
import math
import re

DURATION_PRESETS = (1, 5, 10, 15, 30, 60, 99)
DEVICE_CATEGORY_BOILER = "24"
BOILER_MODELS = frozenset(("LL1GBQ24-E10", "LL1GBQ24-E10M"))
DEVICE_CATEGORY_ELECTRIC_WATER_HEATER = "17"
EWH_MIN_TEMP = 35
EWH_MAX_TEMP = 85


def _status_info(device_data: dict) -> dict:
    """Read the detailed report first, including JSON-encoded reports."""
    nested = device_data.get("appDeviceStatusInfoEntity")
    raw = nested.get("statusInfo") if isinstance(nested, dict) else None
    raw = raw or device_data.get("statusInfo")
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def extract_profile(device_data: dict) -> dict:
    """Use the same report for device metadata and readings."""
    profile = _status_info(device_data).get("profile")
    return profile if isinstance(profile, dict) else {}


def extract_output_data(device_data: dict) -> dict:
    """Prefer a post event over other events or a direct outputData field."""
    parsed = _status_info(device_data)
    events = parsed.get("events", [])
    if isinstance(events, list):
        for event in events:
            if isinstance(event, dict) and event.get("identifier") == "post":
                output = event.get("outputData")
                return output if isinstance(output, dict) else {}
        # Accept the documented EWH events[0] shape even without an identifier.
        if events and is_ewh(device_data):
            first = events[0]
            if isinstance(first, dict) and not first.get("identifier"):
                output = first.get("outputData")
                if isinstance(output, dict):
                    return output
    output = parsed.get("outputData")
    return output if isinstance(output, dict) else {}


def numeric(output: dict, *keys: str) -> float | None:
    for key in keys:
        try:
            value = float(output[key])
            if math.isfinite(value):
                return value
        except (KeyError, ValueError, TypeError):
            pass
    return None


def flag(output: dict, *keys: str) -> bool | None:
    value = numeric(output, *keys)
    return None if value is None else value == 1


def validate_integer(value: float, minimum: int, maximum: int) -> int:
    value = float(value)
    if not math.isfinite(value) or not value.is_integer() or not minimum <= value <= maximum:
        raise ValueError(f"Value must be an integer between {minimum} and {maximum}")
    return int(value)


def temperature_limits(output: dict) -> tuple[float, float, float]:
    minimum = 37 if flag(output, "minTemp35") is False else 35
    step = 0.5 if flag(output, "halfTempSetFlag") else 1
    return minimum, 70, step


def temperature_command(output: dict, value: float) -> tuple[str, dict]:
    minimum, maximum, step = temperature_limits(output)
    value = float(value)
    actual_step = 1 if value >= 50 else step
    if not math.isfinite(value) or not minimum <= value <= maximum or value % actual_step:
        raise ValueError(f"Temperature must be {minimum}–{maximum} °C in supported steps")
    current = numeric(output, "waterTemp", "setTemp")
    in_use = flag(output, "haveWater") or flag(output, "haveWaterUp")
    if current is None:
        raise ValueError("Current target temperature is unavailable")
    if in_use and value > current and (current >= 50 or value > 50):
        raise ValueError("Cannot raise the water temperature above 50 °C while hot water is in use")
    if flag(output, "halfTempSetFlag"):
        return "SetHalfTempValue", {"waterTemp": str(int(value * 2))}
    return "WaterTempSet", {"waterTemp": str(int(value))}


def is_e10(device_data: dict) -> bool:
    """Enable the boiler protocol for the verified category 24 models."""
    category = device_data.get("deviceCategory") or device_data.get("productMajorClassCode")
    if str(category) != DEVICE_CATEGORY_BOILER:
        return False
    model = device_data.get("productModel") or extract_output_data(device_data).get("deviceModel")
    return model in BOILER_MODELS


def boiler_temperature_limits(output: dict, heating: bool = False) -> tuple[int, int]:
    prefix = "warm" if heating else "water"
    minimum = numeric(output, f"{prefix}TempSetMin")
    maximum = numeric(output, f"{prefix}TempSetMax")
    lower, upper = (30, 85) if heating else (35, 60)
    if (minimum is None or maximum is None or not minimum.is_integer()
            or not maximum.is_integer() or not lower <= minimum <= maximum <= upper):
        raise ValueError("Boiler temperature limits are unavailable or unsupported")
    return int(minimum), int(maximum)


def boiler_command(device_data: dict, identifier: str, inputs: dict) -> tuple[str, dict, dict]:
    """Translate E10 actions using fresh status; never reuse gas-heater inputs."""
    if not is_e10(device_data) or str(device_data.get("devState")) != "1":
        raise ValueError("E10 is unavailable")
    output = extract_output_data(device_data)
    power = flag(output, "powerStatus")
    if power is None:
        raise ValueError("Boiler power state is unavailable")
    # The official page delegates combined systems to their system controller.
    standalone = flag(output, "wholeHouseWorkModel") is True or str(device_data.get("isTriplesupply")) == "0"
    if not standalone:
        raise ValueError("Combined-system boiler control is not supported")
    if identifier == "boiler_power":
        value = validate_integer(inputs["value"], 0, 1)
        return "SetDeviceOnOff", {"CommandValue": str(value)}, {"powerStatus": value}
    if not power:
        raise ValueError("Turn on the boiler power switch first")
    if identifier == "boiler_heating":
        value = validate_integer(inputs["value"], 0, 1)
        return "SetHeatingOnOff", {"CommandValue": str(value)}, {"warmStatus": value}
    if identifier not in ("boiler_water_temperature", "boiler_heating_temperature"):
        raise ValueError("Unsupported E10 command")
    heating = identifier == "boiler_heating_temperature"
    minimum, maximum = boiler_temperature_limits(output, heating)
    value = validate_integer(inputs["temperature"], minimum, maximum)
    key = "warmTemp" if heating else "waterTEMP"
    current = numeric(output, key)
    if current is None:
        raise ValueError("Current target temperature is unavailable")
    if heating:
        if flag(output, "AES_FuncOn") is not False:
            raise ValueError("Manual heating temperature is unavailable in SHC mode")
    else:
        if current == 15:
            raise ValueError("Domestic hot water is disabled")
        if value > current and value > 50:
            in_use = flag(output, "livingWaterMode")
            flame = flag(output, "hasAD_Fire")
            if in_use is None or flame is None or (in_use and flame):
                raise ValueError("Cannot raise water temperature above 50 °C while hot water is in use")
    return "SetTemperature", {"CommandValue": str(value), "CommandType": "1" if heating else "0"}, {key: value}


def is_ewh(device_data: dict) -> bool:
    """Enable the electric water heater protocol for category 17."""
    category = device_data.get("deviceCategory") or device_data.get("productMajorClassCode")
    return str(category) == DEVICE_CATEGORY_ELECTRIC_WATER_HEATER


def ewh_flag(output: dict, key: str) -> bool | None:
    """Unknown or unsupported electric heater states must not appear as off."""
    value = numeric(output, key)
    return value == 1 if value in (0, 1) else None


# Cloud input field and corresponding status field. HA switches and command
# confirmation must refer to the same report (notably PeakValley / peekValley).
EWH_SWITCHES = {
    "ewh_disinfection": ("Disinfection", "disinfection"),
    "ewh_mesotherm": ("Mesotherm", "mesotherm"),
    "ewh_instant": ("instantHeating", "instantHeating"),
    "ewh_max": ("Max", "increaseCapacity"),
    "ewh_peek_valley": ("PeakValley", "peekValley"),
    "ewh_timer_one": ("TimerOne", "preheatStatus1"),
    "ewh_timer_two": ("TimerTwo", "preheatStatus2"),
}
_EWH_SCHEDULES = {
    "ewh_peek_valley": ("pvStartTime", "pvEndTime"),
    "ewh_timer_one": ("timerOneStartTime", "timerOneEndTime"),
    "ewh_timer_two": ("timerTwoStartTime", "timerTwoEndTime"),
}
_EWH_TIME = re.compile(r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9]")


def _ewh_schedule(output: dict, identifier: str, value: int) -> dict:
    """Toggle an existing time window without inventing start or end times."""
    start_key, end_key = _EWH_SCHEDULES[identifier]
    if start_key not in output or end_key not in output:
        raise ValueError("Schedule times are unavailable")
    start, end = output[start_key], output[end_key]
    if value == 0 and start in (None, "") and end in (None, ""):
        # Preserve the existing off representation for an unset schedule.
        start = end = "0:00"
    if not all(isinstance(t, str) and _EWH_TIME.fullmatch(t) for t in (start, end)):
        raise ValueError("Schedule times are unavailable or invalid")
    return {"OnOff": str(value), "OpenTime": start, "CloseTime": end}


def ewh_command(device_data: dict, identifier: str, inputs: dict) -> tuple[str, dict, dict]:
    """Translate EWH actions using fresh status into SetElectricWaterHeater."""
    if not is_ewh(device_data) or str(device_data.get("devState")) != "1":
        raise ValueError("EWH is unavailable")
    if identifier == "ewh_power":
        value = validate_integer(inputs["value"], 0, 1)
        return "SetElectricWaterHeater", {"powerStatus": str(value)}, {"powerStatus": value}
    if identifier == "ewh_temperature":
        value = validate_integer(inputs["temperature"], EWH_MIN_TEMP, EWH_MAX_TEMP)
        output = extract_output_data(device_data)
        # The official app locks the setpoint in the high-demand work mode and
        # while a disinfection cycle runs; the device ignores other writes.
        if numeric(output, "workModel") == 4:
            raise ValueError("Temperature cannot be changed in the current work mode")
        if ewh_flag(output, "disinfection"):
            raise ValueError("Temperature cannot be changed while disinfection is active")
        return "SetElectricWaterHeater", {"Temperature": str(value)}, {"heatingTemp": value}
    if identifier not in EWH_SWITCHES:
        raise ValueError("Unsupported EWH command")

    field, reported = EWH_SWITCHES[identifier]
    value = validate_integer(inputs["value"], 0, 1)
    payload: str | dict = str(value)
    output = extract_output_data(device_data)
    if identifier == "ewh_mesotherm":
        temperature = numeric(output, "mesothermTemp")
        if temperature is None:
            raise ValueError("Mesotherm temperature is unavailable")
        # The independent mesotherm setpoint must survive a switch toggle.
        setpoint = int(temperature) if temperature.is_integer() else temperature
        payload = {"OnOff": str(value), "Temperature": str(setpoint)}
    elif identifier == "ewh_max" and value == 0:
        if numeric(output, "workModel") not in (0, 1, 2, 3):
            raise ValueError("Increase capacity cannot be turned off in the current work mode")
    elif identifier in _EWH_SCHEDULES:
        payload = _ewh_schedule(output, identifier, value)
    return "SetElectricWaterHeater", {field: payload}, {reported: value}
