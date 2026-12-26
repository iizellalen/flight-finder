"""Test safety net: tests never use your real API keys and never reach the internet."""
import os

# load_dotenv() does not override variables that already exist, so empty values here keep the real .env out of the tests.
for _name in ("IGNAV_API_KEY", "ORS_API_KEY", "GOOGLE_MAPS_API_KEY", "NOMINATIM_EMAIL"):
    os.environ[_name] = ""

import socket  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    def blocked(host, *args, **kwargs):
        raise OSError(f"network access is blocked in tests (tried {host})")
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


@pytest.fixture(autouse=True)
def fresh_geocoding_and_routes(monkeypatch):
    from airports import geocoding
    from transport import routes
    monkeypatch.setattr(geocoding, "MIN_INTERVAL_S", 0)
    routes._google_memory.clear()
