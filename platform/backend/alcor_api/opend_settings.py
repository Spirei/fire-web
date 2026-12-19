"""Explicit administrator OpenD save, bound to one literal device and owner."""

from dataclasses import asdict
from hashlib import sha256
from ipaddress import ip_address

from fastapi import HTTPException

from .dividend_sources import Target
from .market_authority import Policy

FUTU_MARKETS = ("US", "HK", "CN")
FUTU_BASE_PURPOSES = ("latest", "futu.test", "futu.quota")


def normalize_futu_markets(raw):
    if raw is None:
        return FUTU_MARKETS
    if not isinstance(raw, (list, tuple)) or not raw or len(raw) > len(FUTU_MARKETS):
        raise HTTPException(422, "请至少勾选一个富途 OpenD 支持的市场（美股、港股、A股）")
    if any(not isinstance(item, str) or item not in FUTU_MARKETS for item in raw):
        raise HTTPException(422, "富途 OpenD 市场选项仅支持美股（US）、港股（HK）、A股（CN）")
    selected = tuple(market for market in FUTU_MARKETS if market in raw)
    if len(selected) != len(raw):
        raise HTTPException(422, "富途 OpenD 市场选项不能重复")
    return selected


def configured_opend(who, host, port, markets=None, *, purposes=None):
    try:
        address = ip_address(str(host).strip())
        if address.is_unspecified or address.is_multicast or address.is_link_local:
            raise ValueError()
        if isinstance(port, bool) or not str(port).isdigit() or not 1 <= int(port) <= 65535:
            raise ValueError()
    except ValueError:
        raise HTTPException(422, "请填写 OpenD 设备的 IP 地址和有效端口") from None
    selected_markets = normalize_futu_markets(markets)
    selected_purposes = tuple(
        dict.fromkeys([*FUTU_BASE_PURPOSES, *(p for p in (purposes or ()) if isinstance(p, str) and p)])
    )
    identifier = "opend-" + sha256(who.id.encode()).hexdigest()[:24]
    target = Target(identifier, "futu", str(address), int(port), (str(address),), approved_access=True, scheme="http", allow_plaintext=True)
    policy = Policy(identifier, "futu", "futu-sdk-records-v1", identifier, target.fingerprint, who.id, "opend-settings-v1", selected_purposes, selected_markets)
    return asdict(target), asdict(policy)
