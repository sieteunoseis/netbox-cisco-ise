"""
ISE <-> NetBox NAD sync report.

Compares NetBox devices that should be ISE Network Access Devices against the ISE NAD list:
- NetBox devices missing from ISE (matched by name, then by an exact-IP ERS lookup)
- ISE NADs with no NetBox device (matched against every NetBox device name, VC name and primary IP)
- ISE NADs whose NetBox device is decommissioning/offline (candidates for removal from ISE)

Read-only on both sides. NADs defined by a subnet (mask < 32) are not matched by the exact-IP lookup.
"""

import re
from concurrent.futures import ThreadPoolExecutor

from dcim.models import Device
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from .views import get_device_lookup_method

CACHE_KEY = "ise_sync_report"
IP_RE = re.compile(r"^\d+\.\d+\.\d+\.\d+$")


def get_sync_settings():
    config = settings.PLUGINS_CONFIG.get("netbox_cisco_ise", {})
    return {
        "statuses": config.get("sync_netbox_statuses", ["active"]),
        "roles": config.get("sync_netbox_roles", []),
        "ignore_prefixes": config.get("sync_ignore_ise_prefixes", []),
        "stale_statuses": config.get("sync_stale_statuses", ["decommissioning", "offline"]),
        "cache_timeout": config.get("sync_cache_timeout", 900),
    }


def normalize_name(raw):
    """Lowercase short hostname; IP-address names are kept whole."""
    s = (raw or "").strip().lower()
    return s if IP_RE.match(s) else s.split(".")[0]


def _primary_ip(device):
    ip = device.primary_ip4 or device.primary_ip6
    return str(ip.address.ip) if ip else None


def _device_row(device, **extra):
    return {
        "id": device.pk,
        "name": device.name,
        "url": device.get_absolute_url(),
        "match_name": device.virtual_chassis.name if device.virtual_chassis else device.name,
        "status": device.get_status_display(),
        "status_color": device.get_status_color(),
        "role": device.role.name if device.role else "",
        "site": device.site.name if device.site else "",
        "site_url": device.site.get_absolute_url() if device.site else "",
        "primary_ip": _primary_ip(device),
        **extra,
    }


def get_report(client, refresh=False):
    """Return the cached report, building it when missing or when refresh=True."""
    if not refresh:
        cached = cache.get(CACHE_KEY)
        if cached:
            return {**cached, "cached": True}
    cfg = get_sync_settings()
    report = build_report(client, cfg)
    cache.set(CACHE_KEY, report, cfg["cache_timeout"])
    return {**report, "cached": False}


def build_report(client, cfg):
    ignore = [p.lower() for p in cfg["ignore_prefixes"]]
    all_nads = client.list_network_devices()
    nads = [n for n in all_nads if not any(n["name"].lower().startswith(p) for p in ignore)]
    nad_keys = {normalize_name(n["name"]) for n in nads}

    devices = Device.objects.exclude(name__isnull=True).exclude(name="")
    devices = devices.select_related(
        "role", "site", "device_type__manufacturer", "primary_ip4", "primary_ip6", "virtual_chassis"
    )

    stale = set(cfg["stale_statuses"])
    by_key = {}  # normalized name (VC name for VC members) -> device, preferring non-stale
    by_ip = {}
    in_scope = {}
    for device in devices:
        key = normalize_name(device.virtual_chassis.name if device.virtual_chassis else device.name)
        current = by_key.get(key)
        if current is None or (current.status in stale and device.status not in stale):
            by_key[key] = device
        ip = _primary_ip(device)
        if ip:
            by_ip.setdefault(ip, device)
        if device.status not in cfg["statuses"]:
            continue
        if cfg["roles"] and (not device.role or device.role.slug not in cfg["roles"]):
            continue
        if get_device_lookup_method(device)[0] != "nad":
            continue
        # One row per virtual chassis: ISE knows it by the chassis name
        if key not in in_scope or (device.virtual_chassis and device.virtual_chassis.master_id == device.pk):
            in_scope[key] = device

    # NetBox -> ISE: name first, then exact-IP lookup for the leftovers
    unmatched = [(k, d) for k, d in in_scope.items() if k not in nad_keys]
    with_ip = [(k, d, _primary_ip(d)) for k, d in unmatched if _primary_ip(d)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        hits = list(pool.map(lambda row: client.find_network_device_name_by_ip(row[2]), with_ip))
    alias = {}  # normalized ISE name -> NetBox device matched by IP
    ip_matches = []
    for (key, device, ip), hit in zip(with_ip, hits):
        if hit:
            alias[normalize_name(hit)] = device
            ip_matches.append(_device_row(device, ise_name=hit))
    matched_by_ip = {d.pk for d in alias.values()}
    missing_from_ise = [_device_row(d) for _, d in unmatched if d.pk not in matched_by_ip]

    # ISE -> NetBox: against every device (any status/role), IP aliases, and IP-named NADs
    missing_from_netbox = []
    stale_in_ise = []
    for nad in nads:
        key = normalize_name(nad["name"])
        device = by_key.get(key) or alias.get(key) or (by_ip.get(key) if IP_RE.match(key) else None)
        if device is None:
            missing_from_netbox.append(nad)
        elif device.status in stale:
            stale_in_ise.append(_device_row(device, ise_name=nad["name"], ise_description=nad["description"]))

    def by_name(rows):
        return sorted(rows, key=lambda r: r["name"].lower())

    return {
        "generated_at": timezone.now(),
        "settings": cfg,
        "ise_total": len(all_nads),
        "ise_ignored": len(all_nads) - len(nads),
        "ise_count": len(nads),
        "netbox_count": len(in_scope),
        "missing_from_ise": by_name(missing_from_ise),
        "missing_from_netbox": by_name(missing_from_netbox),
        "stale_in_ise": by_name(stale_in_ise),
        "ip_matches": by_name(ip_matches),
    }
