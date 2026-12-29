"""Optional real Chromium screenshot gate for synthetic email content.

Run from backend: python tests/render_email_previews.py <output directory>.
No SMTP, requests, external links, cookies, live data or third-party resources.
"""
import sys
import os
from pathlib import Path
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("SECRET_KEY", "synthetic-preview-only")
os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from playwright.sync_api import sync_playwright
from app.core import email_templates as et
from app.services.email_digest import grouped_mail
from app.services.reservation_emails import ExpiringReservation, build_expiry_email

BASE = "https://gifts.example.com"
LONG = "Lightweight adjustable reading lamp with an extra-long descriptive product title"

def fixtures():
    reason = "The store is blocking us"
    detail = "The store did not let GiftGoblin read the page, or it is not responding. Large retailers often do this."
    admin = [et.price_watch_paused_admin_email("Sam", title, reason, detail, 7, 1, 3, i, BASE)
             for i, title in enumerate(("Adjustable desk light", "Hiking flask"), 1)]
    warning = et.price_watch_warning_email("Sam", LONG, reason, detail, 3, 4, 3, 3, BASE)
    paused = et.price_watch_paused_email("Sam", LONG, reason, detail, 7, 3, 3, BASE)
    price = et.price_drop_email("Sam", "Reading lamp", 99.99, 69.99, "$", None, 3, 3, BASE)
    tier = et.tier_unavailable_admin_email("Sam","Page reader","The service returned an account limit.","in about 30 minutes",BASE)
    recovered = et.tier_recovered_admin_email("Sam","Page reader",BASE)
    birthday_1 = et.birthday_email("Alex",7,[(3,"Birthday wish list"),(4,"Books and games")],BASE)
    birthday_2 = et.birthday_email("Taylor",7,[],BASE)
    dates = [ExpiringReservation(LONG,"Family gift ideas","Taylor",3,datetime(2027,1,3,14,tzinfo=timezone.utc)),
             ExpiringReservation("Coffee maker","Home essentials","Nicole",4,datetime(2027,1,3,15,tzinfo=timezone.utc))]
    _, _, reservation_content = build_expiry_email("Sam",dates,BASE,"Pacific/Auckland")
    report = et.simple_email("New issue #12","New issue",["Report #12 was submitted.","Open the Admin panel to read the report."],BASE,"Open Admin panel",f"{BASE}/admin")
    return {
        "01-admin-pauses":grouped_mail("Sam","Your shopping updates",admin,BASE,audiences=["admin","admin"]).html,
        "02-mixed-digest":grouped_mail("Sam","Your shopping updates",[admin[0],tier,recovered,report,warning,paused,price],BASE,
                                        audiences=["admin"]*4+["watcher"]*3).html,
        "03-price-warning":warning.html, "04-price-paused":paused.html, "05-price-drop":price.html,
        "06-tier-outage":tier.html,"07-tier-recovered":recovered.html,
        "08-birthdays":grouped_mail("Sam","Upcoming birthdays",[birthday_1,birthday_2],BASE).html,
        "09-wishlist-digest":et.digest_email("Sam",[et.DigestEntry("Alex",3,"Birthday gift ideas",2,0),et.DigestEntry("Taylor",4,"Books and games",1,1)],BASE).html,
        "10-link-failure":et.broken_links_email("Sam",[et.BrokenLink(LONG,"page_missing",3),et.BrokenLink("Coffee maker","site_gone",4)],3,BASE).html,
        "11-reserved-items":et.reserved_items_email("Sam",[et.ReservedRow(LONG,"Taylor","Family gift ideas",3,3,"Saturday 2 January"),et.ReservedRow("Coffee maker","Nicole","Home essentials",4,4,"Sunday 3 January")],BASE).html,
        "12-reservation-expiry":et.wrap(reservation_content,BASE),
        "13-group-invitation":et.group_invite_email("Sam","Alex","Family birthdays",BASE).html,
        "14-group-added":et.group_added_email("Sam","Taylor","Book readers",BASE).html,
        "15-secret-santa":et.simple_email("Secret Santa draw complete","The Secret Santa draw is done",["Hi Sam,","Open your personal Secret Santa page to see your assigned recipient.","Keep it secret!"],BASE,"Open Secret Santa",f"{BASE}/santa/open/1/2").html,
        "16-feedback-status":et.bug_status_email("Sam","Bug","resolved","The toolbar wraps on smaller screens","Fixed in the latest version.",BASE,"Bug update").html,
        "17-feedback-admin":et.new_report_admin_email("Bug",True,"Sam","Layout issue","Synthetic note about a very long title.",f"{BASE}/settings",BASE).html,
        "18-sign-in":et.login_notification_email("sample.user","sample.user@example.com","29 December, 10:00 UTC","192.0.2.10",BASE).html,
        "19-smtp-test":et.test_email("smtp.example.com",587,"from@example.com","to@example.com",BASE).html,
        "20-birthday-single":birthday_1.html,
        "21-administrator-feedback":report.html,
    }

def run(output):
    output.mkdir(parents=True,exist_ok=True)
    cases=fixtures()
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="msedge")
        for name,markup in cases.items():
            assert "<!DOCTYPE html>" in markup, name
            for width in (320,390,720):
                page=browser.new_page(viewport={"width":width,"height":860})
                page.route("**/*",lambda route: route.abort())
                page.set_content(markup,wait_until="load")
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (name,width,"horizontal overflow")
                assert page.locator("h1").count()==1, (name,width,"missing or duplicate primary heading")
                for a in page.locator("a").all():
                    bounds=a.bounding_box()
                    assert bounds is not None and bounds["x"]>=0 and bounds["x"]+bounds["width"]<=width+1,(name,width,"clipped link",bounds)
                    if "inline-block" in (a.get_attribute("style") or ""):
                        assert bounds["height"]>=44,(name,width,"button hit target",bounds)
                page.locator(".email-outer").screenshot(path=str(output/f"{name}-{width}.png"),animations="disabled")
                if width==390:
                    (output/f"{name}.html").write_text(markup,encoding="utf-8")
                page.close()
        browser.close()
    print(f"Rendered {len(cases)*3} email screenshots; no horizontal overflow, hidden links or undersized buttons.")

if __name__ == "__main__":
    run(Path(sys.argv[1]))
