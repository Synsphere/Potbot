"""Exercise real dbus-next decorators without a bus or any secret backend."""

import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

from potbot.syn_release import secret_service_proxy as proxy


def test_runtime_decorators_preserve_secret_service_wire_signatures():
    session, item, collection, service = proxy._build_interfaces()
    state = proxy.ProxyState()
    record = proxy.ItemRecord("fixture-service", "fixture-slot", {}, "fixture", 1, 1)
    objects = [
        session(state, "/fixture"),
        item(state, "/fixture", record),
        collection(state),
        service(state, collection(state)),
    ]
    signatures = [
        {
            method.name: (method.in_signature, method.out_signature)
            for method in obj.introspect().methods
        }
        for obj in objects
    ]
    assert signatures[0] == {"Close": ("", "")}
    assert signatures[1] == {
        "Delete": ("", "o"),
        "GetSecret": ("o", "(oayays)"),
        "SetSecret": ("(oayays)", ""),
    }
    assert signatures[2]["CreateItem"] == ("a{sv}(oayays)b", "oo")
    assert signatures[3]["OpenSession"] == ("sv", "vo")
    assert signatures[3]["GetSecrets"] == ("aoo", "a{o(oayays)}")
    assert signatures[3]["Unlock"] == ("ao", "aoo")
    assert state.items == {} and state.sessions == set()


async def _exercise_private_bus():
    from dbus_next.aio import MessageBus
    from dbus_next.errors import DBusError
    from dbus_next.signature import Variant

    # A synthetic parent, no access to the user's custody service or credentials.
    service_name, account, value = "fixture-service", "fixture-account", "fixture-value"
    calls = []

    def search(service, username):
        calls.append(("search", service, username))
        return [account] if (service, username) == (service_name, account) else []

    def read(service, username):
        calls.append(("read", service, username))
        return value if (service, username) == (service_name, account) else None

    proxy.secret_search, proxy.secret_get = search, read
    _, _, Collection, Service = proxy._build_interfaces()
    state = proxy.ProxyState()
    owner = await MessageBus().connect()
    client = await MessageBus().connect()
    try:
        state.bus = owner
        collection = Collection(state)
        owner.export(proxy.SERVICE_PATH, Service(state, collection))
        owner.export(proxy.COLLECTION_PATH, collection)
        await owner.request_name(proxy.BUS_NAME)
        intro = await client.introspect(proxy.BUS_NAME, proxy.SERVICE_PATH)
        api = client.get_proxy_object(proxy.BUS_NAME, proxy.SERVICE_PATH, intro).get_interface(
            proxy.SERVICE_IFACE
        )
        attributes = {"service": service_name, "username": account}
        paths, locked = await api.call_search_items(attributes)
        assert paths == [proxy._item_path(service_name, account)] and locked == []
        assert await api.call_search_items({"service": service_name, "username": "missing"}) == [
            [],
            [],
        ]
        _, session = await api.call_open_session("plain", Variant("s", ""))
        secrets = await api.call_get_secrets(paths, session)
        assert secrets[paths[0]][2] == value.encode()
        intro = await client.introspect(proxy.BUS_NAME, paths[0])
        item = client.get_proxy_object(proxy.BUS_NAME, paths[0], intro).get_interface(
            proxy.ITEM_IFACE
        )
        assert (await item.call_get_secret(session))[2] == value.encode()
        try:
            await api.call_get_secrets(paths, "/invalid")
        except DBusError:
            pass
        else:
            raise AssertionError("Invalid session was not rejected")
        assert calls == [
            ("search", service_name, account),
            ("search", service_name, "missing"),
            ("read", service_name, account),
            ("read", service_name, account),
        ]
    finally:
        client.disconnect()
        owner.disconnect()


def test_real_dbus_search_and_get_secrets():
    import pytest

    if sys.platform != "linux" or not shutil.which("dbus-run-session"):
        pytest.skip("Private D-Bus daemon is available only on Linux")
    # Never use an existing desktop/session bus or the real vault for this test.
    result = subprocess.run(
        ["dbus-run-session", "--", sys.executable, str(Path(__file__).resolve())],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stderr


if __name__ == "__main__":
    test_runtime_decorators_preserve_secret_service_wire_signatures()
    asyncio.run(_exercise_private_bus())
    print("Private D-Bus SearchItems / GetSecrets / GetSecret verified")
