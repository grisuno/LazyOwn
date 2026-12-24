"""Native SOCKS5 adapter handshake, auth, ACLs and loopback relay."""

from __future__ import annotations

import socket
import struct
import threading

from modules.socks_proxy import SocksAuthMethod, SocksProxyConfig
from modules.socks_proxy_native import Socks5NativeServer


def _free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _echo_server():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def serve():
        conn, _ = listener.accept()
        data = conn.recv(1024)
        conn.sendall(b"echo:" + data)
        conn.close()
        listener.close()

    threading.Thread(target=serve, daemon=True).start()
    return port


def _request(client, host="127.0.0.1", port=9, method=0):
    client.sendall(bytes([5, 1, method]))
    assert client.recv(2) == bytes([5, method])
    if method == 2:
        client.sendall(bytes([1, 1]) + b"u" + bytes([1]) + b"p")
        assert client.recv(2) == bytes([1, 0])
    client.sendall(bytes([5, 1, 0, 1]) + socket.inet_aton(host) + struct.pack("!H", port))
    return client.recv(10)


def test_socks_native_connect_relays_loopback():
    echo_port = _echo_server()
    config = SocksProxyConfig(bind_address="127.0.0.1", bind_port=_free_port(), allow_localhost=True)
    server = Socks5NativeServer(config)
    port = server.start()
    try:
        client = socket.create_connection(("127.0.0.1", port), timeout=3)
        reply = _request(client, port=echo_port)
        assert reply[1] == 0
        client.sendall(b"hello")
        assert client.recv(1024) == b"echo:hello"
        client.close()
    finally:
        server.stop()


def test_socks_native_userpass_and_acl():
    config = SocksProxyConfig(
        bind_address="127.0.0.1",
        bind_port=_free_port(),
        auth_methods=[SocksAuthMethod.USERNAME_PASSWORD],
        username="u",
        password="p",
        allow_localhost=True,
    )
    server = Socks5NativeServer(config)
    port = server.start()
    try:
        client = socket.create_connection(("127.0.0.1", port), timeout=3)
        reply = _request(client, host="127.0.0.1", port=22, method=2)
        assert reply[1] == 2  # denied port 22 takes precedence
        client.close()
        denied = socket.create_connection(("127.0.0.1", port), timeout=3)
        denied.sendall(bytes([5, 1, 0]))
        assert denied.recv(2) == bytes([5, 255])
        denied.close()
    finally:
        server.stop()
