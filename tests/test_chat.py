"""Tests for the anonymous Twitch chat reader, against a fake local IRC server."""
import socket
import threading
import time

from clipstudio.watch.chat_twitch import TwitchChat, parse_privmsg


def test_parse_privmsg():
    line = "@badge-info=;display-name=CoolGuy;color=#FF0000 :coolguy!coolguy@coolguy.tmi.twitch.tv PRIVMSG #gta :NO WAY lol"
    assert parse_privmsg(line) == ("coolguy", "NO WAY lol")
    assert parse_privmsg(":a!a@a.tmi.twitch.tv PRIVMSG #gta :what: a :colon") == ("a", "what: a :colon")
    assert parse_privmsg(":tmi.twitch.tv 001 justinfan123 :Welcome, GLHF!") is None
    assert parse_privmsg("PING :tmi.twitch.tv") is None


def test_reader_joins_collects_messages_and_answers_ping():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    received = []

    def fake_twitch():
        conn, _ = server.accept()
        with conn:
            conn.settimeout(5)
            data = b""
            while b"JOIN #somechannel" not in data:
                data += conn.recv(4096)
            received.append(data.decode())
            conn.sendall(b":tmi.twitch.tv 001 justinfan1 :Welcome\r\n"
                         b"PING :tmi.twitch.tv\r\n"
                         b"@display-name=A :usera!usera@usera.tmi.twitch.tv PRIVMSG #somechannel :clip it\r\n"
                         b":userb!userb@userb.tmi.twitch.tv PRIVMSG #somechannel :LMAO\r\n")
            data = b""
            while b"PONG" not in data:
                data += conn.recv(4096)
            received.append(data.decode())
            time.sleep(0.3)

    threading.Thread(target=fake_twitch, daemon=True).start()
    chat = TwitchChat("SomeChannel", host="127.0.0.1", port=port, tls=False)
    chat.start()
    deadline = time.time() + 5
    messages = []
    while time.time() < deadline and len(messages) < 2:
        messages += chat.drain()
        time.sleep(0.05)
    chat.stop()
    server.close()

    assert [(user, text) for _, user, text in messages] == [("usera", "clip it"), ("userb", "LMAO")]
    assert "NICK justinfan" in received[0] and "CAP REQ :twitch.tv/tags" in received[0]
    assert received[1].startswith("PONG :tmi.twitch.tv")
    assert chat.drain() == []                       # drain empties the buffer


def test_silent_connection_is_replaced():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(2)
    port = server.getsockname()[1]
    accepted = []

    def silent_twitch():
        for _ in range(2):
            conn, _ = server.accept()
            accepted.append(conn)                     # never answers: a dead-but-open connection

    threading.Thread(target=silent_twitch, daemon=True).start()
    chat = TwitchChat("somechannel", host="127.0.0.1", port=port, tls=False, idle_timeout=1.0)
    chat.start()
    deadline = time.time() + 8
    while time.time() < deadline and len(accepted) < 2:
        time.sleep(0.1)
    chat.stop()
    server.close()
    assert len(accepted) == 2 and "silent" in chat.last_error
