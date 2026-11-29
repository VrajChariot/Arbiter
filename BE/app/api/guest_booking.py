from fastapi import APIRouter, HTTPException

from app.auth.deps import CurrentGuest, DbDep
from app.domain.auth import GuestBooking
from app.use_cases import guest_links

router = APIRouter(prefix="/api/guest", tags=["guest"])


@router.get("/booking", operation_id="guestBooking")
async def guest_booking(guest: CurrentGuest, db: DbDep) -> GuestBooking:
    try:
        return await guest_links.guest_booking(db, guest.reservation_id)
    except guest_links.ReservationNotFound:
        raise HTTPException(status_code=404, detail="Reservation not found") from None
