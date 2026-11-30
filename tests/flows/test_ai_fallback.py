"""While the AI is unavailable nothing fails: the email's own text is still read, the files wait, and they are read
once the AI answers again."""

import pytest
import requests

from app.shared import pipeline
from app.shared.core import store
from app.shared.documents import ai, extract
from fakes import CONFIRMATION, connection, doc, email, make_booker, odoo, row

BOOKING = "b2b.ocr.booking"
SUBJECT = "Booking No: AB123456"


class Answer:
    def __init__(self, status, text=""):
        self.status_code, self.text = status, text


@pytest.fixture
def setup(db, tmp_path):
    store.set_setting(db, "openai_api_key", "sk-test")
    store.set_setting(db, "max_retries", "1")
    return odoo(), connection(db)


def down(monkeypatch):
    calls = []

    def read(raw, reading, settings):
        calls.append(1)
        raise ai.AiUnavailable("OpenAI error (429)")
    monkeypatch.setattr(extract, "read_file", read)
    return calls


def target(db, message_id):
    return dict(db.execute("SELECT * FROM message_target WHERE message_id = ?", (message_id,)).fetchone())


@pytest.mark.parametrize("status", [401, 403, 429, 502, 503, 504])
def test_an_unavailable_ai_is_told_apart_from_a_bad_answer(monkeypatch, status):
    monkeypatch.setattr(ai, "_post", lambda payload, headers: Answer(status))
    with pytest.raises(ai.AiUnavailable):
        ai.extract("k", "m", "p", "t", {})


@pytest.mark.parametrize("status", [400, 500])
def test_an_error_that_may_be_this_file_s_still_counts(monkeypatch, status):
    monkeypatch.setattr(ai, "_post", lambda payload, headers: Answer(status))
    with pytest.raises(ai.AiError) as caught:
        ai.extract("k", "m", "p", "t", {})
    assert not isinstance(caught.value, ai.AiUnavailable)


def test_no_connection_to_openai_is_unavailable(monkeypatch):
    def post(payload, headers):
        raise requests.ConnectionError("no DNS")
    monkeypatch.setattr(ai, "_post", post)
    with pytest.raises(ai.AiUnavailable):
        ai.extract("k", "m", "p", "t", {})


def test_no_credit_is_not_waited_for(monkeypatch):
    monkeypatch.setattr(requests, "post", lambda *a, **k: Answer(429, '{"type": "insufficient_quota"}'))
    waits = []
    ai._post({}, {}, sleep=waits.append)
    assert not waits


@pytest.mark.parametrize("parallel", ["1", "3"])
def test_the_email_is_read_by_rules_and_its_file_waits(db, tmp_path, monkeypatch, setup, parallel):
    fake, cid = setup
    store.set_setting(db, "ai_parallel", parallel)
    monkeypatch.setattr("app.shared.documents.text.file_text", lambda raw, pages: "x")
    message_id = email(db, tmp_path, subject=SUBJECT)
    fake.add(BOOKING, booking_number="AB123456", company_id=1)
    db.execute("UPDATE message SET body_html = '<p>MBL: HLCU123456789</p>' WHERE id = ?", (message_id,))
    db.commit()
    calls = down(monkeypatch)

    pipeline.process(db, fake, cid)
    pipeline.process(db, fake, cid)

    saved = target(db, message_id)
    assert saved["state"] == "new" and not saved["attempts"]
    assert saved["note"].startswith("Waiting: the AI is unavailable") and "429" in saved["note"]
    assert row(db, "message", message_id)["note"] == saved["note"]
    assert db.execute("SELECT COUNT(*) FROM file_target").fetchone()[0] == 0
    [booking] = fake.rows(BOOKING).values()
    assert booking["master_bl"] == "HLCU123456789"
    assert len(calls) == 2  # one try per pass


def test_the_file_is_read_once_the_ai_answers_again(db, tmp_path, monkeypatch, setup):
    fake, cid = setup
    message_id = email(db, tmp_path, subject=SUBJECT)
    down(monkeypatch)
    pipeline.process(db, fake, cid)
    monkeypatch.setattr(extract, "read_file", lambda raw, reading, settings: ("booking_confirmation", CONFIRMATION))

    pipeline.process(db, fake, cid)

    assert target(db, message_id)["state"] == "done" and not target(db, message_id)["note"]
    assert row(db, "message", message_id)["state"] == "done"
    [booking] = fake.rows(BOOKING).values()
    assert booking["vessel"] == "EVER GIVEN"
    assert not fake.rows("b2b.ocr.booking.conflict")


def test_a_file_the_ai_cannot_read_does_not_stop_the_email_being_read(db, tmp_path, monkeypatch, setup):
    fake, cid = setup
    store.set_setting(db, "max_retries", "2")
    message_id = email(db, tmp_path, subject=SUBJECT)
    fake.add(BOOKING, booking_number="AB123456", company_id=1)
    db.execute("UPDATE message SET body_html = '<p>MBL: HLCU123456789</p>' WHERE id = ?", (message_id,))
    db.commit()

    def read(raw, reading, settings):
        raise ai.AiError("OpenAI returned an unreadable answer")
    monkeypatch.setattr(extract, "read_file", read)

    pipeline.process(db, fake, cid)

    saved = target(db, message_id)
    assert saved["state"] == "new" and saved["attempts"] == 1 and "unreadable" in saved["note"]
    [booking] = fake.rows(BOOKING).values()
    assert booking["master_bl"] == "HLCU123456789"


def test_the_document_wins_over_what_its_own_email_said_during_the_outage(db, tmp_path, monkeypatch, setup):
    fake, cid = setup
    message_id = email(db, tmp_path, subject=SUBJECT)
    fake.add(BOOKING, booking_number="AB123456", company_id=1)
    db.execute("UPDATE message SET body_html = '<p>MBL: HLCU999999999</p>' WHERE id = ?", (message_id,))
    db.commit()
    down(monkeypatch)
    pipeline.process(db, fake, cid)
    assert next(iter(fake.rows(BOOKING).values()))["master_bl"] == "HLCU999999999"
    monkeypatch.setattr(extract, "read_file", lambda raw, reading, settings: ("booking_confirmation", CONFIRMATION))

    pipeline.process(db, fake, cid)

    [booking] = fake.rows(BOOKING).values()
    assert booking["master_bl"] == "HLCU123456789"
    assert not fake.rows("b2b.ocr.booking.conflict")


def test_one_outage_does_not_stop_newer_emails_text_being_read(db, tmp_path, monkeypatch, setup):
    fake, cid = setup
    store.set_setting(db, "documents_per_run", "1")
    first = email(db, tmp_path, subject="Booking No: AB111111", received="2026-10-01 08:00:00")
    second = email(db, tmp_path, subject="Booking No: AB222222", received="2026-10-02 08:00:00")
    down(monkeypatch)

    pipeline.process(db, fake, cid)
    db.execute("UPDATE message_target SET processed_at = '2026-10-03 00:00:00'")
    db.commit()
    pipeline.process(db, fake, cid)

    tried = {r[0] for r in db.execute("SELECT message_id FROM message_target")}
    assert tried == {first, second}


def test_an_uploaded_invoice_stays_to_read_without_a_second_try(db, monkeypatch):
    from app.scraped_bills.uploads import read_uploads
    from app.shared.ai_fallback import AiFallback

    class Odoo:
        written = []

        def search_read(self, model, domain, fields=None, **kwargs):
            if model == "ir.attachment":
                return [{"name": "a.pdf", "datas": "JVBERg=="}]
            return [{"id": n, "name": f"u{n}", "source": "", "company_id": [1, "x"]} for n in (1, 2)]

        def write(self, *args):
            self.written.append(args)

    class Run:
        odoo, settings, ai = Odoo(), {}, AiFallback()
    calls = down(monkeypatch)
    read_uploads(Run(), 10)
    assert len(calls) == 1 and not Run.odoo.written


def held_from_email(db, tmp_path, monkeypatch, fake, cid, body, **reading):
    """An outage pass over an email stating ``body``, then the AI answers with ``reading``."""
    message_id = email(db, tmp_path, subject=SUBJECT)
    booking_id = fake.add(BOOKING, booking_number="AB123456", company_id=1)
    db.execute("UPDATE message SET body_html = ? WHERE id = ?", (f"<p>{body}</p>", message_id))
    db.commit()
    down(monkeypatch)
    pipeline.process(db, fake, cid)
    during = dict(fake.rows(BOOKING)[booking_id])
    monkeypatch.setattr(extract, "read_file", lambda raw, rules, settings: ("booking_confirmation", reading))
    pipeline.process(db, fake, cid)
    return during, fake.rows(BOOKING)[booking_id], message_id


def test_a_look_alike_misreading_does_not_replace_the_email_s_bill_number(db, tmp_path, monkeypatch, setup):
    fake, cid = setup
    during, booking, _ = held_from_email(db, tmp_path, monkeypatch, fake, cid, "MBL: HLCUBKK2609ATNK5",
                                         **dict(CONFIRMATION, master_bl="HLCUBKK26O9ATNK5"))

    assert during["master_bl"] == "HLCUBKK2609ATNK5"

    assert booking["master_bl"] == "HLCUBKK2609ATNK5"


@pytest.mark.parametrize("kind, etd", [("commercial_invoice", "2026-10-20"), ("packing_list", "2026-10-20"),
                                       ("booking_confirmation", "2026-11-10")])
def test_an_email_date_is_kept_over_a_factory_paper_or_a_swapped_reading(kind, etd):
    fake = odoo()
    held = "2026-10-11"
    booking_id = fake.add(BOOKING, booking_number="AB123456", company_id=1, etd=held, etd_source=f"Email: {SUBJECT}",
                          purchase_order_id=False)
    booking = {name: False for name in ("forwarder_id", "factory_id", "master_bl", "house_bl", "eta",
                                        "freight_currency_id", "port_of_loading")}
    fake.rows(BOOKING)[booking_id].update(booking)

    make_booker(fake, newest=False).consolidate(booking_id, doc(kind, subject=SUBJECT, etd=etd))

    assert fake.rows(BOOKING)[booking_id]["etd"] == held


def test_a_request_too_large_for_the_account_counts_against_its_file(monkeypatch):
    waits = []
    monkeypatch.setattr(requests, "post",
                        lambda *a, **k: Answer(429, '{"message": "Request too large for gpt on tokens per min"}'))
    ai._post({}, {}, sleep=waits.append)
    with pytest.raises(ai.AiError) as caught:
        ai.extract("k", "m", "p", "t", {})
    assert not waits and not isinstance(caught.value, ai.AiUnavailable)


def test_the_email_s_containers_wait_while_its_files_are_unread(db, tmp_path, monkeypatch, setup):
    fake, cid = setup
    three = ["HLBU1234560", "HLBU1234576", "HLBU1234581"]
    monkeypatch.setattr("app.freight_booking.rules.booker.valid_container_number", lambda number: True)
    during, _, message_id = held_from_email(db, tmp_path, monkeypatch, fake, cid, f"Container {three[0]}",
                                            **dict(CONFIRMATION, containers=three))

    assert during["booking_number"] == "AB123456"
    assert sorted(c["container_no"] for c in fake.rows("b2b.ocr.booking.container").values()) == three
    assert not fake.rows("b2b.ocr.booking.container.change")
    assert target(db, message_id)["email_done"] == 1


def test_a_container_only_the_email_names_is_not_lost(db, tmp_path, monkeypatch, setup):
    fake, cid = setup
    monkeypatch.setattr("app.freight_booking.rules.booker.valid_container_number", lambda number: True)
    held_from_email(db, tmp_path, monkeypatch, fake, cid, "Container HLBU1234560", **CONFIRMATION)

    [line] = fake.rows("b2b.ocr.booking.container").values()
    assert line["container_no"] == "HLBU1234560"
