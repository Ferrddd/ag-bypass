from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
try:
    import pwd
except ImportError:
    pwd = None
import random
import socket
import ssl
import struct
import time
import urllib.error
import urllib.parse
import urllib.request


# =====================================================================
# IP Validation & Google IP Filtering
# =====================================================================

# Official Google IPv4 prefixes from https://www.gstatic.com/ipranges/goog.json
GOOGLE_IPV4_CIDRS = (
    "8.8.4.0/24", "8.8.8.0/24", "8.34.208.0/20", "8.35.192.0/20",
    "8.228.0.0/14", "8.232.0.0/14", "8.236.0.0/15", "23.236.48.0/20",
    "23.251.128.0/19", "34.0.0.0/15", "34.2.0.0/16", "34.3.0.0/23",
    "34.3.3.0/24", "34.3.4.0/24", "34.3.8.0/21", "34.3.16.0/20",
    "34.3.32.0/19", "34.3.64.0/18", "34.4.0.0/14", "34.8.0.0/13",
    "34.16.0.0/12", "34.32.0.0/11", "34.64.0.0/10", "34.128.0.0/10",
    "35.184.0.0/13", "35.192.0.0/14", "35.196.0.0/15", "35.198.0.0/16",
    "35.199.0.0/17", "35.199.128.0/18", "35.200.0.0/13", "35.208.0.0/12",
    "35.224.0.0/12", "35.240.0.0/13", "35.252.0.0/14", "64.15.112.0/20",
    "64.233.160.0/19", "66.102.0.0/20", "66.249.64.0/19", "70.32.128.0/19",
    "72.14.192.0/18", "74.114.24.0/21", "74.125.0.0/16", "104.154.0.0/15",
    "104.196.0.0/14", "104.237.160.0/19", "107.167.160.0/19", "107.178.192.0/18",
    "108.59.80.0/20", "108.170.192.0/18", "108.177.0.0/17", "130.211.0.0/16",
    "136.22.2.0/23", "136.22.4.0/23", "136.22.8.0/21", "136.22.16.0/20",
    "136.22.160.0/20", "136.22.176.0/21", "136.22.184.0/23", "136.22.186.0/24",
    "136.23.0.0/17", "136.64.0.0/11", "136.107.0.0/16", "136.108.0.0/14",
    "136.112.0.0/13", "136.120.0.0/22", "136.121.8.0/21", "136.124.0.0/15",
    "142.250.0.0/15", "146.148.0.0/17", "152.238.0.0/16", "152.239.128.0/17",
    "162.120.128.0/17", "162.216.148.0/22", "162.222.176.0/21", "172.102.8.0/21",
    "172.110.32.0/21", "172.217.0.0/16", "172.253.0.0/16", "173.194.0.0/16",
    "173.255.112.0/20", "177.176.0.0/16", "177.178.0.0/15", "177.208.0.0/15",
    "179.67.0.0/17", "179.69.128.0/17", "179.193.128.0/17", "179.199.0.0/17",
    "185.150.148.0/22", "186.242.0.0/17", "186.245.0.0/16", "187.78.0.0/17",
    "187.79.0.0/17", "187.126.128.0/17", "189.24.128.0/17", "189.48.0.0/16",
    "189.49.128.0/17", "189.70.0.0/15", "189.82.0.0/15", "189.105.128.0/17",
    "189.106.0.0/15", "191.0.128.0/17", "191.2.0.0/15", "191.40.128.0/17",
    "191.44.128.0/17", "191.45.128.0/17", "191.46.0.0/15", "191.212.0.0/15",
    "191.216.128.0/17", "191.218.0.0/17", "191.220.0.0/15", "192.104.160.0/23",
    "192.158.28.0/22", "192.178.0.0/15", "193.186.4.0/24", "199.36.154.0/23",
    "199.36.156.0/24", "199.192.112.0/22", "199.223.232.0/21", "200.226.0.0/16",
    "207.175.0.0/16", "207.223.160.0/20", "208.65.152.0/22", "208.68.108.0/22",
    "208.81.188.0/22", "208.117.224.0/19", "209.85.128.0/17", "209.107.176.0/20",
    "216.58.192.0/19", "216.73.80.0/20", "216.239.32.0/19", "216.252.220.0/22",
)

GOOGLE_IPV6_CIDRS = (
    "2001:4860::/32", "2404:6800::/32", "2600:1900::/28",
    "2607:f8b0::/32", "2800:3f0::/32", "2a00:1450::/32", "2c0f:fb50::/32",
)

GOOGLE_IPV4_NETWORKS = tuple(ipaddress.ip_network(c) for c in GOOGLE_IPV4_CIDRS)
GOOGLE_IPV6_NETWORKS = tuple(ipaddress.ip_network(c) for c in GOOGLE_IPV6_CIDRS)

_BLOCK_BODY_MARKERS = (
    "user location is not supported",
    "not available in your country",
    "failed_precondition",
    "region is not supported",
    "access denied",
    "cloudflare",
    "ddos-guard",
)

_GOOGLE_API_SERVERS = ("esf", "gws", "scaffolding", "sffe", "gse")
_NON_GOOGLE_PROXY_SERVERS = (
    "nginx", "apache", "cloudflare", "ddos-guard", "squid", "lighttpd", "caddy", "iis"
)


def is_valid_ip(ip: str | None) -> bool:
    """Проверяет, что строка является валидным IPv4/IPv6 и не bogon-адресом."""
    if not ip:
        return False
    clean = str(ip).strip()
    if not clean or clean in ("0.0.0.0", "255.255.255.255", "::") or clean.startswith("0."):
        return False
    try:
        ipaddress.ip_address(clean)
        return True
    except ValueError:
        return False


def is_google_ip(ip: str | None) -> bool:
    """Возвращает True, если IP принадлежит официальным диапазонам Google."""
    if not ip:
        return False
    clean = str(ip).strip()
    if not clean:
        return False
    try:
        addr = ipaddress.ip_address(clean)
    except ValueError:
        return False
    nets = GOOGLE_IPV4_NETWORKS if addr.version == 4 else GOOGLE_IPV6_NETWORKS
    return any(addr in net for net in nets)


def filter_non_google_ips(ips: list[str]) -> tuple[list[str], list[str]]:
    """Разделяет список IP на (валидные не-Google IP, отброшенные Google IP) без дублей."""
    valid_non_google: list[str] = []
    rejected_google: list[str] = []
    for raw in ips or []:
        ip = str(raw).strip()
        if not is_valid_ip(ip):
            continue
        if is_google_ip(ip):
            if ip not in rejected_google:
                rejected_google.append(ip)
        elif ip not in valid_non_google:
            valid_non_google.append(ip)
    return valid_non_google, rejected_google


# =====================================================================
# SNI IP Cache (sni_cache.json)
# =====================================================================

def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_sni_cache(cache_path: Path | str | None) -> dict:
    """Загружает кэш SNI-адресов, автоматически отбрасывая невалидные и Google IP."""
    empty = {"version": 1, "entries": {}}
    if not cache_path:
        return empty
    p = Path(cache_path)
    if not p.is_file():
        return empty
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return empty
        entries = raw.get("entries")
        if not isinstance(entries, dict):
            return empty
        cleaned: dict[str, dict] = {}
        for ip, meta in entries.items():
            clean_ip = str(ip).strip()
            if not is_valid_ip(clean_ip) or is_google_ip(clean_ip) or not isinstance(meta, dict):
                continue
            cleaned[clean_ip] = meta
        return {"version": 1, "entries": cleaned}
    except Exception:
        return empty


def save_sni_cache(cache_path: Path | str | None, data: dict) -> bool:
    """Атомарно сохраняет кэш SNI-адресов, исключая невалидные и Google IP."""
    if not cache_path:
        return False
    p = Path(cache_path)
    raw_entries = data.get("entries") if isinstance(data, dict) else {}
    cleaned_entries: dict[str, dict] = {}
    if isinstance(raw_entries, dict):
        for ip, meta in raw_entries.items():
            clean_ip = str(ip).strip()
            if not is_valid_ip(clean_ip) or is_google_ip(clean_ip) or not isinstance(meta, dict):
                continue
            cleaned_entries[clean_ip] = meta
    payload = {"version": 1, "entries": cleaned_entries}
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o644)
        except Exception:
            pass
        os.replace(tmp, p)
        if (sudo_user := os.environ.get("SUDO_USER")) and pwd and hasattr(os, "chown"):
            try:
                pw = pwd.getpwnam(sudo_user)
                os.chown(p, pw.pw_uid, pw.pw_gid)
            except Exception:
                pass
        return True
    except OSError:
        if tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass
        return False


def record_sni_cache(
    cache_path: Path | str | None,
    ip_sources: dict[str, list[str]],
    domain: str | None = None,
    mark_ok: bool = False,
) -> list[str]:
    """Сохраняет/обновляет не-Google SNI IP в кэше. Возвращает список записанных IP."""
    if not cache_path or not ip_sources:
        return []
    cache = load_sni_cache(cache_path)
    entries = cache["entries"]
    now = _utc_now_iso()
    clean_dom = (domain or "").strip()
    recorded: list[str] = []
    for raw_ip, sources in ip_sources.items():
        ip = str(raw_ip).strip()
        if not is_valid_ip(ip) or is_google_ip(ip):
            continue
        meta = entries.get(ip)
        if not isinstance(meta, dict):
            meta = {
                "first_seen": now,
                "last_seen": now,
                "last_ok": None,
                "sources": [],
                "domains": [],
            }
        else:
            meta = dict(meta)
            meta.setdefault("first_seen", now)
            meta["last_seen"] = now
            meta.setdefault("last_ok", None)
        if mark_ok:
            meta["last_ok"] = now
        existing_sources = list(meta.get("sources") or [])
        for s in sources or []:
            cs = str(s).strip()
            if cs and cs not in existing_sources:
                existing_sources.append(cs)
        meta["sources"] = existing_sources
        existing_domains = list(meta.get("domains") or [])
        if clean_dom and clean_dom not in existing_domains:
            existing_domains.append(clean_dom)
        meta["domains"] = existing_domains
        entries[ip] = meta
        if ip not in recorded:
            recorded.append(ip)
    if recorded:
        save_sni_cache(cache_path, cache)
    return recorded


def get_cached_sni_ips(cache_path: Path | str | None) -> list[str]:
    """Возвращает не-Google IP из кэша: сначала с last_ok (новейшие), затем по last_seen."""
    cache = load_sni_cache(cache_path)
    entries = cache.get("entries") or {}
    with_ok = [
        (ip, str(meta.get("last_ok") or ""))
        for ip, meta in entries.items()
        if meta.get("last_ok")
    ]
    without_ok = [
        (ip, str(meta.get("last_seen") or ""))
        for ip, meta in entries.items()
        if not meta.get("last_ok")
    ]
    with_ok.sort(key=lambda item: item[1], reverse=True)
    without_ok.sort(key=lambda item: item[1], reverse=True)
    return [ip for ip, _ in with_ok] + [ip for ip, _ in without_ok]


# =====================================================================
# DNS Resolution & Queries
# =====================================================================

def _is_invalid_ip(ip: str) -> bool:
    return not ip or ip in ("0.0.0.0", "255.255.255.255", "::") or ip.startswith("0.")


def resolve_target(target: str | None) -> str | None:
    """Разрешает имя хоста в IPv4 или возвращает IP, если уже передан IP."""
    if _is_invalid_ip(t := (target or "").strip()):
        return None
    try:
        socket.inet_aton(t)
        return t
    except OSError:
        pass
    try:
        ip = socket.getaddrinfo(t, 53, socket.AF_INET, socket.SOCK_DGRAM)[0][4][0]
        return None if _is_invalid_ip(ip) else ip
    except Exception:
        return None


def _skip_dns_name(data: bytes, off: int, max_steps: int = 128) -> int:
    steps = 0
    while off < len(data) and steps < max_steps:
        steps += 1
        b = data[off]
        if b == 0:
            return off + 1
        if b & 0xC0 == 0xC0:
            return off + 2
        if (b & 0xC0) != 0:
            return len(data)
        off += 1 + b
    return len(data)


def _parse_dns_response(data: bytes, qid: int) -> list[str]:
    if len(data) < 12:
        return []
    try:
        rid, fl, qdc, anc = struct.unpack("!HHHH", data[:8])
        if rid != qid or not (fl & 0x8000) or (fl & 0x000F) != 0 or anc == 0:
            return []
        off = 12
        for _ in range(qdc):
            if off >= len(data):
                break
            off = _skip_dns_name(data, off) + 4
        ips = []
        for _ in range(anc):
            if off >= len(data):
                break
            off = _skip_dns_name(data, off)
            if off + 10 > len(data):
                break
            rtype, _, _, rdlen = struct.unpack("!HHIH", data[off : off + 10])
            off += 10
            if rtype == 1 and rdlen == 4 and off + 4 <= len(data):
                ip = socket.inet_ntoa(data[off : off + 4])
                if ip not in ips and not _is_invalid_ip(ip):
                    ips.append(ip)
            off += rdlen
        return ips
    except Exception:
        return []


def _build_dns_query(domain: str, qid: int | None = None) -> tuple[bytes, int] | None:
    clean = (domain or "").strip().strip(".")
    if not clean:
        return None
    try:
        idna_dom = clean.encode("idna").decode("ascii")
        parts = idna_dom.split(".")
        if any(len(p) == 0 or len(p) > 63 for p in parts):
            return None
        qname = b"".join(bytes([len(p)]) + p.encode("ascii") for p in parts) + b"\x00"
        if len(qname) > 255:
            return None
    except Exception:
        return None
    q_id = random.randint(1, 65535) if qid is None else int(qid)
    pkt = struct.pack("!HHHHHH", q_id, 0x0100, 1, 0, 0, 0) + qname + struct.pack("!HH", 1, 1)
    return pkt, q_id


def _recv_exact(sock, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def query_a_records(dns_ip: str | None, domain: str, port: int = 53, timeout: float = 3.0, retries: int = 2) -> list[str]:
    if not dns_ip or not _build_dns_query(domain, qid=0):
        return []
    try:
        p = int(port)
        if not (1 <= p <= 65535):
            return []
    except (ValueError, TypeError):
        return []

    for _ in range(max(1, retries)):
        built = _build_dns_query(domain)
        if not built:
            return []
        pkt, qid = built
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(timeout)
                s.sendto(pkt, (dns_ip, p))
                data, _ = s.recvfrom(2048)
                if ips := _parse_dns_response(data, qid):
                    return ips
        except Exception:
            pass
    return []


def query_dns_server(server: str, domain: str, port: int = 53, timeout: float = 3.0, retries: int = 2) -> dict:
    try:
        dns_ip = resolve_target(server)
        if not dns_ip:
            return {"server": server, "dns_ip": None, "ips": [], "error": f"Не удалось разрешить '{server}'"}
        ips = query_a_records(dns_ip, domain, port=port, timeout=timeout, retries=retries)
        err = None if ips else f"DNS {dns_ip} не вернул A-записей ({timeout}с)"
        return {"server": server, "dns_ip": dns_ip, "ips": ips, "error": err}
    except Exception as e:
        return {"server": server, "dns_ip": None, "ips": [], "error": str(e)}


def query_all_dns_servers(servers: list[str], domain: str, port: int = 53, timeout: float = 3.0, retries: int = 2) -> list[dict]:
    cleaned = list(dict.fromkeys(s.strip() for s in (servers or []) if s and s.strip()))
    if not cleaned:
        return []
    with ThreadPoolExecutor(max_workers=min(len(cleaned), 8)) as ex:
        return list(ex.map(lambda s: query_dns_server(s, domain, port, timeout, retries), cleaned))


DEFAULT_DOH_SERVERS = [
    "https://1.1.1.1/dns-query",
    "https://dns.google/resolve",
]

DEFAULT_DOT_SERVERS = [
    "tls://1.1.1.1",
    "tls://dns.google",
]


def _extract_valid_ipv4s(candidates: list[str]) -> list[str]:
    ips = []
    for raw in candidates:
        ip = str(raw or "").strip()
        if not _is_invalid_ip(ip) and ip not in ips:
            try:
                socket.inet_aton(ip)
                ips.append(ip)
            except OSError:
                pass
    return ips


def _is_dot_server(server: str) -> bool:
    s = (server or "").strip().lower()
    if s.startswith("tls://"):
        return True
    return not s.startswith(("http://", "https://")) and s.endswith(":853")


def _extract_plain_domain(server: str) -> str | None:
    """Return server hostname if it is a bare domain (not an IP, URL, or host:port)."""
    s = (server or "").strip().rstrip(".")
    if not s or "://" in s or "/" in s or ":" in s or "." not in s or any(c.isspace() for c in s):
        return None
    try:
        socket.inet_aton(s)
        return None
    except OSError:
        return s


def _url_hostname(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url).hostname or "").strip().lower()
    except Exception:
        return ""


def _parse_dot_target(target: str, default_port: int = 853) -> tuple[str, int, str] | None:
    raw = (target or "").strip()
    if not raw or raw.lower().startswith(("http://", "https://")):
        return None
    normalized = raw if "://" in raw else f"tls://{raw}"
    try:
        parsed = urllib.parse.urlsplit(normalized)
    except Exception:
        return None
    if parsed.scheme.lower() != "tls" or not parsed.hostname:
        return None
    try:
        p = parsed.port if parsed.port is not None else int(default_port)
    except (ValueError, TypeError):
        return None
    if not (1 <= p <= 65535):
        return None
    sni = parsed.fragment.strip() if parsed.fragment else parsed.hostname
    return parsed.hostname, p, sni


def query_dot_server(target: str, domain: str, port: int = 853, timeout: float = 3.0) -> list[str]:
    """Резолвит A-записи через DNS over TLS (DoT, RFC 7858)."""
    parsed = _parse_dot_target(target, default_port=port)
    if not parsed:
        return []
    host, p, sni = parsed
    dns_ip = resolve_target(host)
    built = _build_dns_query(domain)
    if not dns_ip or not built:
        return []
    pkt, qid = built
    framed = struct.pack("!H", len(pkt)) + pkt
    try:
        ctx = ssl.create_default_context()
        try:
            ctx.set_alpn_protocols(["dot"])
        except Exception:
            pass
        with socket.create_connection((dns_ip, p), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=sni) as tls_sock:
                tls_sock.settimeout(timeout)
                tls_sock.sendall(framed)
                hdr = _recv_exact(tls_sock, 2)
                if len(hdr) < 2:
                    return []
                msg_len = struct.unpack("!H", hdr)[0]
                if msg_len < 12 or msg_len > 65535:
                    return []
                resp = _recv_exact(tls_sock, msg_len)
                return _parse_dns_response(resp, qid)
    except Exception:
        return []


def query_all_dot_servers(servers: list[str], domain: str, port: int = 853, timeout: float = 3.0) -> list[dict]:
    cleaned = list(dict.fromkeys(s.strip() for s in (servers or []) if s and s.strip()))
    if not cleaned:
        return []

    def _run_dot(s: str) -> dict:
        try:
            parsed = _parse_dot_target(s, default_port=port)
            dns_ip = resolve_target(parsed[0]) if parsed else None
            ips = query_dot_server(s, domain, port=port, timeout=timeout)
            err = None if ips else f"DoT {s} не вернул A-записей ({timeout}с)"
            return {"server": s, "dns_ip": dns_ip or s, "ips": ips, "error": err, "dot": True}
        except Exception as e:
            return {"server": s, "dns_ip": s, "ips": [], "error": str(e), "dot": True}

    with ThreadPoolExecutor(max_workers=min(len(cleaned), 8)) as ex:
        return list(ex.map(_run_dot, cleaned))


def query_doh_server(url: str, domain: str, timeout: float = 3.0) -> list[str]:
    """Резолвит A-записи через DNS over HTTPS (DoH: JSON API и RFC 8484 wire-format)."""
    clean_url = (url or "").strip()
    clean_dom = (domain or "").strip().strip(".")
    if not clean_url or not clean_dom or not clean_url.lower().startswith(("http://", "https://")):
        return []

    sep = "&" if "?" in clean_url else "?"
    encoded_dom = urllib.parse.quote(clean_dom, safe="")
    full_url = f"{clean_url}{sep}name={encoded_dom}&type=A"
    json_req = urllib.request.Request(
        full_url,
        headers={"Accept": "application/dns-json, application/json", "User-Agent": "ag-bypass/1.0"},
    )
    try_wire = False
    try:
        with urllib.request.urlopen(json_req, timeout=timeout) as resp:
            raw_body = resp.read()
        try:
            data = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            # Server may have returned binary DNS message directly
            if ips := _parse_dns_response(raw_body, 0):
                return ips
            try_wire = True
        else:
            if isinstance(data, dict) and ("Answer" in data or "Status" in data):
                return _extract_valid_ipv4s(
                    [ans.get("data", "") for ans in data.get("Answer", []) if isinstance(ans, dict) and ans.get("type") == 1]
                )
            try_wire = True
    except urllib.error.HTTPError:
        try_wire = True
    except Exception:
        return []

    if not try_wire:
        return []

    built = _build_dns_query(clean_dom, qid=0)
    if not built:
        return []
    pkt, qid = built
    wire_req = urllib.request.Request(
        clean_url,
        data=pkt,
        method="POST",
        headers={
            "Content-Type": "application/dns-message",
            "Accept": "application/dns-message",
            "User-Agent": "ag-bypass/1.0",
        },
    )
    try:
        with urllib.request.urlopen(wire_req, timeout=timeout) as resp:
            return _parse_dns_response(resp.read(), qid)
    except Exception:
        return []


def query_all_doh_servers(servers: list[str], domain: str, timeout: float = 3.0) -> list[dict]:
    cleaned = list(dict.fromkeys(s.strip() for s in (servers or []) if s and s.strip()))
    if not cleaned:
        return []

    def _run_doh(s: str) -> dict:
        try:
            ips = query_doh_server(s, domain, timeout)
            err = None if ips else f"DoH {s} не вернул A-записей ({timeout}с)"
            return {"server": s, "dns_ip": s, "ips": ips, "error": err, "doh": True}
        except Exception as e:
            return {"server": s, "dns_ip": s, "ips": [], "error": str(e), "doh": True}

    with ThreadPoolExecutor(max_workers=min(len(cleaned), 8)) as ex:
        return list(ex.map(_run_doh, cleaned))


class ResolutionResult:
    def __init__(
        self,
        summary: str,
        dns_results: list[dict],
        candidate_ips: list[str],
        config_nodes: list[str],
        cached_ips: list[str] | None = None,
        filtered_google_ips: list[str] | None = None,
    ):
        self.summary, self.dns_results = summary, dns_results
        self.candidate_ips, self.config_nodes = candidate_ips, config_nodes
        self.cached_ips = list(cached_ips or [])
        self.filtered_google_ips = list(filtered_google_ips or [])

    def __str__(self) -> str:
        return self.summary


def _filter_dns_results(results: list[dict]) -> list[dict]:
    for r in results:
        valid_ips, google_ips = filter_non_google_ips(r.get("ips", []))
        r["ips"] = valid_ips
        r["filtered_google_ips"] = google_ips
        if not valid_ips and google_ips and not r.get("error"):
            r["error"] = f"Вернул только IP Google ({', '.join(google_ips)}) — отброшено"
    return results


def get_candidate_ips(config, domain: str) -> tuple[list[str], ResolutionResult]:
    all_servers = getattr(config, "smart_dns_servers", []) or []
    cfg_doh = [s for s in (getattr(config, "doh_servers", None) or []) if s and str(s).strip()]
    cfg_dot = [s for s in (getattr(config, "dot_servers", None) or []) if s and str(s).strip()]
    timeout = getattr(config, "smart_dns_timeout", 3.0)
    udp_port = getattr(config, "smart_dns_port", 53)
    dot_port = getattr(config, "smart_dns_dot_port", 853)
    cache_path = getattr(config, "sni_cache_path", None)

    explicit_doh = [s for s in all_servers if s.lower().startswith(("http://", "https://"))]
    explicit_dot_from_smart = [s for s in all_servers if _is_dot_server(s)]
    udp_servers = [s for s in all_servers if s not in explicit_doh and s not in explicit_dot_from_smart]
    if not all_servers and cfg_doh:
        explicit_doh = list(cfg_doh)
    explicit_dot = list(dict.fromkeys(explicit_dot_from_smart + cfg_dot))

    # Automatically derive DoT (tls://host) and DoH (https://host/dns-query) for bare domain entries
    plain_domains = [d for s in udp_servers if (d := _extract_plain_domain(s))]
    explicit_dot_hosts = {
        parsed[0].lower()
        for s in explicit_dot
        if (parsed := _parse_dot_target(s, default_port=dot_port))
    }
    explicit_doh_hosts = {h for s in explicit_doh if (h := _url_hostname(s))}

    auto_dot = [f"tls://{d}" for d in plain_domains if d.lower() not in explicit_dot_hosts]
    auto_doh = [f"https://{d}/dns-query" for d in plain_domains if d.lower() not in explicit_doh_hosts]

    dot_servers = list(dict.fromkeys(explicit_dot + auto_dot))
    doh_servers = list(dict.fromkeys(explicit_doh + auto_doh))

    udp_results: list[dict] = []
    dot_results: list[dict] = []
    doh_results: list[dict] = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        fut_udp = ex.submit(query_all_dns_servers, udp_servers, domain, udp_port, timeout) if udp_servers else None
        fut_dot = ex.submit(query_all_dot_servers, dot_servers, domain, dot_port, timeout) if dot_servers else None
        fut_doh = ex.submit(query_all_doh_servers, doh_servers, domain, timeout) if doh_servers else None
        if fut_udp:
            udp_results = list(fut_udp.result())
        if fut_dot:
            dot_results = list(fut_dot.result())
        if fut_doh:
            doh_results = list(fut_doh.result())

    dns_results = udp_results + dot_results + doh_results
    _filter_dns_results(dns_results)
    dns_ips = list(dict.fromkeys(ip for r in dns_results for ip in r["ips"]))

    # Explicit fallbacks only (never auto-query public 1.1.1.1 / dns.google)
    doh_fallback_used = False
    dot_fallback_used = False
    extra_doh = [s for s in cfg_doh if s not in doh_servers]
    if not dns_ips and not explicit_doh and extra_doh:
        fallback_doh = query_all_doh_servers(extra_doh, domain, timeout=timeout)
        _filter_dns_results(fallback_doh)
        dns_results.extend(fallback_doh)
        if any(r["ips"] for r in fallback_doh):
            dns_ips = list(dict.fromkeys(ip for r in dns_results for ip in r["ips"]))
            doh_fallback_used = True

    extra_dot = [s for s in cfg_dot if s not in dot_servers]
    if not dns_ips and extra_dot:
        fallback_dot = query_all_dot_servers(extra_dot, domain, port=dot_port, timeout=timeout)
        _filter_dns_results(fallback_dot)
        dns_results.extend(fallback_dot)
        if any(r["ips"] for r in fallback_dot):
            dns_ips = list(dict.fromkeys(ip for r in dns_results for ip in r["ips"]))
            dot_fallback_used = True

    working = [r for r in dns_results if r["ips"]]

    # Cache ALL non-Google IPs returned by SmartDNS / DoT / DoH (even if currently offline)
    ip_sources: dict[str, list[str]] = {}
    for r in dns_results:
        srv = str(r.get("server") or "").strip()
        for ip in r.get("ips", []):
            src_list = ip_sources.setdefault(ip, [])
            if srv and srv not in src_list:
                src_list.append(srv)
    if ip_sources and cache_path:
        record_sni_cache(cache_path, ip_sources, domain=domain, mark_ok=False)

    cached_ips = get_cached_sni_ips(cache_path) if cache_path else []
    valid_nodes, google_nodes = filter_non_google_ips(list(getattr(config, "nodes", [])))
    all_filtered_google = list(
        dict.fromkeys(
            [ip for r in dns_results for ip in r.get("filtered_google_ips", [])] + google_nodes
        )
    )

    combined = list(dict.fromkeys(dns_ips + valid_nodes + cached_ips))

    parts: list[str] = []
    if working:
        if doh_fallback_used:
            prefix = "SmartDNS (DoH)"
        elif dot_fallback_used:
            prefix = "SmartDNS (DoT)"
        else:
            prefix = "SmartDNS"
        parts.append(f"{prefix} ({len(working)}/{len(dns_results)} ответили, найдено {len(dns_ips)} IP)")
    if valid_nodes:
        parts.append(f"узлы ({len(valid_nodes)})")
    if cached_ips:
        parts.append(f"кэш SNI ({len(cached_ips)})")

    if parts:
        summary = " + ".join(parts)
        if not working and dns_results:
            summary += " (все DNS/DoT/DoH не вернули SNI)"
    elif dns_results:
        if all_filtered_google:
            summary = f"Все настроенные DNS/DoT/DoH-серверы ({len(dns_results)}) вернули только IP Google ({len(all_filtered_google)} отброшено)"
        else:
            summary = f"Все настроенные DNS/DoT/DoH-серверы ({len(dns_results)}) не вернули записей"
    else:
        summary = "DNS-серверы не настроены и список nodes пуст"

    return combined, ResolutionResult(
        summary,
        dns_results,
        combined,
        valid_nodes,
        cached_ips=cached_ips,
        filtered_google_ips=all_filtered_google,
    )


# =====================================================================
# TLS SNI Handshake & Strict API Healthcheck
# =====================================================================

def _is_cloudcode_domain(domain: str) -> bool:
    d = (domain or "").strip().lower().rstrip(".")
    return "cloudcode" in d and d.endswith(".googleapis.com")


def _is_google_domain(domain: str) -> bool:
    d = (domain or "").strip().lower().rstrip(".")
    return d.endswith(".googleapis.com") or d.endswith(".google.com") or d in ("googleapis.com", "google.com")


def _read_http_response(sock, max_bytes: int = 4096) -> bytes:
    """Читает HTTP-ответ с учётом многопакетной передачи без риска зависания на моках."""
    buf = sock.recv(max_bytes)
    if not buf:
        return b""
    reads = 0
    while reads < 3 and len(buf) < max_bytes:
        has_headers = b"\r\n\r\n" in buf or b"\n\n" in buf
        if has_headers:
            sep = b"\r\n\r\n" if b"\r\n\r\n" in buf else b"\n\n"
            hdr_bytes, body_bytes = buf.split(sep, 1)
            if body_bytes or b"content-length: 0" in hdr_bytes.lower():
                break
        reads += 1
        try:
            chunk = sock.recv(max_bytes - len(buf))
        except socket.timeout:
            break
        if not chunk:
            break
        buf += chunk
    return buf


def _parse_http_response(raw: bytes) -> tuple[str, int | None, dict[str, str], str]:
    sep = b"\r\n\r\n" if b"\r\n\r\n" in raw else (b"\n\n" if b"\n\n" in raw else None)
    if sep is not None:
        hdr_part, body_part = raw.split(sep, 1)
    else:
        hdr_part, body_part = raw, b""
    hdr_text = hdr_part.decode("latin1", errors="ignore")
    lines = hdr_text.splitlines()
    raw_status = lines[0].strip() if lines else ""
    status_line = "".join(c if (c.isprintable() or c == " ") else " " for c in raw_status).strip()
    code = None
    if raw_status.startswith("HTTP/"):
        parts = raw_status.split()
        if len(parts) >= 2 and parts[1].isdigit():
            code = int(parts[1])
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    body = body_part.decode("utf-8", errors="replace")
    return status_line, code, headers, body


def test_ip(ip: str, domain: str, port: int = 443, timeout: float = 2.5) -> tuple[bool, float, str]:
    """Выполняет строгий TLS SNI-хэндшейк и реальный API/HTTP-запрос к узлу."""
    if not ip or not is_valid_ip(ip):
        return False, 0.0, "Некорректный IP"
    clean_ip = str(ip).strip()
    if is_google_ip(clean_ip):
        return False, 0.0, "Прямой IP Google (не SNI-прокси)"
    if not domain or not (clean_dom := str(domain).strip()) or any(c in clean_dom for c in ("\r", "\n", " ", "\t")):
        return False, 0.0, "Некорректный домен"
    try:
        p = int(port)
        if not (1 <= p <= 65535):
            return False, 0.0, "Некорректный порт"
    except (ValueError, TypeError):
        return False, 0.0, "Некорректный порт"

    is_cc = _is_cloudcode_domain(clean_dom)
    is_goog = _is_google_domain(clean_dom)
    t0 = time.monotonic()
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        try:
            ctx.set_alpn_protocols(["http/1.1"])
        except Exception:
            pass
        with socket.create_connection((clean_ip, p), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=clean_dom) as s:
                s.settimeout(timeout)
                if is_cc:
                    req = (
                        f"POST /v1internal:loadCodeAssist HTTP/1.1\r\n"
                        f"Host: {clean_dom}\r\n"
                        f"User-Agent: ag-bypass/2.0\r\n"
                        f"Content-Type: application/json\r\n"
                        f"Accept: application/json\r\n"
                        f"Content-Length: 2\r\n"
                        f"Connection: close\r\n\r\n{{}}"
                    )
                else:
                    req = (
                        f"GET / HTTP/1.1\r\n"
                        f"Host: {clean_dom}\r\n"
                        f"User-Agent: ag-bypass/2.0\r\n"
                        f"Connection: close\r\n\r\n"
                    )
                s.sendall(req.encode("ascii"))
                resp = _read_http_response(s)
                lat = (time.monotonic() - t0) * 1000.0
                if not resp:
                    return False, 0.0, "Пустой ответ от сервера"

                status_line, code, headers, body = _parse_http_response(resp)
                if code is None:
                    return False, 0.0, f"Некорректный HTTP-ответ: {status_line or 'пустая строка'}"
                if 300 <= code < 400:
                    return False, 0.0, f"Редирект (возможна блокировка/заглушка): {status_line}"
                if code in (403, 407, 429, 451) or code >= 500:
                    return False, 0.0, f"Ошибка прокси/блокировки: {status_line}"

                body_lower = body.lower()
                if any(marker in body_lower for marker in _BLOCK_BODY_MARKERS):
                    return False, 0.0, f"Геоблок или страница блокировки: {status_line}"

                if is_cc:
                    if code not in (200, 400, 401):
                        return False, 0.0, f"Неожиданный статус API: {status_line}"
                    ctype = headers.get("content-type", "").lower()
                    body_stripped = body_lower.lstrip()
                    if "text/html" in ctype or body_stripped.startswith(("<!doctype html", "<html")):
                        return False, 0.0, f"HTML вместо ответа API: {status_line}"
                    server_hdr = headers.get("server", "").lower()
                    www_auth = headers.get("www-authenticate", "").lower()
                    srv_timing = headers.get("server-timing", "").lower()
                    has_google_marker = (
                        any(tok in server_hdr for tok in _GOOGLE_API_SERVERS)
                        or "accounts.google.com" in www_auth
                        or "gfet4t7" in srv_timing
                        or "unauthenticated" in body_lower
                        or "authentication credential" in body_lower
                        or '"code": 401' in body_lower
                    )
                    if not has_google_marker:
                        return False, 0.0, f"Ответ не от Google Cloud Code API: {status_line}"
                    return True, lat, f"API OK ({status_line})"

                if is_goog:
                    if code not in (200, 204, 400, 401, 404):
                        return False, 0.0, f"Неожиданный статус Google: {status_line}"
                    server_hdr = headers.get("server", "").lower()
                    if server_hdr and any(tok in server_hdr for tok in _NON_GOOGLE_PROXY_SERVERS):
                        return False, 0.0, f"Ответ от стороннего прокси ({headers['server']}): {status_line}"
                    return True, lat, status_line

                if code not in (200, 204, 400, 401, 404, 405):
                    return False, 0.0, f"Неожиданный статус: {status_line}"
                return True, lat, status_line
    except ssl.SSLError as e:
        return False, 0.0, f"Ошибка TLS-сертификата: {e}"
    except Exception as e:
        return False, 0.0, str(e)


def _normalize_domains(domains: str | list[str]) -> list[str]:
    if isinstance(domains, str):
        d = domains.strip()
        return [d] if d else []
    result: list[str] = []
    for raw in domains or []:
        d = str(raw).strip()
        if d and d not in result:
            result.append(d)
    return result


def test_ip_domains(ip: str, domains: str | list[str], port: int = 443, timeout: float = 2.5) -> tuple[bool, float, str]:
    """Проверяет узел сразу по всем указанным доменам (все должны пройти проверку)."""
    if not ip or not is_valid_ip(ip):
        return False, 0.0, "Некорректный IP"
    if is_google_ip(ip):
        return False, 0.0, "Прямой IP Google (не SNI-прокси)"
    dom_list = _normalize_domains(domains)
    if not dom_list:
        return False, 0.0, "Некорректный домен"
    lats: list[float] = []
    last_detail = ""
    for dom in dom_list:
        ok, lat, detail = test_ip(ip, dom, port=port, timeout=timeout)
        if not ok:
            return False, 0.0, f"{dom}: {detail}" if len(dom_list) > 1 else detail
        lats.append(lat)
        last_detail = detail
    avg_lat = sum(lats) / len(lats)
    if len(dom_list) == 1:
        return True, avg_lat, last_detail
    return True, avg_lat, f"OK ({len(dom_list)}/{len(dom_list)} доменов, {last_detail})"


def test_ip_with_retries(
    ip: str, domain: str | list[str], port: int = 443, timeout: float = 2.5, retries: int = 3, delay: float = 1.0
) -> tuple[bool, float, str]:
    if is_google_ip(ip):
        return False, 0.0, "Прямой IP Google (не SNI-прокси)"
    err = ""
    attempts = max(1, retries)
    for attempt in range(attempts):
        ok, lat, detail = test_ip_domains(ip, domain, port, timeout)
        if ok:
            return True, lat, detail
        err = detail
        if attempt < attempts - 1:
            time.sleep(max(0.0, delay))
    return False, 0.0, f"Не ответил после {attempts} попыток ({err})"


def check_all_ips(ips: list[str], domain: str | list[str], port: int = 443, timeout: float = 2.5) -> list[dict]:
    if not ips:
        return []
    unique_ips = list(dict.fromkeys(ips))
    with ThreadPoolExecutor(max_workers=min(len(unique_ips), 20)) as ex:
        futs = {ex.submit(test_ip_domains, ip, domain, port, timeout): ip for ip in unique_ips}
        results = []
        for f in as_completed(futs):
            ip = futs[f]
            try:
                ok, lat, detail = f.result()
            except Exception as e:
                ok, lat, detail = False, 0.0, str(e)
            results.append({"ip": ip, "ok": ok, "latency_ms": lat if ok else 0.0, "detail": detail})
    order = {ip: i for i, ip in enumerate(unique_ips)}
    return sorted(results, key=lambda x: (not x["ok"], x["latency_ms"], order.get(x["ip"], 0)))


def rank_ips(ips: list[str], domain: str | list[str], port: int = 443, timeout: float = 2.5) -> list[tuple[str, float]]:
    return [(r["ip"], r["latency_ms"]) for r in check_all_ips(ips, domain, port, timeout) if r["ok"]]


# =====================================================================
# Failover & Self-heal
# =====================================================================

def check_and_heal(config, quiet: bool = False) -> tuple[str, str]:
    """Проверяет ВСЕ активные узлы по ВСЕМ доменам и при сбое переключает на рабочие SNI."""
    from core import system

    entries = system.get_active_entries()
    if not entries:
        return "DISABLED", "Обход не включен в hosts"

    cfg_domains = _normalize_domains(getattr(config, "domains", None) or [])
    entry_domains = list(dict.fromkeys(d for _, d in entries))
    target_domains = cfg_domains if cfg_domains else (entry_domains or ["daily-cloudcode-pa.googleapis.com"])
    cur_ips = list(dict.fromkeys(ip for ip, _ in entries))
    primary_ip = cur_ips[0] if cur_ips else entries[0][0]
    cache_path = getattr(config, "sni_cache_path", None)

    mapped_pairs = {(ip, d) for ip, d in entries}
    missing_domains = any((ip, d) not in mapped_pairs for ip in cur_ips for d in target_domains)

    healthy_ips: list[str] = []
    healthy_info: list[tuple[str, float]] = []
    failed_ips: list[tuple[str, str]] = []

    for ip in cur_ips:
        alive, lat, detail = test_ip_with_retries(
            ip,
            target_domains,
            port=config.check_port,
            timeout=config.check_timeout,
            retries=config.check_retries,
            delay=config.check_retry_delay,
        )
        if alive:
            healthy_ips.append(ip)
            healthy_info.append((ip, lat))
        else:
            failed_ips.append((ip, detail))

    if not failed_ips and not missing_domains:
        if cache_path and healthy_ips:
            record_sni_cache(
                cache_path,
                {ip: ["hosts"] for ip in healthy_ips},
                domain=target_domains[0],
                mark_ok=True,
            )
        if len(healthy_info) == 1:
            ip, lat = healthy_info[0]
            return "HEALTHY", f"Текущий узел {ip} доступен (задержка {lat:.1f} мс)"
        desc = ", ".join(f"{ip} ({lat:.1f} мс)" for ip, lat in healthy_info)
        return "HEALTHY", f"Все активные узлы доступны: {desc}"

    if not quiet:
        if failed_ips:
            reasons = "; ".join(f"{ip}: {det}" for ip, det in failed_ips)
            print(f"[!] Проверка узлов не пройдена ({reasons}). Опрос DNS и поиск нового SNI...")
        elif missing_domains:
            print("[!] В hosts отсутствуют записи для части доменов. Обновление маршрутов...")

    candidates, res_info = get_candidate_ips(config, target_domains[0])
    combined_cands = list(dict.fromkeys(candidates + [ip for ip in healthy_ips if not is_google_ip(ip)]))
    if not combined_cands:
        return "FAILED", f"Не удалось получить узлы для замены: {res_info.summary}"

    ranked = rank_ips(combined_cands, target_domains, port=config.check_port, timeout=config.check_timeout)
    if not ranked:
        return "FAILED", f"Ни один из найденных узлов ({', '.join(combined_cands)}) не прошёл строгую проверку SNI/API"

    if cache_path:
        record_sni_cache(
            cache_path,
            {ip: ["verified"] for ip, _ in ranked},
            domain=target_domains[0],
            mark_ok=True,
        )

    max_nodes = getattr(config, "max_hosts_ips", 2)
    new_ips = [r[0] for r in ranked[:max_nodes]]
    if new_ips == cur_ips and not missing_domains:
        return "HEALTHY", f"Узел {primary_ip} снова отвечает (задержка {ranked[0][1]:.1f} мс)"

    route_entries = [(ip, d) for ip in new_ips for d in target_domains]
    ok, msg = system.set_entries(route_entries)
    if ok:
        switched_to = ", ".join(new_ips)
        return "HEALED", f"Переключено с {primary_ip} на {switched_to} ({ranked[0][1]:.1f} мс)"
    return "ERROR", f"Ошибка записи в hosts: {msg}"
