"""Teste de fumaca da integracao contra um Home Assistant real.

Simula duas lampadas L530E (firmware 1.4.4, valores em mWh) e uma tomada sem
get_device_usage, todas como entradas tplink ja carregadas.
"""

from types import SimpleNamespace

import pytest
from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

DOMAIN = "tapo_bulb_energy"
USAGE = {
    "time_usage": {"today": 652, "past7": 4635, "past30": 18510},
    "power_usage": {"today_mwh": 71000, "past7_mwh": 529200, "past30_mwh": 2150000},
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


def _runtime_data(host: str, mac: str, usage: bool) -> SimpleNamespace:
    async def query(_request):
        return {"get_device_usage": USAGE}

    async def close():
        return None

    state = {"get_device_info": {}}
    if usage:
        state["get_device_usage"] = USAGE
    device = SimpleNamespace(
        host=host,
        mac=mac,
        device_id="dev" + mac[-2:],
        internal_state=state,
        protocol=SimpleNamespace(query=query, close=close),
    )
    coordinator = SimpleNamespace(device=device, last_update_success=True)
    return SimpleNamespace(parent_coordinator=coordinator)


def _tplink_entry(hass, entry_id, title, host, mac, usage=True) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain="tplink",
        entry_id=entry_id,
        title=title,
        data={"host": host},
        state=ConfigEntryState.LOADED,
    )
    entry.add_to_hass(hass)
    entry.runtime_data = _runtime_data(host, mac, usage)
    return entry


def _state(hass, key: str):
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"tapo_energy_192_168_0_136_{key}"
    )
    assert entity_id, f"unique_id do sensor {key} mudou"
    return hass.states.get(entity_id)


async def test_setup_flows_and_offline(hass) -> None:
    hass.config.components.add("tplink")
    _tplink_entry(hass, "TP1", "Lampada Quarto 1", "192.168.0.136", "98:03:8e:9f:3a:39")
    _tplink_entry(hass, "TP2", "Lampada Quarto 2", "192.168.0.137", "98:03:8e:9f:4e:11")
    _tplink_entry(hass, "TP3", "Tomada", "192.168.0.140", "98:03:8e:9f:00:01", usage=False)

    # Entrada no formato gravado pela v2.0 (ja instalada no HAOS).
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Lampada Quarto 1",
        unique_id="tapo_energy_TP1",
        data={"tplink_entry_id": "TP1", "host": "192.168.0.136", "name": "Lampada Quarto 1"},
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    # Valores, unidades e state_class.
    today = _state(hass, "today_energy")
    assert float(today.state) == 0.071
    assert today.attributes["state_class"] == "total_increasing"
    past7 = _state(hass, "past7_energy")
    assert float(past7.state) == 0.5292
    assert "state_class" not in past7.attributes
    assert float(_state(hass, "today_runtime").state) == 652

    # Descoberta: so a TP2 (TP1 ja configurada, TP3 sem get_device_usage).
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_INTEGRATION_DISCOVERY]

    # Fluxo do usuario lista so a TP2.
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] is FlowResultType.FORM
    options = result["data_schema"].schema["tplink_entry_id"].config["options"]
    assert [option["value"] for option in options] == ["TP2"]

    # Duplicata aborta.
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_INTEGRATION_DISCOVERY},
        data={"tplink_entry_id": "TP1"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

    # Options flow abre e aceita a lampada atual.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"tplink_entry_id": "TP1"}
    )
    await hass.async_block_till_done()

    # Lampada offline -> sensores indisponiveis.
    tplink = hass.config_entries.async_get_entry("TP1")
    tplink.runtime_data.parent_coordinator.last_update_success = False
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, "today_energy").state == "unavailable"
