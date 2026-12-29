"""Batch non-urgent fetch and price notifications per account.

New entries wait for the next daily 12:00 UTC digest; hourly retries only send
unsent notices. No SMTP send occurs while a fetch job is creating notices.
"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import logging
import re
from dataclasses import dataclass, field
from sqlalchemy.exc import IntegrityError

from app.core.email_templates import Email, Safe, b, box, button, esc, frag, heading, link, list_rows, p, url_for, wrap
from app.models.email_digest import EmailDigestNotice
from app.models.user import User
from app.models.wishlist import Item, ItemWatch
from app.core.groups import wishlists_visible_to

logger = logging.getLogger(__name__)
MAX_ENTRIES = 150
MAX_BODY = 5000


def _due(now):
    candidate = now.replace(hour=12, minute=0, second=0, microsecond=0)
    return candidate if candidate > now else candidate + timedelta(days=1)


def enqueue(db, user_id, mail, *, audience, item_id=None, event_key="", now=None):
    """Attach a deduplicated notice to the caller's transaction."""
    now = now or datetime.now(timezone.utc)
    due = _due(now)
    key = sha256(f"{audience}:{item_id}:{event_key}:{due.date()}".encode()).hexdigest()
    if db.query(EmailDigestNotice.id).filter_by(user_id=user_id, dedupe_key=key).first():
        return False
    try:
        with db.begin_nested():
            db.add(EmailDigestNotice(user_id=user_id, item_id=item_id, audience=audience,
                dedupe_key=key, subject=mail.subject[:300], body=mail.text[:MAX_BODY],
                created_at=now, due_at=due))
            db.flush()
    except IntegrityError:
        # A concurrent job can safely enqueue the same notice once.
        if db.query(EmailDigestNotice.id).filter_by(user_id=user_id, dedupe_key=key).first():
            return False
        raise
    return True


def _trim_body(text):
    blocks = text.strip().split("\n\n")
    if blocks and blocks[0].startswith("Hi "):
        blocks = blocks[1:]
    if blocks and blocks[-1] in ("GiftGoblin", "- GiftGoblin", "\u2014 GiftGoblin", "Happy gifting!\n- GiftGoblin", "Happy gifting!\n\u2014 GiftGoblin"):
        blocks = blocks[:-1]
    return "\n\n".join(blocks)


@dataclass
class DigestRow:
    title: str
    detail: list[str] = field(default_factory=list)
    links: list[tuple[str, str]] = field(default_factory=list)
    reason: str = ""
    paused_admin: bool = False


def _known_link(line, base_url):
    """Turn only this installation's wishlist links into labelled actions."""
    if not base_url:
        return None
    base = base_url.rstrip("/")
    match = re.fullmatch(r"(.*?)(" + re.escape(base) + r"/wishlists/[0-9]+(?:\?item=[0-9]+)?)", line.strip())
    if match:
        label = match[1].strip().lstrip("-• ").rstrip(":").strip()
        return label or "View item", match[2]
    return None


def _row(mail, audience, base):
    """Adapt queued legacy plain-text templates without a database migration.

    Unknown or changed templates are retained, escaped as plain text; nothing
    relies on parsing a user's content as HTML or granting authority by text.
    """
    subject = mail.subject.removeprefix("GiftGoblin: ")
    body = _trim_body(mail.text)
    blocks = body.split("\n\n")
    prefix = "Price watching paused for "
    if audience == "admin" and subject.startswith(prefix) and len(blocks) == 3:
        title = subject[len(prefix):]
        match = re.fullmatch(r'Price watching was paused for "' + re.escape(title) +
            r'" after ([0-9]+) failed checks? in a row\. Everyone watching it \(([0-9]+)\) will get a grouped update\.', blocks[0])
        if match and blocks[1].startswith("Likely reason: ") and blocks[2].startswith("Switch it back on in the Admin panel under Price watching"):
            failures, watchers = int(match[1]), int(match[2])
            return DigestRow(title, [
                f"{failures} failed {'check' if failures == 1 else 'checks'} in a row",
                f"{watchers} {'watcher' if watchers == 1 else 'watchers'} will receive a grouped update",
            ], reason=blocks[1].removeprefix("Likely reason: "), paused_admin=True)

    # Keep the title once, separate reason and action, and preserve the
    # important effect on the user's subscription.
    warning = "Price checks are failing for "
    if audience == "watcher" and (subject.startswith(prefix) or subject.startswith(warning)) and len(blocks) == 4:
        paused = subject.startswith(prefix)
        title = subject[len(prefix if paused else warning):]
        if paused:
            match = re.fullmatch(r'Price watching for "' + re.escape(title) + r'" has been paused after ([0-9]+) failed checks? in a row\.', blocks[0])
        else:
            match = re.fullmatch(r'GiftGoblin could not check the price of "' + re.escape(title) + r'" on your price watch\. The last ([0-9]+) checks? in a row failed\.', blocks[0])
        if match and blocks[1].startswith("Likely reason: "):
            n = int(match[1])
            known = _known_link(blocks[3], base)
            action = [("View item", known[1])] if known else []
            effect = blocks[2]
            if paused and effect == ("Your watch is still saved, but you will not get price drop alerts for this item until checking is switched back on. "
                    "It restarts automatically when the item's link is updated, or an admin can switch it back on."):
                effect = "Your watch is saved. Price alerts resume when you update the item link or an admin restarts the watch."
            elif not paused:
                remaining = re.fullmatch(r"If it keeps failing, price watching for this item will be paused after ([0-9]+) more failed checks? and we will let you know\.", effect)
                if remaining:
                    count = int(remaining[1])
                    effect = f"Pauses after {count} more failed {'check' if count == 1 else 'checks'}. We will let you know."
            details = [
                ("Paused" if paused else "Checks failing") + f" · {n} failed {'check' if n == 1 else 'checks'}",
                effect,
            ]
            if not known and base and blocks[3]:
                details.append(blocks[3])
            return DigestRow(title, details, links=action, reason=blocks[1].removeprefix("Likely reason: "))

    if subject.startswith("Price Drop: "):
        title = subject.removeprefix("Price Drop: ")
        if len(blocks) >= 2 and blocks[0] == "Good news! An item on your watchlist has dropped in price.":
            prices = blocks[1].splitlines()
            if len(prices) == 4 and prices[0].strip() == title and all(
                line.strip().startswith(prefix) for line, prefix in zip(prices[1:], ("Was: ", "Now: ", "Saving: "))
            ):
                actions = [_known_link(line, base) for block in blocks[2:] for line in block.splitlines()]
                actions = [("View item", action[1]) for action in actions if action]
                remaining = [line for block in blocks[2:] for line in block.splitlines() if not _known_link(line, base)]
                return DigestRow(title, [line.strip() for line in prices[1:]] + remaining, links=actions)

    if subject.startswith("Birthday Reminder: ") and blocks:
        name = subject.removeprefix("Birthday Reminder: ")
        timing = re.fullmatch(re.escape(name) + r"'s birthday is (today|tomorrow|in [0-9]+ days)!", blocks[0])
        if timing:
            details, actions = [timing[1].capitalize()], []
            for block in blocks[1:]:
                for line in block.splitlines():
                    known = _known_link(line, base)
                    if known:
                        actions.append(known)
                    elif line == "Their wishlists:" or line == f"Open GiftGoblin: {base.rstrip('/')}" or line == "Don't forget to check their wishlist on GiftGoblin!":
                        continue
                    else:
                        details.append(line.strip())
            return DigestRow(name, details, actions)

    # Other admin/watcher notice templates retain their complete message,
    # except the redundant whole-digest admin action (already given below).
    details, actions = [], []
    admin_target = url_for(base, "/admin")
    for block in blocks:
        lines = []
        for line in block.splitlines():
            if audience == "admin" and admin_target and line in (
                f"Admin panel: {admin_target}", f"Open Admin panel: {admin_target}",
                f"Open Admin Panel: {admin_target}", "Open the Admin panel to read the report.",
            ):
                continue
            known = _known_link(line, base)
            if known:
                actions.append(known)
            else:
                lines.append(line)
        paragraph = "\n".join(lines).strip()
        if paragraph and paragraph != subject and not (audience == "admin" and paragraph.startswith("New ") and subject.startswith(paragraph + " #")):
            details.append(paragraph)
    return DigestRow(subject, details, actions)


def _row_html(row, shared_reason=""):
    result = [Safe('<strong style="color:#17251d;font-size:16px">'), row.title, Safe("</strong>")]
    for value in row.detail:
        result.extend((Safe('<br><span style="font-size:14px;color:#52635a;white-space:pre-line">'), value, Safe("</span>")))
    if row.reason and row.reason != shared_reason:
        result.extend((Safe('<br><span style="font-size:14px;color:#78350f">'), row.reason, Safe("</span>")))
    for label, target in row.links:
        result.extend((Safe("<br>"), link(label, target)))
    return frag(*result)


def grouped_mail(name, title, entries, base_url, *, audiences=None):
    entries = list(entries)
    audiences = list(audiences) if audiences is not None else [None] * len(entries)
    if len(audiences) != len(entries):
        raise ValueError("Each digest entry needs exactly one audience")
    shown = entries[:MAX_ENTRIES]
    rows = [_row(mail, audiences[i], base_url) for i, mail in enumerate(shown)]
    admin_only = bool(entries) and all(a == "admin" for a in audiences)
    admin_paused = admin_only and len(entries) == len(shown) and all(row.paused_admin for row in rows)
    if admin_paused:
        title = f"{len(entries)} price {'watch' if len(entries) == 1 else 'watches'} paused"
        # Singular grammar belongs in the heading, too.
        subtitle = "Price alerts have stopped for the items below."
    elif admin_only:
        title = "Administration updates"
        subtitle = f"{len(entries)} {'update' if len(entries) == 1 else 'updates'} to review."
    else:
        subtitle = f"{len(entries)} {'update' if len(entries) == 1 else 'updates'} in this digest."
    sections = []
    lines = [f"Hi {name},", title, subtitle]
    groups = {}
    for row, audience in zip(rows, audiences):
        section = "Administration" if audience == "admin" else "Your price watches" if audience == "watcher" else ""
        groups.setdefault(section, []).append(row)
    for section, group in groups.items():
        if section and len(groups) > 1:
            sections.append(Safe(f'<h2 style="margin:18px 0 8px;font-size:17px;line-height:1.3;color:#17251d">{esc(section)}</h2>'))
            lines.append(section)
        # Show an identical failure reason just once for a group of paused
        # watches, including both the short reason and explanation.
        reasons = [r.reason for r in group if r.reason]
        common = reasons[0] if reasons and all(value == reasons[0] for value in reasons) and (
            len(reasons) > 1 or all(r.paused_admin for r in group)
        ) else ""
        sections.append(box(list_rows([_row_html(row, common) for row in group]), padding="2px 14px"))
        for row in group:
            details = [row.title, *row.detail]
            if row.reason and row.reason != common:
                details.append(row.reason)
            details.extend(f"{label}: {target}" for label, target in row.links)
            lines.append("\n".join(details))
        if common:
            label = "Likely reason: " if len(reasons) == len(group) else "Reason for failed or paused checks: "
            sections.append(p(b(label), common, small=True))
            lines.append(label + common)
    if len(entries) > len(shown):
        remaining = len(entries) - len(shown)
        summary = f"{remaining} additional updates (details in GiftGoblin):"
        titles = [mail.subject.removeprefix("GiftGoblin: ")[:300] for mail in entries[len(shown):]]
        lines.extend([summary, "\n".join(f"- {entry}" for entry in titles)])
        sections.append(p(summary, compact=True))
        sections.append(box(list_rows(titles), padding="2px 14px"))
    if admin_paused:
        action = "To resume a watch, open Price watching in the Admin panel."
        sections.append(p(action, muted=True, small=True))
        lines.append(action)
    actions = []
    if "admin" in audiences:
        actions.append(("Open Admin panel", url_for(base_url, "/admin")))
    if not admin_only:
        actions.append(("Open GiftGoblin", url_for(base_url)))
    for label, target in actions:
        if target:
            lines.append(f"{label}: {target}")
    lines.append("GiftGoblin")
    content = frag(heading(title, subtitle), p("Hi ", b(name), ","), *sections,
                   *[button(label, target, secondary=i>0) for i,(label,target) in enumerate(actions)])
    subject = f"GiftGoblin: {title}" if admin_paused else f"GiftGoblin: {title} ({len(entries)})"
    return Email(subject, "\n\n".join(lines) + "\n", wrap(content, base_url))


def _allowed(db, user, row):
    if row.audience == "admin":
        return bool(user.is_admin)
    if row.audience == "watcher" and row.item_id:
        item = db.get(Item, row.item_id)
        if item is None or not db.query(ItemWatch.id).filter_by(item_id=item.id, user_id=user.id).first():
            return False
        return any(wl.id == item.wishlist_id for wl in wishlists_visible_to(db, item.wishlist.owner_id, user.id))
    return False


def flush(db, sender, base_url, now=None):
    now = now or datetime.now(timezone.utc)
    candidates = [row[0] for row in db.query(EmailDigestNotice.user_id).filter(
        EmailDigestNotice.sent_at.is_(None), EmailDigestNotice.due_at <= now
    ).distinct().all()]
    emails = failed = suppressed = 0
    for uid in candidates:
        # Serialize overlapping beat deliveries per account. Never combine accounts.
        user = db.query(User).filter(User.id == uid).with_for_update(skip_locked=True).first()
        if not user:
            db.rollback()
            continue
        rows = db.query(EmailDigestNotice).filter(
            EmailDigestNotice.user_id == uid, EmailDigestNotice.sent_at.is_(None),
            EmailDigestNotice.due_at <= now,
        ).order_by(EmailDigestNotice.due_at, EmailDigestNotice.id).all()
        accepted = []
        for row in rows:
            if user.is_active and user.email and _allowed(db, user, row):
                accepted.append(row)
            else:
                row.sent_at, row.subject, row.body = now, "", ""
                suppressed += 1
        if accepted:
            mail = grouped_mail(user.full_name or user.username, "Your shopping updates", [
                Email(row.subject, row.body, "") for row in accepted
            ], base_url, audiences=[row.audience for row in accepted])
            try:
                success = sender(user.email, mail.subject, mail.text, mail.html)
            except Exception:
                success = False
            if success:
                for row in accepted:
                    row.sent_at, row.subject, row.body = now, "", ""
                emails += 1
            else:
                failed += 1
                logger.warning("Digest delivery failed; retained unsent notices for retry")
        db.commit()
    db.query(EmailDigestNotice).filter(
        EmailDigestNotice.sent_at.isnot(None), EmailDigestNotice.sent_at < now - timedelta(days=14)
    ).delete(synchronize_session=False)
    db.commit()
    return {"emails": emails, "failed": failed, "suppressed": suppressed}
