from __future__ import annotations

from dataclasses import replace

import pytest

from partywire.config import ConfigurationError
from partywire.operator.config import load_operator_config


def _configured(app_config):
    services = {name: dict(settings) for name, settings in app_config.services.items()}
    services["weather"]["extension"] = 610
    services["jokes"]["extension"] = 611
    services["podcasts"]["extension"] = 613
    services["operator"] = {
        "enabled": False,
        "name": "Ethel",
        "refer_uri_template": "sip:{extension}@pbx.example.test",
        "directory": [
            {"name": "Thomas", "aliases": ["Tom"], "extension": 201},
            {"name": "Eleanor", "aliases": [], "extension": 202},
        ],
    }
    return replace(app_config, services=services)


def test_operator_loads_directory_services_and_environment(app_config, monkeypatch) -> None:
    monkeypatch.setenv("PARTYWIRE_OPERATOR_ENABLED", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "proj_test")
    monkeypatch.setenv("OPENAI_WEBHOOK_SECRET", "whsec_test")
    monkeypatch.setenv("PARTYWIRE_OPERATOR_SIP_SECRET", "s" * 64)
    monkeypatch.setenv("OPENAI_REALTIME_VOICE", "marin")

    operator = load_operator_config(_configured(app_config))

    assert operator.enabled is True
    assert operator.name == "Ethel"
    assert operator.model == "gpt-realtime-2.1-mini"
    assert operator.voice == "marin"
    assert operator.directory[0].name == "Thomas"
    assert operator.directory[0].extension == "201"
    assert [service.key for service in operator.services] == ["weather", "jokes", "podcasts"]
    assert operator.target_uri("201") == "sip:201@pbx.example.test"


def test_operator_requires_secrets_only_when_enabled(app_config, monkeypatch) -> None:
    configured = _configured(app_config)
    assert load_operator_config(configured).enabled is False

    monkeypatch.setenv("PARTYWIRE_OPERATOR_ENABLED", "true")
    with pytest.raises(ConfigurationError, match="OPENAI_API_KEY"):
        load_operator_config(configured)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"refer_uri_template": "sip:{extension}@pbx/{other}"}, "exactly one"),
        (
            {
                "directory": [
                    {"name": "Thomas", "aliases": ["Tom"], "extension": "201"},
                    {"name": "Tom", "aliases": [], "extension": "202"},
                ]
            },
            "Duplicate",
        ),
        (
            {"directory": [{"name": "Thomas", "aliases": [], "extension": "sip:bad"}]},
            "internal extension",
        ),
        ({"name": ""}, "services.operator.name"),
        ({"name": "Bad/Name"}, "services.operator.name"),
    ],
)
def test_operator_rejects_unsafe_routing_configuration(
    app_config, change, message
) -> None:
    configured = _configured(app_config)
    services = {name: dict(settings) for name, settings in configured.services.items()}
    services["operator"] = {**services["operator"], **change}
    with pytest.raises(ConfigurationError, match=message):
        load_operator_config(replace(configured, services=services))


def test_target_uri_rejects_model_supplied_destination(app_config) -> None:
    operator = load_operator_config(_configured(app_config))

    with pytest.raises(ConfigurationError, match="extension is invalid"):
        operator.target_uri("201@attacker.example")


def test_operator_name_defaults_to_mabel(app_config) -> None:
    assert load_operator_config(app_config).name == "Mabel"
