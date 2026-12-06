"""Synthetic server configurations. All addresses and credentials are test data."""
import json
from pathlib import Path
from types import SimpleNamespace

UUID = "bf000d23-0752-40b4-affe-68f7707a9661"
PUBLIC_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
PRIVATE_SENTINEL = "NEVER-EXPORT-SERVER-PRIVATE-KEY"
PASSWORD = "test:@/+#&?中文"


def fixture(root):
    root = Path(root)
    args = SimpleNamespace(settings=root / "private" / "settings.json", conf_dir=root / "conf",
                           output_dir=root / "exports" / "public", caddy_dir=root / "caddy",
                           caddy_binary=Path("caddy"), init_system="systemd")
    for path in (args.settings.parent, args.conf_dir, args.output_dir, args.caddy_dir / "233boy", args.caddy_dir / "sites"):
        path.mkdir(parents=True, exist_ok=True)
    (args.caddy_dir / "Caddyfile").write_text("import " + str(args.caddy_dir) + "/sites/*.conf\n", encoding="utf-8")
    settings = {"version": 1, "enabled": True, "server": "203.0.113.10", "domain": "sub.example.com",
                "https_port": 443, "token": "a" * 64, "reader_user": "root"}

    def save(name, inbound, reality=False):
        document = {"inbounds": [{"listen": "::", "listen_port": 30000 + len(list(args.conf_dir.glob("*.json"))), **inbound}]}
        if reality:
            document["outbounds"] = [{"type": "direct"}, {"type": "direct", "tag": "public_key_" + PUBLIC_KEY}]
        (args.conf_dir / (name + ".json")).write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

    tls = {"enabled": True, "server_name": "tls", "certificate_path": str(root / "bin" / "tls.cer"),
           "key_path": PRIVATE_SENTINEL}
    save("VMess-TCP", {"type": "vmess", "users": [{"uuid": UUID}]})
    save("VLESS-REALITY", {"type": "vless", "users": [{"uuid": UUID, "flow": "xtls-rprx-vision"}],
                          "tls": {"enabled": True, "server_name": "example.com", "reality": {
                              "enabled": True, "private_key": PRIVATE_SENTINEL, "short_id": ["ab12"]}}}, True)
    save("Trojan", {"type": "trojan", "users": [{"password": PASSWORD}], "tls": tls})
    save("Shadowsocks", {"type": "shadowsocks", "method": "2022-blake3-aes-128-gcm", "password": "AAAAAAAAAAAAAAAAAAAAAA=="})
    save("Hysteria2", {"type": "hysteria2", "users": [{"password": PASSWORD}], "tls": dict(tls, alpn=["h3"])})
    save("TUIC", {"type": "tuic", "users": [{"uuid": UUID, "password": PASSWORD}], "tls": dict(tls, alpn=["h3"])})
    save("AnyTLS", {"type": "anytls", "users": [{"password": PASSWORD}], "tls": {
        "enabled": True, "certificate_provider": {"type": "acme", "domain": ["anytls.example.com"]}}})
    save("Socks", {"type": "socks", "users": [{"username": "test", "password": PASSWORD}]})
    for index, (network, protocol) in enumerate((("ws", "vmess"), ("httpupgrade", "vless"), ("http", "vless"))):
        domain, port = "node" + str(index) + ".example.com", 31000 + index
        (args.caddy_dir / "233boy" / (domain + ".conf")).write_text(
            domain + ":8443 {\n reverse_proxy /test 127.0.0.1:" + str(port) + "\n}\n", encoding="utf-8")
        save("mapped-" + network, {"type": protocol, "listen": "127.0.0.1", "listen_port": port,
                                  "users": [{"uuid": UUID}], "transport": {"type": network, "path": "/test",
                                                                                 "headers": {"host": domain}}})
    save("VMess-QUIC", {"type": "vmess", "users": [{"uuid": UUID}], "tls": tls, "transport": {"type": "quic"}})
    return args, settings
