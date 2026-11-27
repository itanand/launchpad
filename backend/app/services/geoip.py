"""Local IP geolocation from DB-IP Lite (Phase 20A, D30). See https://db-ip.com/db/lite.php (CC BY 4.0).

Two MaxMind-format files live in GEOIP_DIR: `dbip-city-lite.mmdb` (country, region, city) and `dbip-asn-lite.mmdb`
(ASN and organisation). Lookups read them locally: sign-in IPs are never sent to a third party. The worker downloads
the current month's files once a month (`refresh`), and the readers reopen when a file changes.
"""

import gzip
import ipaddress
import logging
import os
import shutil
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from app.core.config import get_settings

log = logging.getLogger(__name__)

FILES = {"city": "dbip-city-lite.mmdb", "asn": "dbip-asn-lite.mmdb"}
URL = "https://download.db-ip.com/free/dbip-{kind}-lite-{month}.mmdb.gz"
ATTRIBUTION = "IP geolocation by DB-IP (db-ip.com), CC BY 4.0"
MAX_AGE_DAYS = 35

_lock = threading.Lock()
_readers: dict[str, tuple[float, object]] = {}


def _dir() -> Path:
    return Path(get_settings().geoip_dir)


def _reader(kind: str):
    """The open reader for one file, reopened when the file's mtime changes; None when it isn't there."""
    path = _dir() / FILES[kind]
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    with _lock:
        cached = _readers.get(kind)
        if cached and cached[0] == mtime:
            return cached[1]
        try:
            import maxminddb  # noqa: PLC0415

            reader = maxminddb.open_database(str(path))
        except Exception as exc:  # noqa: BLE001 - a broken file means "no data", never a failed request
            log.warning("GeoIP file %s unreadable: %s", path, exc)
            return None
        _readers[kind] = (mtime, reader)
        return reader


def reset() -> None:
    """Forget open readers (tests, or after a refresh in the same process)."""
    with _lock:
        _readers.clear()


def is_public(ip: str | None) -> bool:
    try:
        return bool(ip) and ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


def _name(rec: dict | None, key: str) -> str | None:
    v = (rec or {}).get(key) or {}
    names = v.get("names") if isinstance(v, dict) else None
    return (names or {}).get("en") if names else None


def lookup(ip: str | None) -> dict | None:
    """{country_code, country, region, city, asn, org} for a public IP; {"private": True} for a private one;
    None when unknown (bad address, or the GeoIP files aren't downloaded yet)."""
    if not ip:
        return None
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if not addr.is_global:
        return {"private": True, "label": "Private network" if addr.is_private else "Local or reserved address"}
    out: dict = {}
    city = _reader("city")
    if city is not None:
        try:
            rec = city.get(str(addr)) or {}
        except Exception:  # noqa: BLE001
            rec = {}
        country = rec.get("country") or {}
        out.update(country_code=country.get("iso_code"), country=_name(rec, "country"), city=_name(rec, "city"),
                   region=_name({"r": (rec.get("subdivisions") or [{}])[0]}, "r"))
    asn = _reader("asn")
    if asn is not None:
        try:
            rec = asn.get(str(addr)) or {}
        except Exception:  # noqa: BLE001
            rec = {}
        out.update(asn=rec.get("autonomous_system_number"), org=rec.get("autonomous_system_organization"))
    out = {k: v for k, v in out.items() if v is not None}
    return out or None


def place(geo: dict | None) -> str | None:
    """'Mumbai, India' / 'India' / 'Private network'."""
    if not geo:
        return None
    if geo.get("private"):
        return geo.get("label")
    parts = [p for p in (geo.get("city"), geo.get("country")) if p]
    return ", ".join(parts) or None


def status() -> dict:
    out = {"attribution": ATTRIBUTION, "files": {}}
    for kind, name in FILES.items():
        p = _dir() / name
        out["files"][kind] = (datetime.fromtimestamp(p.stat().st_mtime, UTC).isoformat() if p.exists() else None)
    return out


def _stale(path: Path, now: datetime) -> bool:
    if not path.exists():
        return True
    age = now - datetime.fromtimestamp(path.stat().st_mtime, UTC)
    return age.days >= MAX_AGE_DAYS or datetime.fromtimestamp(path.stat().st_mtime, UTC).strftime("%Y-%m") != now.strftime("%Y-%m")


def _previous_month(now: datetime) -> str:
    return (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def refresh(now: datetime | None = None, force: bool = False, client: httpx.Client | None = None) -> dict:
    """Download this month's DB-IP Lite files when missing or from an earlier month. Atomic replace; keeps the old
    file when a download fails. Returns {kind: "updated" | "current" | "error: ..."}."""
    now = now or datetime.now(UTC)
    if not get_settings().geoip_download and not force:
        return {"skipped": "GEOIP_DOWNLOAD=false"}
    d = _dir()
    d.mkdir(parents=True, exist_ok=True)
    out = {}
    own = client is None
    client = client or httpx.Client(timeout=120, follow_redirects=True)
    try:
        for kind, name in FILES.items():
            path = d / name
            if not force and not _stale(path, now):
                out[kind] = "current"
                continue
            tmp = str(d / f".{name}.download")
            try:
                fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
                # DB-IP publishes each month's files during its first days: until then, last month's are the newest.
                # An old file is only replaced by a newer month (the previous month only when there's no file yet).
                months = [now.strftime("%Y-%m")] + ([] if path.exists() else [_previous_month(now)])
                with os.fdopen(fd, "wb") as fh:
                    for i, month in enumerate(months):
                        url = URL.format(kind=kind, month=month)
                        with client.stream("GET", url) as r:
                            if r.status_code == 200:
                                for chunk in r.iter_bytes():
                                    fh.write(chunk)
                                break
                            if i == len(months) - 1:
                                raise RuntimeError(f"{url} answered {r.status_code}")
                plain = tmp + ".mmdb"
                with gzip.open(tmp, "rb") as src, open(plain, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                import maxminddb  # noqa: PLC0415

                maxminddb.open_database(plain).close()  # refuse a file that doesn't open
                os.replace(plain, path)
                out[kind] = "updated"
            except Exception as exc:  # noqa: BLE001
                out[kind] = f"error: {exc}"[:300]
                log.warning("GeoIP refresh of %s failed: %s", kind, exc)
            finally:
                for p in (tmp, tmp + ".mmdb"):
                    try:
                        os.unlink(p)
                    except OSError:
                        pass
    finally:
        if own:
            client.close()
    reset()
    return out
