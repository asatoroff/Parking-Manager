"""IMAP polling for Parking Manager. Runs only on the server/host PC."""
from __future__ import annotations
import imaplib
import email
import email.header
import json
import os
import threading
import uuid
from datetime import datetime, timedelta
from email.utils import parseaddr

import keyring
from mail_parser import parse_message


def configure_mail_keyring():
    """Use Windows Credential Manager explicitly in packaged and source builds."""
    if os.name == "nt":
        from keyring.backends.Windows import WinVaultKeyring
        keyring.set_keyring(WinVaultKeyring())
    return keyring.get_keyring()


SERVICE_NAME = "ParkingManager.Mail.ru"


def decode_header(value):
    parts = email.header.decode_header(value or "")
    return "".join((b.decode(enc or "utf-8", errors="replace") if isinstance(b, bytes) else b) for b, enc in parts)


class MailReceiver:
    def __init__(self, store, config_path, on_status=None):
        self.store = store
        self.config_path = config_path
        self.on_status = on_status or (lambda text: None)
        self.lock = threading.Lock()

    def _config(self):
        try:
            with open(self.config_path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def check(self):
        if not self.lock.acquire(blocking=False):
            return {"added": 0, "message": "Проверка уже выполняется"}
        try:
            cfg = self._config()
            address = cfg.get("mail_address", "").strip()
            configure_mail_keyring()
            password = keyring.get_password(SERVICE_NAME, address) if address else None
            if not address or not password:
                return {"added": 0, "message": "Почта не настроена"}
            host = cfg.get("imap_host", "imap.mail.ru")
            port = int(cfg.get("imap_port", 993))
            mailbox = cfg.get("mailbox", "INBOX")
            self.on_status("Подключение к Mail.ru…")
            conn = imaplib.IMAP4_SSL(host, port, timeout=20)
            try:
                conn.login(address, password)
                typ, _ = conn.select(mailbox)
                if typ != "OK":
                    raise RuntimeError("Не удалось открыть папку " + mailbox)
                backfill_done = self.store.get_meta("mail_backfill_30d_done") if hasattr(self.store, "get_meta") else "1"
                # При первом подключении почты импортируем историю за последние 30 дней.
                # В дальнейшем выполняем короткую ежедневную проверку.
                since = (datetime.now() - timedelta(days=30)).strftime("%d-%b-%Y") if not backfill_done else datetime.now().strftime("%d-%b-%Y")
                typ, data = conn.uid("search", None, "SINCE", since)
                if typ != "OK":
                    raise RuntimeError("Не удалось получить список писем")
                added = 0
                ignored = 0
                for uid in (data[0] or b"").split():
                    uid_text = uid.decode("ascii", errors="ignore")
                    processed_before = self.store.mail_processed(uid_text)
                    typ, fetched = conn.uid("fetch", uid, "(RFC822)")
                    if typ != "OK" or not fetched or not isinstance(fetched[0], tuple):
                        continue
                    msg = email.message_from_bytes(fetched[0][1])
                    subject = decode_header(msg.get("Subject", ""))
                    records = parse_message(msg)
                    sender_name, sender_address = parseaddr(decode_header(msg.get("From", "")))
                    domain = sender_address.rsplit("@", 1)[-1].lower() if "@" in sender_address else ""
                    company_map = cfg.get("company_domains", {})
                    company = company_map.get(domain, "")
                    if not company:
                        # The parser can obtain the organisation from the signature.
                        company = next((r.get("company") for r in records if r.get("company")), "")
                    if not records:
                        ignored += 1
                        continue
                    imported_this_message = 0
                    existing = [x for x in self.store.all() if str(x.get("source_uid", "")) == uid_text]
                    existing_keys = {(int(x.get("spot", 0) or 0), str(x.get("plate", "")).upper(), str(x.get("from", "")), str(x.get("to", ""))) for x in existing}
                    for record in records:
                        record["id"] = str(uuid.uuid4())
                        record["company"] = record.get("company") or company
                        record["source"] = "email"
                        record["source_uid"] = uid_text
                        record["source_subject"] = subject
                        record["source_sender"] = sender_address
                        record["created_at"] = datetime.now().isoformat(timespec="seconds")
                        # Do not silently create incomplete or impossible records.
                        spot = int(record.get("spot", 0))
                        if not (1 <= spot <= 111 or 112 <= spot <= 256):
                            continue
                        if not record.get("plate"):
                            continue
                        dedupe_key = (spot, str(record.get("plate", "")).upper(), str(record.get("from", "")), str(record.get("to", "")))
                        if dedupe_key in existing_keys:
                            continue
                        # Do not silently import a second overlapping vehicle reservation for the same spot.
                        overlaps_existing = any(
                            int(x.get('spot', 0) or 0) == spot
                            and str(x.get('from', '')) <= str(record.get('to', ''))
                            and str(x.get('to', '')) >= str(record.get('from', ''))
                            and str(x.get('plate', '')).upper() != str(record.get('plate', '')).upper()
                            and not x.get('closed_at')
                            for x in self.store.all()
                        )
                        if overlaps_existing:
                            ignored += 1
                            continue
                        short_names = cfg.get('company_short_names', {})
                        record['company_short'] = short_names.get(domain, '') or record.get('company_short', '')
                        self.store.save(record)
                        existing_keys.add(dedupe_key)
                        added += 1
                        imported_this_message += 1
                    self.store.mark_mail_processed(uid_text, subject, sender_address, "imported" if imported_this_message or processed_before else "no_valid_rows")
                    conn.uid("store", uid, "+FLAGS", "(\\Seen)")
                if not backfill_done and hasattr(self.store, "set_meta"):
                    self.store.set_meta("mail_backfill_30d_done", "1")
                self.on_status(f"Почта проверена · добавлено заявок: {added}")
                return {"added": added, "ignored": ignored, "message": "Проверка завершена", "backfill": not bool(backfill_done)}
            finally:
                try:
                    conn.logout()
                except Exception:
                    pass
        except Exception as exc:
            self.on_status("Ошибка почты: " + str(exc))
            return {"added": 0, "error": str(exc), "message": "Ошибка подключения"}
        finally:
            self.lock.release()
