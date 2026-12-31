"""Base entity for A.O. Smith integration with dynamic mapping and multi-language support."""
import logging
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, BRAND
from .protocol import extract_output_data, extract_profile

_LOGGER = logging.getLogger(__name__)


class AOSmithEntity(CoordinatorEntity):
    """Base class for A.O. Smith entities."""

    def __init__(self, coordinator, device_id):
        """Initialize the entity."""
        super().__init__(coordinator)
        self._device_id = device_id

    @property
    def device_id(self):
        """Return the device ID."""
        return self._device_id

    @property
    def device_data(self):
        """Return the device data from coordinator."""
        return (self.coordinator.data or {}).get(self._device_id, {})

    @property
    def available(self):
        return (
            super().available
            and str(self.device_data.get("devState", "1")) != "0"
            and self.device_data.get("_status_available", True)
            and bool(self._get_output_data())
        )

    @property
    def device_info(self):
        """Return device information for HomeKit compatibility."""
        device_model = self.device_data.get("productModel") or "Unknown Model"
        product_name = self.device_data.get("productName", "A.O. Smith Device")

        if device_model == "Unknown Model":
            device_model = self._get_device_model_from_other_sources()

        device_info = {
            "identifiers": {(DOMAIN, self._device_id)},
            "name": product_name,
            "manufacturer": BRAND,
            "model": device_model,
            "sw_version": self._get_firmware_version(),
        }

        _LOGGER.debug(
            "Device info for %s: model=%s, name=%s", 
            self._device_id, device_model, product_name
        )
        return device_info

    def _get_device_model_from_other_sources(self):
        """Get device model from other possible sources."""
        status_model = self._get_model_from_status()
        if status_model:
            return status_model

        product_name = self.device_data.get("productName") or ""
        if "燃气热水器" in product_name:
            return "燃气热水器"

        _LOGGER.warning(
            "Could not determine model for device %s. Available keys: %s", 
            self._device_id, list(self.device_data.keys())
        )
        return "Unknown Model"

    def _get_model_from_status(self):
        """Extract model from the same report as the entity state."""
        profile = extract_profile(self.device_data)
        return (
            profile.get("deviceType")
            or profile.get("deviceModel")
            or self._get_output_data().get("deviceModel")
        )

    def _get_firmware_version(self):
        """Extract firmware version from device data."""
        firmware_list = extract_profile(self.device_data).get("deviceFirmware")
        if not isinstance(firmware_list, list):
            return None
        versions = [item for item in firmware_list if isinstance(item, dict)]
        for item in versions:
            if item.get("type") == "3":
                return item.get("version")
        return versions[0].get("version") if versions else None

    def _get_output_data(self) -> dict:
        """Return parsed output data from status info."""
        return extract_output_data(self.device_data)

    @property
    def translation(self):
        """Return current language translation mapping."""
        return getattr(self.coordinator, "translation", {})

    def get_unit_of_measurement(self, unit_key: str):
        """Get translated unit from JSON mapping."""
        return self.translation.get(unit_key, unit_key)

    def get_icon(self, sensor_key: str):
        """Get icon from JSON mapping."""
        sensor_info = self.translation.get("SENSOR_TYPES", {}).get(sensor_key)
        if sensor_info:
            return sensor_info[2]  # mdi icon
        return "mdi:information-outline"

    def get_translation(self, field_key: str):
        """Get translated sensor name from JSON mapping."""
        return self.translation.get("entity", {}).get("sensor", {}).get(field_key, field_key)

    @property
    def icon(self) -> str | None:
        """Return the icon to use in the frontend."""
        return getattr(self, "_attr_icon", None)
