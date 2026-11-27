"""Receipt Generation Service.
Generates unique, downloadable, printable PDF receipts for verified payments only.
Enforces patient ownership, prevents duplicate receipts for the same payment,
and includes all clinic, patient, appointment, and payment metadata.
"""
import io
import os
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import select

from models.database import Booking, BookingStatus, Clinic, Doctor, Patient, Receipt, Service, async_session

RECEIPTS_DIR = Path(__file__).resolve().parent.parent / "receipts_storage"
RECEIPTS_DIR.mkdir(parents=True, exist_ok=True)


def normalize_phone(phone: Optional[str]) -> str:
    """Normalize phone numbers for comparison (extract digits, keep last 10 digits)."""
    if not phone:
        return ""
    digits = re.sub(r"\D", "", phone)
    if len(digits) >= 10:
        return digits[-10:]
    return digits


def verify_patient_access(booking_phone: Optional[str], requesting_phone: Optional[str]) -> bool:
    """Verify that the requesting phone belongs to the patient who booked."""
    if not requesting_phone:
        return False
    norm_booked = normalize_phone(booking_phone)
    norm_req = normalize_phone(requesting_phone)
    return bool(norm_booked and norm_req and norm_booked == norm_req)


def generate_receipt_pdf(
    clinic_name: str,
    patient_name: str,
    patient_phone: str,
    doctor_name: str,
    service_name: str,
    appointment_time: datetime,
    receipt_number: str,
    booking_reference: str,
    payment_id: str,
    amount: float,
    currency: str = "INR",
    payment_date: Optional[datetime] = None,
    payment_status: str = "Paid",
) -> bytes:
    """Generate a high-quality printable PDF receipt using ReportLab."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=36,
        leftMargin=36,
        topMargin=36,
        bottomMargin=36,
    )
    story = []
    styles = getSampleStyleSheet()

    # Custom styles
    title_style = ParagraphStyle(
        "DocTitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=20,
        leading=24,
        textColor=colors.HexColor("#1e3a8a"),
    )
    subtitle_style = ParagraphStyle(
        "DocSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=12,
        leading=16,
        textColor=colors.HexColor("#475569"),
    )
    badge_style = ParagraphStyle(
        "PaidBadge",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=14,
        leading=18,
        textColor=colors.HexColor("#15803d"),
        alignment=2,  # Right align
    )
    section_heading = ParagraphStyle(
        "SectionHeading",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=12,
        leading=15,
        textColor=colors.HexColor("#1e293b"),
        spaceAfter=6,
    )
    body_bold = ParagraphStyle(
        "BodyBold",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9,
        leading=13,
        textColor=colors.HexColor("#1e293b"),
    )
    body_text = ParagraphStyle(
        "BodyTextCustom",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=13,
        textColor=colors.HexColor("#334155"),
    )
    footer_text = ParagraphStyle(
        "FooterCustom",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        leading=11,
        textColor=colors.HexColor("#64748b"),
        alignment=1,  # Center
    )

    if not payment_date:
        payment_date = datetime.now()

    # Header Table: Clinic Name & PAID Badge
    header_data = [
        [
            Paragraph(f"<b>{clinic_name.upper()}</b>", title_style),
            Paragraph("<b>● PAID</b>", badge_style),
        ],
        [
            Paragraph("Official Healthcare Appointment & Payment Receipt", subtitle_style),
            Paragraph(f"<font color='#059669'>Verified Server-Side</font>", ParagraphStyle("SubRight", parent=body_text, alignment=2)),
        ],
    ]
    header_table = Table(header_data, colWidths=[4.5 * inch, 2.5 * inch])
    header_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
    ]))
    story.append(header_table)
    story.append(Spacer(1, 10))
    story.append(HRFlowable(width="100%", thickness=1.5, color=colors.HexColor("#2563eb"), spaceAfter=15))

    # Meta Overview Box (Receipt #, Booking Ref, Date, Payment ID)
    curr_symbol = "Rs." if currency == "INR" else currency
    p_date_str = payment_date.strftime("%d %b %Y, %I:%M %p")
    appt_date_str = appointment_time.strftime("%A, %d %b %Y at %I:%M %p")

    meta_data = [
        [
            Paragraph("<b>Receipt Number:</b>", body_bold),
            Paragraph(receipt_number, body_text),
            Paragraph("<b>Payment Date:</b>", body_bold),
            Paragraph(p_date_str, body_text),
        ],
        [
            Paragraph("<b>Booking ID (Ref):</b>", body_bold),
            Paragraph(f"<b>{booking_reference}</b>", body_bold),
            Paragraph("<b>Payment ID:</b>", body_bold),
            Paragraph(f"<code>{payment_id}</code>", body_text),
        ],
        [
            Paragraph("<b>Payment Status:</b>", body_bold),
            Paragraph(f"<font color='#16a34a'><b>{payment_status}</b></font>", body_bold),
            Paragraph("<b>Currency:</b>", body_bold),
            Paragraph(currency, body_text),
        ],
    ]
    meta_table = Table(meta_data, colWidths=[1.6 * inch, 2.1 * inch, 1.4 * inch, 1.9 * inch])
    meta_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#cbd5e1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(meta_table)
    story.append(Spacer(1, 15))

    # Patient & Doctor Details Table
    story.append(Paragraph("Appointment Details", section_heading))
    details_data = [
        [
            Paragraph("<b>Patient Name:</b>", body_bold),
            Paragraph(patient_name, body_text),
            Paragraph("<b>Doctor:</b>", body_bold),
            Paragraph(f"Dr. {doctor_name}", body_text),
        ],
        [
            Paragraph("<b>Patient Phone:</b>", body_bold),
            Paragraph(patient_phone, body_text),
            Paragraph("<b>Service Booked:</b>", body_bold),
            Paragraph(service_name, body_text),
        ],
        [
            Paragraph("<b>Appointment Time:</b>", body_bold),
            Paragraph(appt_date_str, body_bold),
            Paragraph("<b>Clinic / Location:</b>", body_bold),
            Paragraph(clinic_name, body_text),
        ],
    ]
    details_table = Table(details_data, colWidths=[1.6 * inch, 2.1 * inch, 1.4 * inch, 1.9 * inch])
    details_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#ffffff")),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#e2e8f0")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#f1f5f9")),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(details_table)
    story.append(Spacer(1, 18))

    # Itemized Billing Table
    story.append(Paragraph("Payment Breakdown", section_heading))
    items_data = [
        [
            Paragraph("<b>Item / Description</b>", body_bold),
            Paragraph("<b>Qty</b>", body_bold),
            Paragraph("<b>Amount</b>", ParagraphStyle("RightBold", parent=body_bold, alignment=2)),
        ],
        [
            Paragraph(f"Consultation / Procedure Fee — {service_name}<br/><font color='#64748b' size=7>Confirmed booking Ref: {booking_reference}</font>", body_text),
            Paragraph("1", body_text),
            Paragraph(f"{curr_symbol} {amount:.2f}", ParagraphStyle("Right", parent=body_text, alignment=2)),
        ],
        [
            Paragraph("<b>Total Amount Paid:</b>", body_bold),
            Paragraph("", body_text),
            Paragraph(f"<b>{curr_symbol} {amount:.2f}</b>", ParagraphStyle("TotalRight", parent=body_bold, fontSize=11, alignment=2, textColor=colors.HexColor("#1e3a8a"))),
        ],
    ]
    items_table = Table(items_data, colWidths=[4.5 * inch, 0.8 * inch, 1.7 * inch])
    items_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
        ("LINEBELOW", (0, 0), (-1, 0), 1, colors.HexColor("#cbd5e1")),
        ("LINEABOVE", (0, -1), (-1, -1), 1, colors.HexColor("#cbd5e1")),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#f8fafc")),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#e2e8f0")),
    ]))
    story.append(items_table)
    story.append(Spacer(1, 25))

    # Security & Verification note
    security_box = [
        [
            Paragraph(
                "<b>Notice & Verification:</b> This electronic receipt confirms that your appointment is officially confirmed "
                f"and payment of {curr_symbol} {amount:.2f} has been verified server-side via transaction ID <code>{payment_id}</code>. "
                "Please present this receipt or your Booking ID when checking in at the clinic.",
                ParagraphStyle("Notice", parent=body_text, fontSize=8, leading=11, textColor=colors.HexColor("#475569")),
            )
        ]
    ]
    sec_table = Table(security_box, colWidths=[7.0 * inch])
    sec_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#ecfdf5")),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#6ee7b7")),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
    ]))
    story.append(sec_table)
    story.append(Spacer(1, 25))

    # Footer
    story.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#e2e8f0"), spaceAfter=10))
    story.append(Paragraph(f"Thank you for choosing {clinic_name}. For inquiries, contact clinic reception.", footer_text))
    story.append(Paragraph("System generated electronic invoice • No physical signature required.", footer_text))

    doc.build(story)
    return buffer.getvalue()


class ReceiptService:
    """Service to create, store, and fetch receipts safely."""

    @staticmethod
    async def get_or_create_receipt(
        booking_reference: str,
        requesting_phone: Optional[str] = None,
        require_phone_auth: bool = True,
    ) -> Tuple[Receipt, bytes]:
        """Fetch or generate a receipt for a verified booking.

        - Ensures booking exists and payment is verified (CONFIRMED + payment_id).
        - Verifies that patient phone matches requesting_phone if require_phone_auth is True.
        - Prevents duplicate receipts for the same booking/payment.
        - Returns (Receipt, pdf_bytes).
        """
        async with async_session() as session:
            # Query booking with joined relations
            q = (
                select(Booking, Patient, Doctor, Service, Clinic)
                .join(Doctor, Booking.doctor_id == Doctor.id)
                .join(Clinic, Booking.clinic_id == Clinic.id)
                .outerjoin(Patient, Booking.patient_id == Patient.id)
                .outerjoin(Service, Booking.service_id == Service.id)
                .where(Booking.reference_code == booking_reference)
            )
            res = await session.execute(q)
            row = res.first()
            if not row:
                raise ValueError(f"Booking reference '{booking_reference}' not found.")

            booking, patient, doctor, service, clinic = row

            patient_phone = patient.phone if patient else ""
            patient_name = patient.name if patient else "Patient"
            doctor_name = doctor.name if doctor else "Doctor"
            service_name = service.name if service else "Consultation"
            clinic_name = clinic.name if clinic else "Foxwel Hospital"

            # Check phone ownership if required
            if require_phone_auth:
                if not verify_patient_access(patient_phone, requesting_phone):
                    raise PermissionError("Access denied: You can only access receipts for your own bookings.")

            # Payment & confirmation verification check
            # Do NOT generate receipts for failed, pending, or unverified payments!
            if booking.status != BookingStatus.CONFIRMED:
                raise ValueError(f"Cannot generate receipt: Appointment status is '{booking.status.value}', not confirmed.")

            if not booking.payment_id or not booking.payment_id.strip():
                raise ValueError("Cannot generate receipt: Verified payment ID is missing.")

            # Check if receipt already exists (prevent duplicate receipts for same payment)
            existing_receipt_res = await session.execute(
                select(Receipt).where(Receipt.booking_id == booking.id)
            )
            existing_receipt = existing_receipt_res.scalar_one_or_none()

            if existing_receipt:
                pdf_path = RECEIPTS_DIR / (existing_receipt.pdf_filename or f"{existing_receipt.receipt_number}.pdf")
                if pdf_path.exists():
                    pdf_bytes = pdf_path.read_bytes()
                else:
                    # Regenerate PDF if file was deleted
                    pdf_bytes = generate_receipt_pdf(
                        clinic_name=clinic_name,
                        patient_name=existing_receipt.patient_name,
                        patient_phone=existing_receipt.patient_phone,
                        doctor_name=existing_receipt.doctor_name,
                        service_name=existing_receipt.service_name,
                        appointment_time=existing_receipt.appointment_time,
                        receipt_number=existing_receipt.receipt_number,
                        booking_reference=booking.reference_code,
                        payment_id=existing_receipt.payment_id,
                        amount=existing_receipt.amount,
                        currency=existing_receipt.currency,
                        payment_date=existing_receipt.payment_date,
                        payment_status=existing_receipt.payment_status,
                    )
                    pdf_path.write_bytes(pdf_bytes)
                return existing_receipt, pdf_bytes

            # Generate new unique receipt
            receipt_number = f"RCP-{datetime.now().strftime('%y%m%d')}-{uuid.uuid4().hex[:6].upper()}"
            pdf_filename = f"{receipt_number}.pdf"
            pdf_path = RECEIPTS_DIR / pdf_filename

            amount = float(booking.amount or 0.0)
            payment_date = booking.confirmed_at or booking.created_at or datetime.now()

            pdf_bytes = generate_receipt_pdf(
                clinic_name=clinic_name,
                patient_name=patient_name,
                patient_phone=patient_phone,
                doctor_name=doctor_name,
                service_name=service_name,
                appointment_time=booking.slot_start,
                receipt_number=receipt_number,
                booking_reference=booking.reference_code,
                payment_id=booking.payment_id,
                amount=amount,
                currency="INR",
                payment_date=payment_date,
                payment_status="Paid",
            )
            pdf_path.write_bytes(pdf_bytes)

            receipt = Receipt(
                receipt_number=receipt_number,
                booking_id=booking.id,
                booking_reference=booking.reference_code,
                clinic_id=booking.clinic_id,
                patient_id=booking.patient_id or "unknown",
                patient_name=patient_name,
                patient_phone=patient_phone,
                doctor_name=doctor_name,
                service_name=service_name,
                appointment_time=booking.slot_start,
                amount=amount,
                currency="INR",
                payment_id=booking.payment_id,
                payment_order_id=booking.payment_order_id,
                payment_status="Paid",
                payment_date=payment_date,
                pdf_filename=pdf_filename,
            )
            session.add(receipt)
            await session.commit()
            await session.refresh(receipt)

            return receipt, pdf_bytes
