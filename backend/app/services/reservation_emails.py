"""Content for the "your reservation ends tomorrow" email. The worker wraps the HTML in the branded shell and sends it."""
from app.core.email_templates import Safe, b, box, button, frag, heading, link, list_rows, p, wishlist_url
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


@dataclass
class ExpiringReservation:
    item_title: str
    wishlist_name: str
    owner_name: str
    wishlist_id: int
    expires_at: datetime


def _local(value: datetime, tz_name: str | None) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    try:
        return value.astimezone(ZoneInfo(tz_name)) if tz_name else value.astimezone(timezone.utc)
    except Exception:
        return value.astimezone(timezone.utc)


def format_when(value: datetime, tz_name: str | None = None) -> str:
    local = _local(value, tz_name)
    hour = local.strftime("%I").lstrip("0") or "12"
    zone = local.strftime("%Z") or "UTC"
    return f"{local.strftime('%A')} {local.day} {local.strftime('%B')} at {hour}:{local.strftime('%M')} {local.strftime('%p').lower()} {zone}"


def build_expiry_email(
    user_name: str,
    reservations: list[ExpiringReservation],
    frontend_url: str = "",
    tz_name: str | None = None,
) -> tuple[str, str, str]:
    """Returns (subject, plain text, inner HTML)."""
    count = len(reservations)
    base = frontend_url.rstrip("/")
    many = count != 1

    if many:
        subject = f"{count} of your reserved gifts become available again tomorrow"
    else:
        subject = f"Your reservation for {reservations[0].item_title} ends tomorrow"

    intro = (
        "These reservations end within the next 24 hours. "
        if many else "This reservation ends within the next 24 hours. "
    ) + "If you haven't bought the gift by then, it will be marked as available again and anyone on the list will be able to buy it."

    text_lines = [
        f"- {r.item_title} ({r.owner_name}'s \"{r.wishlist_name}\"), ends {format_when(r.expires_at, tz_name)}"
        + (f"\n  {base}/wishlists/{r.wishlist_id}" if base else "")
        for r in reservations
    ]
    text = (
        f"Hi {user_name},\n\n{intro}\n\n"
        + "\n".join(text_lines)
        + "\n\nAlready bought it? Open the list and mark it as purchased so nobody else buys it too.\n\n"
        "You can turn these reminders off in your notification settings.\n\n"
        "Happy gifting!\n- GiftGoblin"
    )

    rows = [
        frag(Safe("<strong>"), link(r.item_title, wishlist_url(frontend_url, r.wishlist_id)), Safe("</strong><br>"),
             Safe('<span style="color:#52635a;font-size:14px">'), r.owner_name, "'s ", r.wishlist_name,
             Safe('</span><br><span style="font-size:14px;color:#78350f;font-weight:600">Ends '),
             format_when(r.expires_at, tz_name), Safe("</span>"))
        for r in reservations
    ]
    target = wishlist_url(frontend_url, reservations[0].wishlist_id) if not many else base
    content = frag(
        heading("Reservations end tomorrow" if many else "Reservation ends tomorrow", icon="&#9203;"),
        p("Hi ", b(user_name), ","),
        p(intro),
        box(list_rows(rows), padding="2px 14px"),
        p("Already bought it? Open the list and mark it as purchased so nobody else buys it too."),
        button("Mark it as bought" if not many else "Open GiftGoblin", target),
        p("You can turn these reminders off in your notification settings.", muted=True, small=True),
    )
    return subject, text, content
