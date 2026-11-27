"""Receipt API Router.
Endpoints for downloading and viewing appointment payment receipts.
Ensures patients can access only their own receipts via phone number verification.
"""
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel

from services.receipt_service import ReceiptService

router = APIRouter(prefix="/api/v1/receipts", tags=["receipts"])


class ReceiptRequest(BaseModel):
    reference: str
    phone: str


@router.get("/{reference}/download")
async def download_receipt(
    reference: str,
    phone: Optional[str] = Query(None, description="Patient phone number for authorization"),
):
    """Download PDF receipt for a verified booking. Requires patient's phone number for authorization."""
    if not phone or not phone.strip():
        raise HTTPException(
            status_code=401,
            detail="Patient phone number is required to access appointment receipts.",
        )

    try:
        receipt, pdf_bytes = await ReceiptService.get_or_create_receipt(
            booking_reference=reference,
            requesting_phone=phone,
            require_phone_auth=True,
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        msg = str(e)
        if "not found" in msg.lower():
            raise HTTPException(status_code=404, detail=msg)
        raise HTTPException(status_code=400, detail=msg)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to generate receipt: {str(e)}")

    filename = f"Receipt-{receipt.receipt_number}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-cache",
        },
    )


@router.get("/{reference}/details")
async def get_receipt_details(
    reference: str,
    phone: Optional[str] = Query(None, description="Patient phone number for authorization"),
):
    """Retrieve appointment receipt metadata. Requires patient's phone number."""
    if not phone or not phone.strip():
        raise HTTPException(
            status_code=401,
            detail="Patient phone number is required to access appointment receipts.",
        )

    try:
        receipt, _ = await ReceiptService.get_or_create_receipt(
            booking_reference=reference,
            requesting_phone=phone,
            require_phone_auth=True,
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        msg = str(e)
        if "not found" in msg.lower():
            raise HTTPException(status_code=404, detail=msg)
        raise HTTPException(status_code=400, detail=msg)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Receipt error: {str(e)}")

    download_url = f"/api/v1/receipts/{receipt.booking_reference}/download?phone={quote(phone)}"
    return {
        "success": True,
        "receipt_number": receipt.receipt_number,
        "booking_id": receipt.booking_reference,
        "patient_name": receipt.patient_name,
        "patient_phone": receipt.patient_phone,
        "doctor_name": receipt.doctor_name,
        "service_name": receipt.service_name,
        "appointment_time": receipt.appointment_time.isoformat() if receipt.appointment_time else None,
        "amount": receipt.amount,
        "currency": receipt.currency,
        "payment_id": receipt.payment_id,
        "payment_status": receipt.payment_status,
        "payment_date": receipt.payment_date.isoformat() if receipt.payment_date else None,
        "download_url": download_url,
    }


@router.post("/generate")
async def generate_receipt_api(req: ReceiptRequest):
    """Explicit endpoint to request receipt generation or lookup."""
    return await get_receipt_details(reference=req.reference, phone=req.phone)
