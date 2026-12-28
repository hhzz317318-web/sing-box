#!/usr/bin/env python3
"""Local-only subscription export for the 233boy sing-box configuration layout.

No third-party conversion service, Python packages, or server private-key exports.
"""

import argparse
import base64
import contextlib
import copy
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote, urlencode

import hy2_hopping
from config_json import parse_jsonc


FILES = ("v2rayn.txt", "shadowrocket.txt", "mihomo.yaml", "sing-box.json")
CLIENTS = ("v2rayN", "Shadowrocket", "Mihomo", "sing-box")
SUPPORTED = {"vmess", "vless", "trojan", "shadowsocks", "hysteria2", "tuic", "anytls", "socks"}
ACME_DIRECTORY = "https://acme-v02.api.letsencrypt.org/directory"
SNI_MARKER = "# Managed by sb sub: default SNI for IP HTTPS"
SYSTEM_CA_BUNDLES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",
    "/etc/ssl/ca-bundle.pem",
    "/var/lib/ca-certificates/ca-bundle.pem",
)


class SubscriptionError(Exception):
    pass


def create_subscription_context():
    """Use system trust without treating lazily loaded capath CAs as missing."""
    context = ssl.create_default_context()
    if not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED:
        raise SubscriptionError("HTTPS 必须启用证书链和地址校验")
    if context.get_ca_certs():
        return context
    paths = ssl.get_default_verify_paths()
    # Some distro/Python builds have different compiled-in OpenSSL paths.
    # Explicitly try the real system bundle when the default context is empty.
    candidates = [paths.cafile, *SYSTEM_CA_BUNDLES]
    for filename in dict.fromkeys(name for name in candidates if name):
        path = Path(filename)
        if not path.is_file():
            continue
        try:
            context.load_verify_locations(cafile=str(path))
        except (OSError, ssl.SSLError):
            continue
        if context.get_ca_certs():
            return context
    # OpenSSL capath certificates are loaded on demand during the handshake.
    # The later HTTPS check still verifies the actual certificate chain and IP.
    directories = [paths.capath]
    configured = os.environ.get(paths.openssl_capath_env)
    if configured:
        directories.extend(configured.split(os.pathsep))
    for dirname in dict.fromkeys(name for name in directories if name):
        try:
            if any(re.fullmatch(r"[0-9a-fA-F]{8}\.[0-9]+", file.name) and file.is_file()
                   for file in Path(dirname).iterdir()):
                context.load_verify_locations(capath=dirname)
                return context
        except OSError:
            continue
    raise SubscriptionError(
        "未找到可用的系统 CA 根证书；请运行 update-ca-certificates 后重试。"
        "Python 默认 CA 文件=" + str(paths.cafile) + "，CA 目录=" + str(paths.capath))


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def read_json(path):
    text = path.read_text(encoding="utf-8-sig")
    try:
        value = parse_jsonc(text)
    except (ValueError, TypeError):
        raise SubscriptionError("JSON 格式无效") from None
    if not isinstance(value, dict):
        raise SubscriptionError("配置必须是 JSON 对象")
    return value


def hostname(value, domain_only=False):
    value = value.strip().removeprefix("[").removesuffix("]")
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        try:
            value = value.encode("idna").decode("ascii").lower().rstrip(".")
        except UnicodeError:
            raise SubscriptionError("地址或域名无效") from None
        if len(value) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", p)
                                       for p in value.split(".")):
            raise SubscriptionError("地址只能填写 IP 或域名，不能包含协议、路径或端口")
        if domain_only and "." not in value:
            raise SubscriptionError("HTTPS 订阅需要完整域名")
        return value
    if domain_only:
        raise SubscriptionError("HTTPS 订阅请使用独立域名")
    if address.is_unspecified or address.is_loopback or address.is_multicast:
        raise SubscriptionError("节点地址不能是通配、回环或组播地址")
    return str(address)


def port_number(value):
    if isinstance(value, bool):
        raise SubscriptionError("端口无效")
    try:
        port = int(value)
    except (ValueError, TypeError):
        raise SubscriptionError("缺少有效端口") from None
    if not 1 <= port <= 65535:
        raise SubscriptionError("端口应在 1-65535 之间")
    return port


def public_ip(value):
    try:
        address = ipaddress.ip_address(str(value).strip().removeprefix("[").removesuffix("]"))
    except ValueError:
        raise SubscriptionError("订阅地址必须是公网 IP，无需填写域名") from None
    if not address.is_global or address.is_multicast or getattr(address, "scope_id", None) or getattr(address, "ipv4_mapped", None):
        raise SubscriptionError("订阅需要可从公网访问的 IPv4 或 IPv6 地址")
    return str(address)


def endpoint_host(settings):
    if settings.get("version", 1) < 2:
        return hostname(settings["domain"], domain_only=True)
    return public_ip(settings["server"])


def atomic_write(path, text, mode=0o600, gid=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".sub-", dir=path.parent)
    try:
        os.chmod(name, mode)
        if gid is not None and hasattr(os, "chown"):
            os.chown(name, -1, gid)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextlib.contextmanager
def locked(settings_path):
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(settings_path.parent, 0o700)
    with (settings_path.parent / ".lock").open("a+b") as stream:
        if os.name == "posix":
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX)
        else:  # Allows the same generator tests to run on Windows.
            import msvcrt
            stream.write(b"0")
            stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            if os.name == "posix":
                fcntl.flock(stream, fcntl.LOCK_UN)
            else:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def load_settings(args):
    if not args.settings.exists():
        raise SubscriptionError("尚未配置订阅，请运行 sb sub setup")
    settings = read_json(args.settings)
    hostname(settings["server"])
    endpoint_host(settings)
    port_number(settings["https_port"])
    if not re.fullmatch(r"[a-f0-9]{64}", settings.get("token", "")):
        raise SubscriptionError("访问令牌无效，请重新配置订阅")
    return settings


def required(data, key):
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise SubscriptionError("缺少必要字段 " + key)
    return value


def transport_host(transport):
    headers = transport.get("headers", {})
    host = next((v for k, v in headers.items() if k.lower() == "host"), None)
    host = host or transport.get("host", "")
    if isinstance(host, list):
        host = host[0] if host else ""
    return host


def caddy_endpoint(args, inbound):
    transport = inbound.get("transport", {})
    host = transport_host(transport)
    if not host:
        raise SubscriptionError("回环监听节点缺少公开域名，无法导出")
    host = hostname(host, domain_only=True)
    path = args.caddy_dir / "233boy" / (host + ".conf")
    if not path.is_file() or path.is_symlink():
        raise SubscriptionError("未找到脚本管理的 Caddy 入口，请检查 no-auto-tls 配置")
    text = path.read_text(encoding="utf-8")
    site = re.search(r"(?m)^\s*" + re.escape(host) + r":([0-9]+)\s*\{", text)
    upstream = re.search(r"reverse_proxy\s+\S+\s+(?:h2c://)?127\.0\.0\.1:" +
                         str(port_number(inbound.get("listen_port"))) + r"(?:\s|$)", text)
    if not site or not upstream:
        raise SubscriptionError("Caddy 入口与本机监听端口不匹配")
    return host, port_number(site[1])


def client_tls(args, config_path, document, inbound, mapped_host):
    source = inbound.get("tls", {})
    if not source.get("enabled") and not mapped_host:
        return None
    tls = {"enabled": True}
    provider = source.get("certificate_provider", {}) or source.get("acme", {})
    domains = provider.get("domain", [])
    if isinstance(domains, str):
        domains = [domains]
    server_name = mapped_host or source.get("server_name") or (domains[0] if domains else "")
    if server_name:
        tls["server_name"] = hostname(server_name)
    reality = source.get("reality", {})
    if reality.get("enabled"):
        public_key = reality.get("public_key", "")
        for outbound in document.get("outbounds", []):
            tag = outbound.get("tag", "")
            if tag.startswith("public_key_"):
                public_key = tag[len("public_key_"):]
                break
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", public_key):
            raise SubscriptionError("REALITY 缺少公开密钥元数据，请先使用脚本修复该节点")
        short_id = reality.get("short_id", [""])
        short_id = short_id[0] if isinstance(short_id, list) and short_id else short_id or ""
        if not isinstance(short_id, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{2}){0,8}", short_id):
            raise SubscriptionError("REALITY short_id 无效")
        tls["reality"] = {"enabled": True, "public_key": public_key, "short_id": short_id}
        tls["utls"] = {"enabled": True, "fingerprint": "chrome"}
        return tls
    if mapped_host:
        return tls  # Public Caddy certificate, not the backend's certificate.
    if source.get("alpn"):
        tls["alpn"] = list(source["alpn"])
    # Mark the built-in self-signed certificate for pinning by each exporter.
    # Never copy key_path/private_key.
    if not domains:
        cert_path = source.get("certificate_path", "")
        builtin_cert = args.conf_dir.parent / "bin" / "tls.cer"
        if cert_path and Path(cert_path).resolve() == builtin_cert.resolve():
            tls["insecure"] = True
        elif source.get("certificate") or cert_path:
            raise SubscriptionError("自定义 TLS 证书请配置 certificate_provider/acme 域名后导出")
    return tls


class CertificateError(SubscriptionError):
    """Never replace working exports with an unpinned or incomplete refresh."""


def certificate_pins(path):
    try:
        pem = path.read_text(encoding="ascii").strip()
        if pem.count("-----BEGIN CERTIFICATE-----") != 1:
            raise ValueError()
        der = ssl.PEM_cert_to_DER_cert(pem)
        if shutil.which("openssl"):
            # Read once so both pins always describe exactly the same certificate.
            def openssl(arguments, data):
                return subprocess.run(["openssl", *arguments], input=data, capture_output=True,
                                      timeout=5, check=True).stdout
            key = openssl(["x509", "-inform", "DER", "-noout", "-pubkey"], der)
            spki = openssl(["pkey", "-pubin", "-outform", "DER"], key)
        else:
            # Optional fallback for workstations without the OpenSSL CLI.
            from cryptography import x509
            from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
            spki = x509.load_der_x509_certificate(der).public_key().public_bytes(
                Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        if not spki:
            raise ValueError()
        return hashlib.sha256(der).hexdigest(), base64.b64encode(hashlib.sha256(spki).digest()).decode("ascii")
    except (OSError, ImportError, ValueError, subprocess.SubprocessError):
        raise CertificateError("无法固定自签名证书，请检查 bin/tls.cer 和 OpenSSL。已停止生成订阅。") from None


def node_outbounds(args, settings):
    nodes, skipped, seen = [], [], set()
    # All direct self-signed inbounds share one certificate per export.
    pins = None
    try:
        hop_state = hy2_hopping.read_state(args.conf_dir.parent / "hy2-hopping" / "state.json")
    except hy2_hopping.HoppingError as error:
        raise SubscriptionError(str(error)) from None
    if not args.conf_dir.is_dir():
        raise SubscriptionError("本机节点配置目录不存在")
    for path in sorted(args.conf_dir.glob("*.json")):
        if "dynamic-port-" in path.name and "-link" in path.name:
            continue
        try:
            if path.is_symlink() or path.stat().st_size > 1024 * 1024:
                raise SubscriptionError("忽略符号链接或过大的配置文件")
            try:
                document = read_json(path)
            except SubscriptionError:
                raise SubscriptionError("节点文件 " + path.name + " 格式无效；请修复后刷新") from None
            inbounds = document.get("inbounds", [])
            if not isinstance(inbounds, list):
                raise SubscriptionError("inbounds 必须是数组")
            for inbound_index, inbound in enumerate(inbounds, 1):
                protocol = inbound.get("type")
                if protocol not in SUPPORTED:
                    skipped.append({"file": path.name, "reason": "非可订阅协议：" + str(protocol)})
                    continue
                mapped_host = ""
                server, port = settings["server"], port_number(inbound.get("listen_port"))
                if inbound.get("listen") in ("127.0.0.1", "::1", "localhost"):
                    mapped_host, port = caddy_endpoint(args, inbound)
                    server = mapped_host
                tls = client_tls(args, path, document, inbound, mapped_host)
                provider = inbound.get("tls", {}).get("certificate_provider", {}) or inbound.get("tls", {}).get("acme", {})
                if not mapped_host and provider.get("domain"):
                    domains = provider["domain"]
                    server = hostname(domains[0] if isinstance(domains, list) else domains)
                transport = inbound.get("transport", {})
                if transport.get("type", "") not in ("", "ws", "http", "httpupgrade", "grpc", "quic"):
                    raise SubscriptionError("不支持的传输类型")
                users = inbound.get("users") or [{}]
                for user_index, user in enumerate(users, 1):
                    node = {"type": protocol, "tag": "node-" + path.stem,
                            "server": server, "server_port": port}
                    if len(inbounds) > 1:
                        node["tag"] += "-" + str(inbound_index)
                    if len(users) > 1:
                        node["tag"] += "-user" + str(user_index)
                    if protocol in ("vmess", "vless", "tuic"):
                        node["uuid"] = required(user, "uuid")
                    if protocol in ("trojan", "hysteria2", "tuic", "anytls"):
                        node["password"] = required(user, "password")
                    if protocol == "vmess":
                        node["security"] = "auto"
                        node["alter_id"] = user.get("alterId", 0)
                    if protocol == "vless" and user.get("flow"):
                        node["flow"] = user["flow"]
                    if protocol == "shadowsocks":
                        node["method"] = required(inbound, "method")
                        node["password"] = required(inbound, "password")
                        if user.get("password"):
                            node["password"] += ":" + user["password"]
                    if protocol == "tuic":
                        node["congestion_control"] = inbound.get("congestion_control", "bbr")
                    if protocol == "hysteria2" and inbound.get("obfs"):
                        node["obfs"] = {"type": required(inbound["obfs"], "type"),
                                        "password": required(inbound["obfs"], "password")}
                    if protocol == "hysteria2":
                        ports = hy2_hopping.client_range(hop_state, path.name, inbound_index - 1, port,
                                                         server, inbound.get("listen", "::"))
                        if ports:
                            node["server_ports"] = [ports.replace("-", ":")]
                            node["hop_interval"] = str(hy2_hopping.INTERVAL) + "s"
                            node["_hy2_hop_range"] = ports
                    if protocol == "socks":
                        node.update({"version": "5", "username": required(user, "username"),
                                     "password": required(user, "password")})
                    if tls:
                        node["tls"] = copy.deepcopy(tls)
                        if tls.get("insecure"):
                            if pins is None:
                                pins = certificate_pins(args.conf_dir.parent / "bin" / "tls.cer")
                            node["_certificate_sha256"], node["_spki_sha256"] = pins
                    if transport:
                        # Whitelist client transport fields, not the full inbound.
                        node["transport"] = {key: copy.deepcopy(transport[key]) for key in
                                             ("type", "path", "host", "headers", "method", "service_name",
                                              "max_early_data", "early_data_header_name") if key in transport}
                    identity = json.dumps({k: v for k, v in node.items() if k != "tag"}, sort_keys=True)
                    if identity not in seen:
                        nodes.append(node)
                        seen.add(identity)
        except CertificateError:
            raise
        except (SubscriptionError, OSError, ValueError, TypeError, AttributeError, KeyError) as error:
            # Never print the JSON or credentials from an invalid input.
            if isinstance(error, SubscriptionError) and "格式无效；请修复" in str(error):
                raise
            reason = str(error) if isinstance(error, SubscriptionError) else "配置字段或文件读取无效"
            skipped.append({"file": path.name, "reason": reason})
    return nodes, skipped


def b64(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def authority(server, port):
    return ("[" + server + "]" if ":" in server else server) + ":" + str(port)


def uri(node):
    protocol, tls, transport = node["type"], node.get("tls", {}), node.get("transport", {})
    network = transport.get("type", "tcp")
    host = transport_host(transport)
    if protocol == "vmess":
        value = {"v": "2", "ps": node["tag"], "add": node["server"], "port": str(node["server_port"]),
                 "id": node["uuid"], "aid": str(node.get("alter_id", 0)), "scy": "auto", "type": "none",
                 "net": "h2" if network == "http" and tls else network,
                 "host": host, "path": transport.get("path", ""), "tls": "tls" if tls else ""}
        if tls:
            value.update(sni=tls.get("server_name", ""), alpn=",".join(tls.get("alpn", [])))
            if tls.get("insecure"):
                value["allowInsecure"] = "1"
        return "vmess://" + b64(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
    if protocol == "shadowsocks":
        credentials = b64(node["method"] + ":" + node["password"])
        return "ss://" + credentials + "@" + authority(node["server"], node["server_port"]) + "#" + quote(node["tag"], safe="")
    if protocol == "socks":
        credentials = b64(node["username"] + ":" + node["password"])
    elif protocol == "tuic":
        credentials = quote(node["uuid"], safe="") + ":" + quote(node["password"], safe="")
    else:
        credentials = quote(node["uuid"] if protocol == "vless" else node["password"], safe="")
    query = {}
    if protocol in ("vless", "trojan"):
        query.update(type="h2" if network == "http" and tls else network,
                     security="reality" if tls.get("reality") else "tls" if tls else "none")
        if protocol == "vless":
            query["encryption"] = "none"
        if node.get("flow"):
            query["flow"] = node["flow"]
        if transport.get("path"):
            query["path"] = transport["path"]
        if host:
            query["host"] = host
        if transport.get("service_name"):
            query["serviceName"] = transport["service_name"]
    if tls:
        if tls.get("server_name"):
            query["sni"] = tls["server_name"]
        if tls.get("alpn"):
            query["alpn"] = ",".join(tls["alpn"])
        if protocol == "hysteria2" and (tls.get("insecure") or "_certificate_sha256" in node):
            pin = node.get("_certificate_sha256")
            if not isinstance(pin, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", pin):
                raise CertificateError("Hy2 自签名证书指纹无效，已停止生成订阅。")
            query["pinSHA256"] = pin
        elif tls.get("insecure"):
            query.update(insecure="1", allowInsecure="1")
        if tls.get("reality"):
            query.update(pbk=tls["reality"]["public_key"], sid=tls["reality"]["short_id"], fp="chrome")
    if protocol == "tuic":
        query["congestion_control"] = node["congestion_control"]
    if protocol == "hysteria2" and node.get("_hy2_hop_range"):
        # v2rayN/System.Uri needs a numeric authority port. These two GUI
        # subscriptions carry the range in the established mport extension.
        query["mport"] = node["_hy2_hop_range"]
    if node.get("obfs"):
        query.update(obfs=node["obfs"]["type"], **{"obfs-password": node["obfs"]["password"]})
    return (protocol + "://" + credentials + "@" + authority(node["server"], node["server_port"]) +
            ("?" + urlencode(query, quote_via=quote) if query else "") + "#" + quote(node["tag"], safe=""))


def mihomo_node(node):
    protocol, tls, transport = node["type"], node.get("tls", {}), node.get("transport", {})
    network = transport.get("type", "tcp")
    if network == "quic":
        raise SubscriptionError("Mihomo 不支持 V2Ray QUIC 传输")
    result = {"name": node["tag"], "type": {"shadowsocks": "ss", "socks": "socks5"}.get(protocol, protocol),
              "server": node["server"], "port": node["server_port"], "udp": True}
    for key in ("uuid", "password", "username", "flow"):
        if key in node:
            result[key] = node[key]
    if protocol == "shadowsocks":
        result["cipher"] = node["method"]
    if protocol == "vmess":
        result.update(cipher="auto", alterId=node.get("alter_id", 0))
    if protocol == "tuic":
        result["congestion-controller"] = node["congestion_control"]
    if protocol == "hysteria2" and node.get("_hy2_hop_range"):
        result["ports"] = node["_hy2_hop_range"]
        result["hop-interval"] = hy2_hopping.INTERVAL
    if tls:
        if protocol in ("vmess", "vless"):
            result["tls"] = True
        result["servername" if protocol == "vmess" else "sni"] = tls.get("server_name", node["server"])
        result["skip-cert-verify"] = False
        if node.get("_certificate_sha256"):
            result["fingerprint"] = node["_certificate_sha256"]
        if tls.get("alpn"):
            result["alpn"] = tls["alpn"]
        if tls.get("reality"):
            result["reality-opts"] = {"public-key": tls["reality"]["public_key"], "short-id": tls["reality"]["short_id"]}
            result["client-fingerprint"] = "chrome"
    if node.get("obfs"):
        result.update(obfs=node["obfs"]["type"], **{"obfs-password": node["obfs"]["password"]})
    if network != "tcp":
        result["network"] = network
        if network in ("ws", "httpupgrade"):
            result["network"] = "ws"
            opts = {"path": transport.get("path", "/"), "headers": transport.get("headers", {})}
            if network == "httpupgrade":
                opts["v2ray-http-upgrade"] = True
            for source, target in (("max_early_data", "max-early-data"), ("early_data_header_name", "early-data-header-name")):
                if source in transport:
                    opts[target] = transport[source]
            result["ws-opts"] = opts
        elif network == "http":
            host = transport_host(transport)
            if tls:
                result.update(network="h2", **{"h2-opts": {"path": transport.get("path", "/"), "host": [host] if host else []}})
            else:
                result["http-opts"] = {"method": transport.get("method", "GET"), "path": [transport.get("path", "/")],
                                       "headers": {"Host": [host]} if host else {}}
        elif network == "grpc":
            result["grpc-opts"] = {"grpc-service-name": transport.get("service_name", "")}
    return result


def sing_box_node(node):
    result = {key: value for key, value in node.items() if not key.startswith("_")}
    if node.get("tls", {}).get("insecure"):
        tls = result["tls"] = dict(node["tls"])
        tls.pop("insecure")
        tls["certificate_public_key_sha256"] = [node["_spki_sha256"]]
        tls.setdefault("server_name", "tls")
    return result


def render(args, settings):
    nodes, skipped = node_outbounds(args, settings)
    report = {"nodes": len(nodes), "clients": {}, "skipped": skipped, "warnings": []}
    self_signed = {node["type"] for node in nodes if node.get("tls", {}).get("insecure")}
    if self_signed:
        report["warnings"].append("自签名节点的完整配置需 sing-box 1.13+ 或支持证书指纹的 Mihomo。")
    if "hysteria2" in self_signed:
        report["warnings"].append("Hy2 自签名分享链接使用 pinSHA256，请确认客户端和所选内核会拒绝错误指纹。")
    if "anytls" in self_signed:
        report["warnings"].append("AnyTLS 自签名分享链接跳过证书验证，未固定证书。请使用完整配置或受信任的域名证书。")
    if self_signed - {"hysteria2", "anytls"}:
        report["warnings"].append("其他自签名协议的分享链接可能跳过验证，请在客户端核对并固定证书指纹。")
    if any(node.get("_hy2_hop_range") for node in nodes):
        report["warnings"].append(
            f"Hy2 跳跃每个节点使用 {hy2_hopping.SIZE} 个外部 UDP 端口，请用 sb hy2-hop status 核对范围。"
            "请按需配置云安全组，UFW 只需允许转发后的监听端口。不支持跳跃的客户端可能只使用单端口。")
    links = []
    for node in nodes:
        # Raw URI cannot reliably represent sing-box's HTTP/QUIC transports in all clients.
        if node.get("transport", {}).get("type") in ("http", "quic"):
            report["skipped"].append({"file": node["tag"], "clients": ["v2rayN", "Shadowrocket"],
                                       "reason": "此传输仅导出到能准确表达它的完整配置；建议使用 TCP/WS/HTTPUpgrade"})
            continue
        links.append(uri(node))
    outputs = {"v2rayn.txt": b64("\n".join(links)) + "\n", "shadowrocket.txt": b64("\n".join(links)) + "\n"}
    proxies = []
    for node in nodes:
        try:
            proxies.append(mihomo_node(node))
        except SubscriptionError as error:
            report["skipped"].append({"file": node["tag"], "clients": ["Mihomo"], "reason": str(error)})
    # JSON is valid YAML 1.2. This avoids a PyYAML dependency and escaping bugs.
    outputs["mihomo.yaml"] = json_text({"mixed-port": 7890, "allow-lan": False, "mode": "rule", "log-level": "info",
                                         "proxies": proxies, "proxy-groups": [{"name": "PROXY", "type": "select",
                                         "proxies": [p["name"] for p in proxies] + ["DIRECT"]}], "rules": ["MATCH,PROXY"]})
    sing_box_nodes = [sing_box_node(node) for node in nodes]
    outputs["sing-box.json"] = json_text({
        "log": {"level": "warn"},
        "dns": {"servers": [{"type": "local", "tag": "local-dns"},
                            {"type": "https", "tag": "proxy-dns", "server": "1.1.1.1", "detour": "PROXY"}], "final": "proxy-dns"},
        "inbounds": [{"type": "tun", "tag": "tun-in", "address": ["172.19.0.1/30"], "auto_route": True, "strict_route": True}],
        "outbounds": [{"type": "selector", "tag": "PROXY", "outbounds": [n["tag"] for n in nodes] + ["DIRECT"]}] +
                     sing_box_nodes + [{"type": "direct", "tag": "DIRECT"}],
        "route": {"auto_detect_interface": True, "default_domain_resolver": "local-dns",
                  "rules": [{"protocol": "dns", "action": "hijack-dns"}], "final": "PROXY"}})
    report["clients"] = dict(zip(CLIENTS, (len(links), len(links), len(proxies), len(nodes))))
    return outputs, report


def output_access(settings):
    reader = settings.get("reader_user", "root")
    if reader != "root" and os.name == "posix":
        import pwd
        try:
            return pwd.getpwnam(reader).pw_gid
        except KeyError:
            raise SubscriptionError("Caddy 服务用户不存在") from None
    return None


def prepare_output_directory(args, settings):
    gid = output_access(settings)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    if gid is not None:
        os.chown(args.output_dir.parent, -1, gid)
        os.chown(args.output_dir, -1, gid)
    os.chmod(args.output_dir.parent, 0o750 if gid is not None else 0o700)
    os.chmod(args.output_dir, 0o750 if gid is not None else 0o700)
    return gid


def discard_generation(path, parent):
    """Remove only a directory created by this publisher, never a link target."""
    if path is None or path.is_symlink() or not path.exists():
        return
    if path.parent.resolve() != parent.resolve() or not path.name.startswith((".sub-generation-", ".sub-previous-")):
        raise SubscriptionError("拒绝清理非订阅生成目录")
    shutil.rmtree(path)


@contextlib.contextmanager
def output_publication(args, settings, outputs, report):
    """Stage a complete batch; Linux readers see a single atomic link switch."""
    gid = prepare_output_directory(args, settings)
    parent = args.output_dir.parent
    stage = Path(tempfile.mkdtemp(prefix=".sub-generation-", dir=parent))
    previous_dir = None
    previous_link = os.readlink(args.output_dir) if args.output_dir.is_symlink() else None
    previous_target = args.output_dir.resolve() if previous_link is not None else None
    link = None
    switched = False
    committed = False
    report_changed = False
    report_path = args.settings.parent / "report.json"
    old_report = report_path.read_text(encoding="utf-8") if report_path.exists() else None
    report_attributes = ((report_path.stat().st_mode & 0o777,
                          report_path.stat().st_gid if os.name == "posix" else None)
                         if old_report is not None else (0o600, None))
    try:
        os.chmod(stage, 0o750 if gid is not None else 0o700)
        if gid is not None:
            os.chown(stage, -1, gid)
        for name, text in outputs.items():
            if name not in FILES:
                raise SubscriptionError("订阅输出文件名无效")
            atomic_write(stage / name, text, 0o640 if gid is not None else 0o600, gid)
        # Status commands use the same lock, so the report can be prepared before
        # the public switch. Failure at either step restores the previous batch.
        atomic_write(report_path, json_text(report))
        report_changed = True
        if os.name == "posix":
            fd, temporary_link = tempfile.mkstemp(prefix=".sub-link-", dir=parent)
            os.close(fd)
            link = Path(temporary_link)
            link.unlink()
            os.symlink(stage.name, link, target_is_directory=True)
        if previous_link is None:
            # One-time migration of the old real directory (also used by Windows
            # validation, where creating symlinks requires special privileges).
            previous_dir = Path(tempfile.mkdtemp(prefix=".sub-previous-", dir=parent))
            previous_dir.rmdir()
            os.replace(args.output_dir, previous_dir)
        os.replace(link if link is not None else stage, args.output_dir)
        switched = True
        yield
        committed = True
    finally:
        if not committed:
            if switched and previous_link is not None:
                os.symlink(previous_link, link, target_is_directory=True)
                os.replace(link, args.output_dir)
            elif previous_dir is not None and previous_dir.exists():
                if switched:
                    if args.output_dir.is_symlink():
                        args.output_dir.unlink()
                    else:
                        os.replace(args.output_dir, stage)
                os.replace(previous_dir, args.output_dir)
            if report_changed:
                if old_report is None:
                    report_path.unlink(missing_ok=True)
                else:
                    atomic_write(report_path, old_report, *report_attributes)
        if link is not None:
            link.unlink(missing_ok=True)
        if committed:
            try:
                discard_generation(previous_dir, parent)
                if previous_target is not None:
                    # Never remove an operator-managed external link target.
                    if previous_target.parent == parent.resolve() and previous_target.name.startswith(".sub-generation-"):
                        discard_generation(previous_target, parent)
            except OSError:
                # Cleanup failure must not turn a committed publication into an
                # apparent failure. The old directory remains private/unserved.
                pass
        if not committed or os.name != "posix":
            discard_generation(stage, parent)


def write_outputs(args, settings, outputs, report):
    with output_publication(args, settings, outputs, report):
        pass


def caddy_site(args, settings):
    server = public_ip(settings["server"])
    token = settings["token"]
    paths = " ".join("/sub/" + token + "/" + name for name in FILES)
    root = json.dumps(str(args.output_dir).replace("\\", "/"), ensure_ascii=False)
    return ("# Managed by sb sub; only exact token paths are served.\n" +
            "https://" + authority(server, settings["https_port"]) + " {\n" +
            "  tls {\n" +
            "    issuer acme " + ACME_DIRECTORY + " {\n" +
            "      profile shortlived\n" +
            "    }\n  }\n" +
            "  @subscription path " + paths + "\n" +
            "  handle @subscription {\n" +
            "    uri strip_prefix /sub/" + token + "\n" +
            "    root * " + root + "\n" +
            '    header Cache-Control "private, no-store"\n' +
            '    header X-Content-Type-Options "nosniff"\n' +
            "    file_server\n  }\n  handle {\n    respond 404\n  }\n}\n")


def caddy_ip_defaults(text, settings):
    # IP HTTPS clients normally omit SNI. This also supports a public IP behind NAT.
    managed = re.compile(r"(?m)^[ \t]*" + re.escape(SNI_MARKER) + r"\n[ \t]*default_sni[^\n]*\n?")
    text = managed.sub("", text)
    if not settings["enabled"]:
        return text
    server = public_ip(settings["server"])
    existing = re.search(r"(?m)^[ \t]*default_sni[ \t]+([^\s#]+)", text)
    if existing:
        if existing[1].strip('"') != server:
            raise SubscriptionError("Caddy 已设置其他 default_sni，请先检查现有配置")
        return text
    option = "  " + SNI_MARKER + "\n  default_sni " + server + "\n"
    meaningful = re.sub(r"(?m)^[ \t]*(?:#[^\n]*)?\n", "", text).lstrip()
    if meaningful.startswith("{"):
        opening = re.search(r"(?m)^[ \t]*\{[ \t]*(?:#[^\n]*)?\n", text)
        if not opening:
            raise SubscriptionError("无法安全识别 Caddy 全局配置块")
        return text[:opening.end()] + option + text[opening.end():]
    return "{\n" + option + "}\n" + text


def require_caddy_version(args):
    try:
        value = subprocess.run([str(args.caddy_binary), "version"], capture_output=True, text=True,
                               check=True, timeout=10).stdout
        match = re.search(r"v?(\d+)\.(\d+)\.(\d+)", value)
    except (OSError, subprocess.SubprocessError):
        raise SubscriptionError("无法运行 Caddy，请先检查安装") from None
    if not match or tuple(map(int, match.groups())) < (2, 11, 1):
        raise SubscriptionError("公网 IP 证书需要 Caddy 2.11.1+，请先运行 sb update caddy 后重试")


def wait_for_https(settings, timeout=180, context=None):
    server = public_ip(settings["server"])
    context = context or create_subscription_context()
    if not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED:
        raise SubscriptionError("HTTPS 检查必须验证证书链和 IP 地址")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for loopback in ("127.0.0.1", "::1"):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                with socket.create_connection((loopback, settings["https_port"]), timeout=min(3, remaining)) as connection:
                    with context.wrap_socket(connection, server_hostname=server):
                        return
            except OSError:
                continue
        time.sleep(min(2, max(0, deadline - time.monotonic())))
    raise SubscriptionError("HTTPS IP 证书未就绪，请确认公网 TCP 80/443 可达，并检查 Caddy 证书签发日志")


def restart_caddy(args):
    if args.init_system == "systemd":
        command = ["systemctl", "restart", "caddy"]
    else:
        command = ["rc-service", "caddy", "restart"]
    subprocess.run(command, check=True, timeout=90, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def apply_settings(args, settings, restart=restart_caddy):
    """Validate, publish and restart; restore all previous files on failure."""
    outputs, report = render(args, settings) if settings["enabled"] else ({}, {"nodes": 0, "clients": {}, "skipped": []})
    site = args.caddy_dir / "sites" / "sing-box-subscription.conf"
    caddyfile = args.caddy_dir / "Caddyfile"
    if not caddyfile.is_file() or not re.search(r"(?m)^\s*import\s+\"?" + re.escape(str(args.caddy_dir)) + r"/sites/\*\.conf\"?\s*$",
                                               caddyfile.read_text(encoding="utf-8")):
        raise SubscriptionError("Caddyfile 未导入 sites/*.conf；请先检查已有 Caddy 配置，脚本不会覆盖它")
    if caddyfile.is_symlink():
        raise SubscriptionError("Caddyfile 是符号链接，请先检查配置管理方式")
    new_caddyfile = caddy_ip_defaults(caddyfile.read_text(encoding="utf-8"), settings)
    if settings["enabled"]:
        server = public_ip(settings["server"])
        site_name = re.escape(authority(server, settings["https_port"]))
        if settings["https_port"] == 443:
            host_only = "[" + server + "]" if ":" in server else server
            site_name = "(?:" + site_name + "|" + re.escape(host_only) + ")"
        for other in args.caddy_dir.rglob("*.conf"):
            if other != site and re.search(r"(?m)^\s*(?:https://)?" + site_name + r"\s*\{",
                                            other.read_text(encoding="utf-8")):
                raise SubscriptionError("该 IP 的 HTTPS 入口已用于其他站点，请检查现有配置或使用其他 HTTPS 端口")
    paths = [args.settings, site, caddyfile]
    previous = {path: (path.read_text(encoding="utf-8") if path.exists() else None) for path in paths}
    attributes = {path: (path.stat().st_mode & 0o777, path.stat().st_gid if os.name == "posix" else None)
                  for path in paths if path.exists()}
    old_settings = read_json(args.settings) if args.settings.exists() else settings
    restarted = False
    try:
        with output_publication(args, settings, outputs, report):
            atomic_write(caddyfile, new_caddyfile, *attributes[caddyfile])
            if settings["enabled"]:
                gid = output_access(settings)
                atomic_write(site, caddy_site(args, settings), 0o640 if gid is not None else 0o600, gid)
            else:
                site.unlink(missing_ok=True)
            subprocess.run([str(args.caddy_binary), "validate", "--config", str(caddyfile), "--adapter", "caddyfile"],
                           check=True, timeout=45, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            restarted = True
            restart(args)
            if settings["enabled"]:
                wait_for_https(settings, getattr(args, "certificate_timeout", 180))
            atomic_write(args.settings, json_text(settings))
    except (OSError, subprocess.SubprocessError, SubscriptionError, KeyboardInterrupt) as error:
        prepare_output_directory(args, old_settings)
        for path, text in previous.items():
            if text is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write(path, text, *attributes[path])
        if restarted:
            try:
                restart(args)
            except (OSError, subprocess.SubprocessError):
                raise SubscriptionError("Caddy 启动失败，文件已恢复；请检查 Caddy 服务状态") from None
        reason = "操作已取消" if isinstance(error, KeyboardInterrupt) else str(error) if isinstance(error, SubscriptionError) else "Caddy 配置检查或启动失败"
        raise SubscriptionError(reason + "；已恢复此前订阅配置") from error
    return report


def observed_ip(server):
    """Check only the configured address family. Never put a token into argv."""
    family = "-4" if ipaddress.ip_address(server).version == 4 else "-6"
    for url in ("https://one.one.one.one/cdn-cgi/trace", "https://api64.ipify.org"):
        try:
            result = subprocess.run(["wget", family, "--no-proxy", "--timeout=4", "--tries=1", "-qO-", url],
                                    timeout=6, check=True, capture_output=True)
            value = result.stdout.decode("ascii").strip()
            if "cdn-cgi" in url:
                value = next(line[3:] for line in value.splitlines() if line.startswith("ip="))
            return public_ip(value)
        except (OSError, subprocess.SubprocessError, SubscriptionError, UnicodeError, StopIteration):
            continue
    return None


def service_active(init_system, service="caddy"):
    command = (["systemctl", "is-active", "--quiet", service] if init_system == "systemd"
               else ["rc-service", service, "status"])
    try:
        return subprocess.run(command, timeout=5, capture_output=True).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def check_routes(args, settings, context):
    """Connect strictly to loopback. Validate the public identity before sending any path."""
    if not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED:
        raise SubscriptionError("健康检查要求验证证书链和地址")
    host = endpoint_host(settings)
    port = port_number(settings["https_port"])
    expires, passed = None, 0
    for filename in FILES:
        for loopback in ("127.0.0.1", "::1"):
            try:
                with socket.create_connection((loopback, port), timeout=4) as raw:
                    with context.wrap_socket(raw, server_hostname=host) as tls:
                        expiry = ssl.cert_time_to_seconds(tls.getpeercert()["notAfter"])
                        expires = min(expires, expiry) if expires else expiry
                        path = "/sub/" + settings["token"] + "/" + filename
                        request = f"GET {path} HTTP/1.1\r\nHost: {authority(host, port)}\r\nConnection: close\r\n\r\n"
                        tls.sendall(request.encode("ascii"))
                        with http.client.HTTPResponse(tls) as response:
                            response.begin()
                            target = args.output_dir / filename
                            if response.status == 200 and target.is_file() and not target.is_symlink():
                                expected = target.read_bytes()
                                if expected and response.read(len(expected) + 1) == expected:
                                    passed += 1
                        break
            except (OSError, http.client.HTTPException, KeyError, ValueError):
                continue
    return expires, passed


def credential_permissions_ok(args, settings):
    """Check the files containing tokens or node credentials without changing them."""
    if os.name != "posix":
        return True
    try:
        gid = output_access(settings)
        shared = [args.output_dir / name for name in FILES]
        if settings.get("version", 1) >= 2:
            shared.append(args.caddy_dir / "sites" / "sing-box-subscription.conf")
        for path in [args.settings, *shared]:
            if path.is_symlink() or not path.is_file():
                return False
            info = path.stat()
            group_read = path != args.settings and gid is not None and info.st_gid == gid
            allowed = 0o640 if group_read else 0o600
            if info.st_uid != os.geteuid() or (info.st_mode & 0o777) & ~allowed:
                return False
    except (OSError, SubscriptionError):
        return False
    return True


def health(args, settings, *, upgrade=False, renderer=None):
    """Use the same checks during upgrades, with external observations advisory."""
    if not settings.get("enabled"):
        print("订阅已关闭，未发起网络检查。")
        return 1
    ok = service_active(args.init_system)
    print("Caddy 正在运行" if ok else "未能确认 Caddy 运行状态")
    if not credential_permissions_ok(args, settings):
        print("订阅凭据文件缺失或权限异常，请检查设置、Caddy 订阅配置和导出文件的所有者与读写权限。")
        ok = False
    if settings.get("version", 1) >= 2:
        server = public_ip(settings["server"])
        current = observed_ip(server)
        if current == server:
            print("公网出口 IP 与订阅地址一致")
        else:
            print("无法检测公网出口 IP" if not current else "公网出口 IP 与订阅地址不同，请核对多 IP 或 NAT 配置")
            if not upgrade:
                ok = False
            else:
                print("警告：出口 IP 检测异常，请另行核对。")
    else:
        print("旧版域名订阅，跳过公网 IP 比对")
    # A working HTTP route may still serve an old generation after a key change.
    try:
        current_files, report = (renderer or render)(args, settings)
        fresh = set(current_files) == set(FILES) and all(not (args.output_dir / name).is_symlink() and
                    (args.output_dir / name).read_bytes() == content.encode("utf-8")
                    for name, content in current_files.items())
    except (SubscriptionError, OSError, ValueError, TypeError, KeyError, AttributeError):
        fresh = False
    if not fresh:
        print("已发布订阅与当前配置不一致或无法生成，请检查节点和证书后运行 sb sub refresh。")
        ok = False
    else:
        for client, count in report["clients"].items():
            print(f"{client} 可导入节点 {count} 个")
            if count == 0:
                ok = False
        if not report["nodes"]:
            ok = False
            print("没有可导出的节点。若已删除全部节点，请核对客户端是否保留了旧配置。")
        elif not all(report["clients"].values()):
            print("部分客户端没有可导入的节点，请运行 sb sub status 检查协议兼容性。")
        if report["skipped"]:
            print(f"生成时有 {len(report['skipped'])} 条跳过记录，详情见 sb sub status。")
    try:
        count = hy2_hopping.check_runtime(args.conf_dir)
        if count is None:
            print("Hy2 未配置跳跃，跳过 NAT 核对。")
        elif count == 0:
            print("Hy2 跳跃已关闭，未发现残留的受管 NAT 规则。")
        else:
            print(f"Hy2 跳跃正常，已核对 {count} 条运行中的 NAT 规则。")
    except (hy2_hopping.HoppingError, OSError, ValueError) as error:
        reason = str(error) if isinstance(error, hy2_hopping.HoppingError) else "无法读取配置或规则"
        print("Hy2 跳跃检查异常，" + reason + "。请运行 sb hy2-hop status 核对。")
        ok = False
    expires, passed = check_routes(args, settings, create_subscription_context())
    if expires is None:
        print("本机 HTTPS 连接失败或证书链、地址校验失败")
        ok = False
    else:
        hours = (expires - time.time()) / 3600
        print(f"HTTPS 证书剩余 {hours:.1f} 小时")
        if hours < 24:
            print("证书不足 24 小时到期，请检查 Caddy 续期日志和验证端口")
            if not upgrade or hours <= 0:
                ok = False
    print(f"本机 HTTPS 订阅内容核对通过 {passed}/{len(FILES)}，公网可达性需从外部确认。")
    ok = ok and passed == len(FILES)
    print("订阅健康检查通过。" if ok else "订阅健康检查未通过，请检查上述提示。")
    return 0 if ok else 1


def print_urls(settings):
    if not settings.get("enabled"):
        print("订阅已关闭")
        return
    host = endpoint_host(settings)
    host = "[" + host + "]" if ":" in host else host
    base = "https://" + host + (":" + str(settings["https_port"]) if settings["https_port"] != 443 else "")
    if settings.get("version", 1) < 2:
        print("当前为旧版域名配置，运行 sb sub setup 可切换到公网 IP HTTPS 订阅")
    print("请按密码保管订阅链接，持有链接即可下载全部节点凭据。"
          "重置令牌仅撤销旧链接，泄露后还需更换相关节点密码或 UUID。", file=sys.stderr)
    for client, filename in zip(CLIENTS, FILES):
        print(client + ": " + base + "/sub/" + settings["token"] + "/" + filename)


def main():
    parser = argparse.ArgumentParser(description="本机 sing-box 节点订阅，不请求外部转换服务")
    parser.add_argument("--settings", type=Path, default=Path("/etc/sing-box/subscription/settings.json"))
    parser.add_argument("--conf-dir", type=Path, default=Path("/etc/sing-box/conf"))
    parser.add_argument("--output-dir", type=Path, default=Path("/var/lib/sing-box-sub/public"))
    parser.add_argument("--caddy-dir", type=Path, default=Path("/etc/caddy"))
    parser.add_argument("--caddy-binary", type=Path, default=Path("/usr/local/bin/caddy"))
    parser.add_argument("--init-system", choices=("systemd", "openrc"), default="systemd")
    parser.add_argument("--certificate-timeout", type=int, default=180)
    commands = parser.add_subparsers(dest="command", required=True)
    for action in ("setup", "validate-input"):
        setup = commands.add_parser(action)
        setup.add_argument("--server", required=True)
        setup.add_argument("--https-port", type=int, default=443)
        setup.add_argument("--reader-user", default="root")
    for command in ("refresh", "urls", "status", "reset-token", "disable", "check-caddy", "check-ca", "health"):
        commands.add_parser(command)
    args = parser.parse_args()
    try:
        if args.command == "validate-input":
            public_ip(args.server)
            port_number(args.https_port)
            return 0
        if args.command == "check-caddy":
            require_caddy_version(args)
            return 0
        if args.command == "check-ca":
            create_subscription_context()
            return 0
        if args.command == "health":
            return health(args, load_settings(args))
        with locked(args.settings):
            if args.command == "setup":
                require_caddy_version(args)
                old = load_settings(args) if args.settings.exists() else {}
                settings = {"version": 2, "enabled": True, "server": public_ip(args.server), "https_port": port_number(args.https_port),
                            "token": old["token"] if old.get("enabled") else secrets.token_hex(32), "reader_user": args.reader_user}
                report = apply_settings(args, settings)
                print(json_text(report))
                print_urls(settings)
                return 0
            settings = load_settings(args)
            if args.command == "urls":
                print_urls(settings)
            elif args.command == "status":
                print("订阅状态：" + ("开启" if settings.get("enabled") else "关闭"))
                report_path = args.settings.parent / "report.json"
                if settings.get("enabled") and report_path.exists():
                    print(json_text(read_json(report_path)))
            elif args.command == "refresh":
                if settings.get("enabled"):
                    outputs, report = render(args, settings)
                    write_outputs(args, settings, outputs, report)
                    print(json_text(report))
            elif args.command == "reset-token":
                if not settings.get("enabled"):
                    raise SubscriptionError("订阅已关闭，请先运行 sb sub setup")
                if settings.get("version", 1) < 2:
                    raise SubscriptionError("请先运行 sb sub setup 将旧域名订阅切换为 IP HTTPS")
                require_caddy_version(args)
                settings["token"] = secrets.token_hex(32)
                try:
                    apply_settings(args, settings)
                except CertificateError as error:
                    raise SubscriptionError("节点证书异常，重置失败，旧链接仍有效。如需立即停用订阅，请运行 sb sub disable。") from error
                print_urls(settings)
            elif args.command == "disable":
                settings["enabled"] = False
                settings["token"] = secrets.token_hex(32)
                apply_settings(args, settings)
                print("订阅已关闭，旧链接已失效。已导入的节点凭据仍然有效。")
        return 0
    except (SubscriptionError, OSError, KeyError, ValueError, TypeError, AttributeError):
        error = sys.exc_info()[1]
        print("订阅操作失败：" + (str(error) if isinstance(error, SubscriptionError) else "配置或文件操作无效，请检查路径和权限"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
