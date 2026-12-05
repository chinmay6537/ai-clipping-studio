"""Anonymous Twitch chat reader (read-only IRC, no account or key needed).

Connects as a "justinfan" guest, joins one channel and collects messages
with the time they arrived. Reconnects on its own if the connection drops.
"""
from __future__ import annotations

import random
import socket
import ssl
import threading
import time

import certifi


def parse_privmsg(line: str) -> tuple[str, str] | None:
    """Extracts (user, text) from one IRC line, or None if it is not a chat message.

    Example line (with tags):
      @display-name=Foo;... :foo!foo@foo.tmi.twitch.tv PRIVMSG #channel :hello world
    """
    if line.startswith("@"):
        _, _, line = line.partition(" ")            # drop the tags
    if not line.startswith(":"):
        return None
    prefix, _, rest = line[1:].partition(" ")
    command, _, rest = rest.partition(" ")
    if command != "PRIVMSG":
        return None
    _, _, text = rest.partition(" :")
    user = prefix.split("!", 1)[0].lower()
    return (user, text) if user and text else None


class TwitchChat(threading.Thread):
    def __init__(self, channel: str, host: str = "irc.chat.twitch.tv", port: int = 6697, tls: bool = True,
                 idle_timeout: float = 360.0):
        super().__init__(daemon=True, name=f"chat-{channel}")
        self.channel = channel.lower()
        self.host, self.port, self.tls = host, port, tls
        # Twitch PINGs about every 5 minutes; total silence for longer means the
        # connection died quietly (sleep, Wi-Fi change) - reconnect.
        self.idle_timeout = idle_timeout
        self._messages: list[tuple[float, str, str]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.connected = False
        self.total = 0
        self.last_error = ""

    def drain(self) -> list[tuple[float, str, str]]:
        """Returns (and forgets) the messages collected since the last call:
        a list of (arrival unix time, user, text)."""
        with self._lock:
            out, self._messages = self._messages, []
        return out

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        backoff = 2.0
        while not self._stop.is_set():
            try:
                self._session()
                backoff = 2.0
            except OSError as e:
                self.last_error = str(e)
            self.connected = False
            if self._stop.wait(backoff):
                break
            backoff = min(backoff * 2, 60)

    def _session(self) -> None:
        raw = socket.create_connection((self.host, self.port), timeout=10)
        # certifi's certificate bundle: python.org builds of Python on macOS ship
        # without system certificates, which makes plain TLS fail.
        context = ssl.create_default_context(cafile=certifi.where())
        sock = context.wrap_socket(raw, server_hostname=self.host) if self.tls else raw
        sock.settimeout(1.0)                         # wake up every second to check stop()
        with sock:
            nick = f"justinfan{random.randint(10000, 99999)}"
            sock.sendall(f"CAP REQ :twitch.tv/tags\r\nPASS SCHMOOPIIE\r\nNICK {nick}\r\nJOIN #{self.channel}\r\n"
                         .encode())
            self.connected = True
            buffer = b""
            last_data = time.time()
            while not self._stop.is_set():
                try:
                    data = sock.recv(65536)
                except socket.timeout:
                    if time.time() - last_data > self.idle_timeout:
                        raise OSError("chat connection went silent - reconnecting")
                    continue
                if not data:
                    raise OSError("chat connection closed by Twitch")
                last_data = time.time()
                buffer += data
                *lines, buffer = buffer.split(b"\r\n")
                now = time.time()
                for raw_line in lines:
                    line = raw_line.decode("utf-8", "replace")
                    if line.startswith("PING"):
                        sock.sendall(("PONG" + line[4:] + "\r\n").encode())
                        continue
                    msg = parse_privmsg(line)
                    if msg:
                        with self._lock:
                            self._messages.append((now, msg[0], msg[1]))
                        self.total += 1
