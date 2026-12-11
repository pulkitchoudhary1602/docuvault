"""Tests of the files for production. They can't start anything, but find forgotten settings."""

import re
from pathlib import Path

import pytest
import yaml
from dotenv import dotenv_values

from app.core.config import InsecureSettingsError, Settings, validate_production_settings

ROOT = Path(__file__).parent.parent
EXAMPLE = ROOT / ".env.production.example"
SECRETS = [
    "SECRET_KEY",
    "POSTGRES_PASSWORD",
    "REDIS_PASSWORD",
    "S3_ACCESS_KEY",
    "S3_SECRET_KEY",
    "METRICS_TOKEN",
]
BACKEND = {"migrate", "api", "worker", "beat"}


class Loader(yaml.SafeLoader):
    pass


class Reset:
    """What "!reset" removes."""


class Override(list):
    """What "!override" replaces."""


Loader.add_constructor("!reset", lambda loader, node: Reset())
Loader.add_constructor(
    "!override", lambda loader, node: Override(loader.construct_sequence(node))
)


def load(name):
    return yaml.load((ROOT / name).read_text("utf-8"), Loader)


@pytest.fixture
def stack():
    return load("docker-compose.stack.yml")["services"]


@pytest.fixture
def prod():
    return load("docker-compose.prod.yml")["services"]


def fill_in():
    """What gen_secrets.sh does"""
    values = dict(dotenv_values(EXAMPLE))
    values.update({name: "k9" * 20 for name in SECRETS})
    values["REGISTRATION_INVITE_CODE"] = "k9" * 8
    return values


def make_settings(values):
    return Settings(_env_file=None, **values)


def test_example_is_safe_when_filled_in():
    settings = make_settings(fill_in())

    validate_production_settings(settings)
    assert settings.APP_ENV == "production"
    assert not settings.docs_enabled
    assert settings.USER_STORAGE_QUOTA_MB == 200


def test_storage_address_contains_the_domain(tmp_path):
    text = EXAMPLE.read_text("utf-8").replace("\nDOMAIN=\n", "\nDOMAIN=my.test\n")
    (tmp_path / "env").write_text(text)

    values = dotenv_values(tmp_path / "env")

    assert values["S3_PUBLIC_ENDPOINT_URL"] == "https://files.my.test"


@pytest.mark.parametrize("name", SECRETS)
def test_missing_secret(name):
    assert dotenv_values(EXAMPLE)[name] == ""

    with pytest.raises(InsecureSettingsError, match=name):
        validate_production_settings(make_settings({**fill_in(), name: ""}))


def test_all_secrets_are_generated():
    script = (ROOT / "scripts/deploy/gen_secrets.sh").read_text("utf-8")
    names = re.findall(r"^set_(?:random|value) (\w+)", script, re.MULTILINE)

    assert set(names) == {
        *SECRETS, "DOMAIN", "GRAFANA_ADMIN_PASSWORD", "REGISTRATION_INVITE_CODE",
    }
    assert all(dotenv_values(EXAMPLE)[name] == "" for name in names)


def test_only_caddy_publishes_ports(stack, prod):
    assert set(prod["caddy"]["ports"]) == {"80:80", "443:443", "443:443/udp"}
    for name in (stack.keys() | prod.keys()) - {"caddy"}:
        ports = prod.get(name, {}).get("ports")
        if "ports" in stack.get(name, {}):
            assert isinstance(ports, Reset), name
        else:
            assert ports is None, name


def test_backend_uses_the_production_settings(stack, prod):
    assert {name for name in stack if "env_file" in stack[name]} == BACKEND
    for name in BACKEND:
        assert prod[name]["env_file"] == [".env.production"]
        assert isinstance(prod[name]["env_file"], Override)
        assert prod[name]["environment"]["APP_ENV"] == "production"


def test_every_service_is_limited(stack, prod):
    assert stack.keys() <= prod.keys()
    for name, service in prod.items():
        assert service["logging"]["options"].keys() == {"max-size", "max-file"}, name
        restart = service.get("restart") or stack.get(name, {}).get("restart")
        assert restart == ("no" if name == "migrate" else "unless-stopped"), name
    limits = {
        name: int(service["mem_limit"].removesuffix("m"))
        for name, service in prod.items()
    }
    always = [limits[name] for name in prod if "profiles" not in prod[name]]
    assert sum(always) - limits["migrate"] <= 3300


def test_web_trusts_caddys_network(prod):
    networks = load("docker-compose.prod.yml")["networks"]
    subnet = networks["edge"]["ipam"]["config"][0]["subnet"]

    assert prod["web"]["environment"]["DOCUVAULT_TRUSTED_PROXY"] == subnet
    users = {name for name in prod if "edge" in prod[name].get("networks", [])}
    assert users == {"caddy", "web", "rustfs"}
