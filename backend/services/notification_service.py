"""SMS / WhatsApp notifications with .ics calendar invite generation."""
from config import settings
from services.otp_service import mask_phone


class NotificationService:
    async def send_confirmation(self, booking: dict, phone: str, method: str = "sms"):
        ics = self._generate_ics(booking)
        message = (
            f"Appointment Confirmed!\n"
            f"{booking['date']} at {booking['time']}\n"
            f"Doctor: {booking['doctor']}\n"
            f"Ref: {booking['reference']}\n"
            f"Paid: Rs.{booking['amount']}\n\n"
            f"To reschedule/cancel, reply or visit the clinic website."
        )
        if method == "whatsapp" and settings.WHATSAPP_API_KEY:
            await self._send_whatsapp(phone, message, ics)
        else:
            await self._send_sms(phone, message)
        print(f"[NOTIFICATION] {mask_phone(phone)}: {booking.get('reference', '')}")

    def _generate_ics(self, booking: dict) -> str:
        from datetime import datetime
        try:
            start = datetime.fromisoformat(booking.get("start_iso", ""))
            end = datetime.fromisoformat(booking.get("end_iso", ""))
            ds = start.strftime("%Y%m%dT%H%M%S")
            de = end.strftime("%Y%m%dT%H%M%S")
        except Exception:
            ds = de = ""
        return (
            "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//FoxwelBooking//EN\n"
            "BEGIN:VEVENT\n"
            f"DTSTART:{ds}\nDTEND:{de}\n"
            f"SUMMARY:Appointment with {booking.get('doctor', 'Doctor')}\n"
            f"DESCRIPTION:Ref {booking.get('reference', '')} | Paid Rs.{booking.get('amount', 0)}\n"
            f"LOCATION:{booking.get('location', 'Clinic')}\n"
            "STATUS:CONFIRMED\nEND:VEVENT\nEND:VCALENDAR"
        )

    async def _send_sms(self, phone: str, message: str):
        if settings.TWILIO_ACCOUNT_SID:
            from twilio.rest import Client
            client = Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)
            client.messages.create(body=message, from_=settings.TWILIO_PHONE, to=phone)
        else:
            print(f"[SMS TEST] {mask_phone(phone)}: {message}")

    async def _send_whatsapp(self, phone: str, message: str, ics: str):
        print(f"[WHATSAPP TEST] {mask_phone(phone)}: {message}")

    async def send_cancellation(self, booking: dict, phone: str, refund_info: dict):
        message = (
            f"Appointment Cancelled\nRef: {booking['reference']}\n"
            f"Refund: Rs.{refund_info.get('refund_amount', 0)}\n"
            f"Refund will be processed in 5-7 business days."
        )
        await self._send_sms(phone, message)
