"""Synthetic server configurations. All addresses and credentials are test data."""
import json
from pathlib import Path
from types import SimpleNamespace

UUID = "bf000d23-0752-40b4-affe-68f7707a9661"
PUBLIC_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
PRIVATE_SENTINEL = "NEVER-EXPORT-SERVER-PRIVATE-KEY"
PASSWORD = "test:@/+#&?中文"
PUBLIC_IP = "93.184.216.34"


# Public certificates and independently computed SPKI hashes. No private keys.
TEST_CERTS = (
    ("""-----BEGIN CERTIFICATE-----
MIIBGzCBw6ADAgECAgEBMAoGCCqGSM49BAMCMA4xDDAKBgNVBAMMA3RsczAeFw0y
MDAxMDEwMDAwMDBaFw00NTAxMDEwMDAwMDBaMA4xDDAKBgNVBAMMA3RsczBZMBMG
ByqGSM49AgEGCCqGSM49AwEHA0IABPfIau5DYSnVzyUQKZhlaJp+qbIqBQ2T6eYU
VgBMUePrZhXjn5xeW4I5ZCcuro34UmcKZp81pjr/ZAKwvWKK/4yjEjAQMA4GA1Ud
EQQHMAWCA3RsczAKBggqhkjOPQQDAgNHADBEAiAxbjlIIfqh9BRcblwk825Zm/bA
aki31BaeuURFJhQQBAIgJrJnkYFGI8dtK6wwcgxUUyDBVprZ315smnkuw0UHjMA=
-----END CERTIFICATE-----
""", "3g0jR1sVTaF9azc9IhexAj7D00EdeOtDltJnglFqhqY="),
    ("""-----BEGIN CERTIFICATE-----
MIIBHTCBw6ADAgECAgECMAoGCCqGSM49BAMCMA4xDDAKBgNVBAMMA3RsczAeFw0y
MDAxMDEwMDAwMDBaFw00NTAxMDEwMDAwMDBaMA4xDDAKBgNVBAMMA3RsczBZMBMG
ByqGSM49AgEGCCqGSM49AwEHA0IABBnClZmvkn5CnVUM2gogQEOzpoqPOqrKKZTT
QowLEfNxEatk1MihYgWqfvnT1lqFQcpgPkV+7aSFWTTVK0ZPjgKjEjAQMA4GA1Ud
EQQHMAWCA3RsczAKBggqhkjOPQQDAgNJADBGAiEA+iS3VFtTSTTRe9TxGFtEfGEw
KCRzdF5qLQBprLsOdr0CIQCYyGY3oS9GsErr280utWcBl96qGAgPvLuZZbfI0QH1
mA==
-----END CERTIFICATE-----
""", "ECyWKtIZj/5k9f6DpRndO1ALxXnvb4ri15k3rq46d7I="),
)


def fixture(root):
    root = Path(root)
    args = SimpleNamespace(settings=root / "private" / "settings.json", conf_dir=root / "conf",
                           output_dir=root / "exports" / "public", caddy_dir=root / "caddy",
                           caddy_binary=Path("caddy"), init_system="systemd")
    for path in (args.settings.parent, args.conf_dir, args.output_dir, args.caddy_dir / "233boy", args.caddy_dir / "sites"):
        path.mkdir(parents=True, exist_ok=True)
    (args.caddy_dir / "Caddyfile").write_text("import " + str(args.caddy_dir) + "/sites/*.conf\n", encoding="utf-8")
    settings = {"version": 2, "enabled": True, "server": PUBLIC_IP,
                "https_port": 443, "token": "a" * 64, "reader_user": "root"}

    def save(name, inbound, reality=False):
        document = {"inbounds": [{"listen": "::", "listen_port": 30000 + len(list(args.conf_dir.glob("*.json"))), **inbound}]}
        if reality:
            document["outbounds"] = [{"type": "direct"}, {"type": "direct", "tag": "public_key_" + PUBLIC_KEY}]
        (args.conf_dir / (name + ".json")).write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

    (root / "bin").mkdir(exist_ok=True)
    (root / "bin/tls.cer").write_text(TEST_CERTS[0][0], encoding="ascii")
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
