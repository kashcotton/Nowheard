from __future__ import annotations

import html
import logging
import os
import queue
import re
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr

import hosted

log = logging.getLogger("nowheard.mail")

_waiting: queue.Queue = queue.Queue(maxsize=500)
_lock = threading.Lock()
_thread: threading.Thread | None = None
TRIES = 4
_last: dict[str, float] = {"sent": 0.0, "failed": 0.0}


def _setting(name: str, default: str = "") -> str:
    return os.getenv(f"NOWHEARD_SMTP_{name}", "").strip() or default


def ready() -> bool:
    return bool(_setting("HOST") and _setting("FROM") and hosted.address())


def state() -> dict[str, object]:
    return {"ready": ready(), "waiting": _waiting.unfinished_tasks, "sent": int(_last["sent"]), "failed": int(_last["failed"]), "failing": _last["failed"] > _last["sent"]}


def clean(address: str) -> str:
    address = (address or "").strip()
    if len(address) > 254 or not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}", address):
        raise ValueError("Enter a valid email address.")
    return address


def build(to: str, subject: str, lines: list[str], button: str = "", link: str = "") -> EmailMessage:
    name, sender = parseaddr(_setting("FROM"))
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((name or "Nowheard", sender))
    msg["To"] = to
    msg["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2] or "nowheard")
    msg["Auto-Submitted"] = "auto-generated"
    msg.set_content("\n\n".join([lines[0], *([link] if link else []), *lines[1:], "Nowheard"]) + "\n")
    say = "".join(f'<p style="margin:0 0 16px">{html.escape(x)}</p>' for x in lines[:1])
    rest = "".join(f'<p style="margin:0 0 12px;font-size:14px;color:#6e6e73">{html.escape(x)}</p>' for x in lines[1:])
    press = (
        f'<p style="margin:24px 0"><a href="{html.escape(link)}" style="display:inline-block;background:#F33809;color:#fff;text-decoration:none;'
        f'font-weight:600;padding:12px 24px;border-radius:12px">{html.escape(button)}</a></p>'
        if link else ""
    )
    msg.add_alternative(
        '<!DOCTYPE html><html><body style="margin:0;padding:32px 16px;background:#f2f2f7;font:16px/1.5 -apple-system,Helvetica,Arial,sans-serif;color:#1c1c1e">'
        '<div style="max-width:480px;margin:0 auto;background:#fff;border-radius:16px;padding:32px">'
        f'<h1 style="margin:0 0 16px;font-size:24px">{html.escape(subject)}</h1>{say}{press}{rest}</div></body></html>',
        subtype="html",
    )
    return msg


def deliver(msg: EmailMessage) -> None:
    host, port, how = _setting("HOST"), int(_setting("PORT", "587")), _setting("SECURITY", "").lower()
    safe = ssl.create_default_context()
    if how == "tls" or (not how and port == 465):
        box = smtplib.SMTP_SSL(host, port, timeout=20, context=safe)
    else:
        box = smtplib.SMTP(host, port, timeout=20)
    with box:
        if how != "none" and not isinstance(box, smtplib.SMTP_SSL):
            box.starttls(context=safe)
        if _setting("USER"):
            box.login(_setting("USER"), _setting("PASSWORD"))
        box.send_message(msg)


def send(to: str, subject: str, lines: list[str], button: str = "", link: str = "") -> None:
    global _thread
    with _lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_work, daemon=True, name="mail")
            _thread.start()
    try:
        _waiting.put_nowait(build(to, subject, lines, button, link))
    except queue.Full:
        log.error("Too many emails are waiting. One was dropped.")


def _work() -> None:
    while True:
        msg = _waiting.get()
        for turn in range(TRIES):
            try:
                deliver(msg)
                _last["sent"] = time.time()
                break
            except smtplib.SMTPRecipientsRefused:
                log.warning("An email address was refused.")
                break
            except Exception as exc:
                _last["failed"] = time.time()
                log.warning("Couldn't send an email (try %d of %d): %s", turn + 1, TRIES, type(exc).__name__)
                if turn + 1 < TRIES:
                    time.sleep(5 * 4**turn)
        _waiting.task_done()


def wait() -> None:
    _waiting.join()
