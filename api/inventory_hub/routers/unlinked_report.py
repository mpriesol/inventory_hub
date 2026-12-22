"""Authenticated JSON transport, separate from generic file and log access."""
from fastapi import APIRouter, Depends, Form, Response, UploadFile

from inventory_hub.access import admin_access, operator_access
from inventory_hub.services import unlinked_report as report

router = APIRouter(prefix="/reports", tags=["Reports"])


@router.get("/neprepojene", dependencies=[Depends(operator_access)])
def read_report(response: Response):
    response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return report.current()


@router.post("/neprepojene", dependencies=[Depends(admin_access)])
def replace_report(file: UploadFile, expected: str = Form(max_length=64)):
    return report.publish(file.file.read(report.LIMIT + 1), expected)
