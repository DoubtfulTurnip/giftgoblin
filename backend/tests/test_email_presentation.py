from html.parser import HTMLParser

from app.core import email_templates as et
from app.services.email_digest import grouped_mail

BASE = "https://gifts.example.com"


class VisibleText(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.parts = []
        self.feed(markup)

    def handle_data(self, data):
        self.parts.append(data)

    @property
    def text(self):
        return " ".join(self.parts)


def test_admin_pause_digest_compacts_items_and_shared_reason():
    entries = [et.price_watch_paused_admin_email("Sam", name, "The store is blocking us",
                "The store did not let GiftGoblin read the page.", 7, 1, 3, i, BASE)
               for i, name in enumerate(("Desk lamp", "Kettle"), 1)]
    result = grouped_mail("Sam", "Your shopping updates", entries, BASE, audiences=["admin", "admin"])
    visible = VisibleText(result.html).text
    assert result.subject == "GiftGoblin: 2 price watches paused"
    assert visible.count("Desk lamp") == 1 and visible.count("Kettle") == 1
    assert visible.count("The store is blocking us") == 1
    assert visible.count("The store did not let GiftGoblin read the page.") == 1
    assert f"{BASE}/admin" not in visible
    assert result.html.count(f'href="{BASE}/admin"') == 1
    assert result.text.count(f"{BASE}/admin") == 1
    assert "Open Admin panel" in visible
    assert "7 failed checks" in visible


def test_mixed_digest_uses_audience_not_body_to_route_actions():
    admin = et.price_watch_paused_admin_email("Sam", "Lamp", "The store is blocking us", "No response.", 7, 2, 3, 1, BASE)
    watcher = et.price_watch_warning_email("Sam", "Kettle", "The store is blocking us", "No response.", 3, 4, 3, 2, BASE)
    result = grouped_mail("Sam","Your shopping updates",[admin,watcher],BASE,audiences=["admin","watcher"])
    assert "Administration" in result.html and "Your price watches" in result.html
    assert f'href="{BASE}/wishlists/3?item=2"' in result.html
    assert result.html.count(f'href="{BASE}/admin"') == 1
    no_admin = grouped_mail("Sam", "Your shopping updates", [watcher], BASE, audiences=["watcher"])
    assert f'href="{BASE}/admin"' not in no_admin.html


def test_digest_preserves_unrecognised_notice_as_escaped_plain_text():
    email = et.Email("A <script> notice", "<script>important</script>\nhttps://external.example/token", "")
    result = grouped_mail("Sam", "Updates", [email], BASE)
    assert "&lt;script&gt;important&lt;/script&gt;" in result.html
    assert "external.example/token" in result.text
    assert 'href="https://external.example/token"' not in result.html


def test_birthday_digest_turns_known_wishlist_url_into_label():
    email=et.birthday_email("Alex",7,[(3,"Birthday list")],BASE)
    result=grouped_mail("Sam","Upcoming birthdays",[email],BASE)
    assert f'href="{BASE}/wishlists/3"' in result.html
    assert f"{BASE}/wishlists/3" not in VisibleText(result.html).text
    assert "Alex" in result.text and "Birthday list" in result.text
    assert "— GiftGoblin" not in VisibleText(result.html).text
    assert "Happy gifting!" not in VisibleText(result.html).text


def test_shared_email_shell_is_mobile_first_and_has_presentation_roles():
    e=et.simple_email("Subject","Heading",["Intro"],BASE,"Open",BASE)
    assert 'role="presentation"' in e.html
    assert 'width="100%"' in e.html
    assert 'max-width:600px' in e.html
    assert 'color-scheme' in e.html


def test_safe_http_links_reject_unsafe_schemes_and_credentials():
    for url in ("javascript:alert(1)", "https://user:pass@example.com", "https://example.com/\\bad", "https://example.com/\nunsafe"):
        assert "href=" not in et.link("Open", url)
        assert not et.button("Open", url)
