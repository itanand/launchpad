import re
from typing import Any

from fastapi import APIRouter, Body, File, HTTPException, UploadFile, status
from fastapi.responses import FileResponse

from app.core import standards
from app.core.config import get_settings
from app.core.deps import CurrentUser
from app.schemas.inventory import ValidationResult
from app.services import inventory

router = APIRouter(tags=["inventory"])


@router.get("/meta")
def meta(_: CurrentUser):
    """Options and limits the wizard needs. Sourced from versions.yml and standards."""
    return {
        "frappe_versions": [{"value": k, **v} for k, v in standards.frappe_versions().items()],
        "known_apps": [{"name": k, **v} for k, v in standards.KNOWN_APPS.items()],
        "tiers": {str(k): v for k, v in inventory.TIER_LAYOUTS.items()},
        "minimums": {"vcpu": standards.MIN_VCPU, "ram_gb": standards.MIN_RAM_GB, "disk_gb": standards.MIN_DISK_GB},
        "recommended_ram_gb": standards.RECOMMENDED_RAM_GB,
        "default_ssh_user": standards.DEFAULT_SSH_USER,
        "supported_os": {v: standards.supported_ubuntu(v) for v in standards.frappe_versions()},
        "prerequisites": standards.prerequisites(),
        "csv_columns": inventory.CSV_COLUMNS,
    }


@router.get("/versions")
def versions():
    """Public: supported Frappe versions and their prerequisites (shown on the landing page).
    Contains no secrets; sourced from ansible/versions.yml."""
    return {"versions": standards.prerequisites()}


@router.post("/inventory/validate", response_model=ValidationResult)
def validate(_: CurrentUser, body: dict[str, Any] = Body(...)):
    """Validate an inventory without saving it (used live by the wizard)."""
    body = {k: v for k, v in body.items() if k not in ("client_id", "backup_credentials")}
    _, result = inventory.validate_inventory(body)
    return result


@router.post("/inventory/parse")
async def parse(_: CurrentUser, file: UploadFile = File(...)):
    """Parse an uploaded YAML/CSV inventory into wizard fields. Doesn't save anything."""
    content = await file.read(inventory.MAX_UPLOAD_BYTES + 1)
    try:
        data = inventory.parse_upload(file.filename or "", content)
    except inventory.UploadError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
    return {"data": data}


_TEMPLATE_NAME = re.compile(r"^tier[123]\.(yaml|csv)$")


@router.get("/templates/{filename}")
def template(filename: str, _: CurrentUser):
    if not _TEMPLATE_NAME.match(filename):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Template not found")
    path = get_settings().templates_dir / filename
    if not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Template not found")
    media = "text/csv" if filename.endswith(".csv") else "application/yaml"
    return FileResponse(path, media_type=media, filename=f"launchpad-{filename}")
