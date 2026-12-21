"""IMAP polling for Parking Manager. Runs only on the server/host PC."""
from __future__ import annotations
import imaplib
import email
import email.header
import json
import os
import re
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

    def _mailboxes(self, conn, preferred="INBOX"):
        """Return every selectable IMAP folder, including nested folders."""
        names = [preferred or "INBOX", "INBOX"]
        typ, rows = conn.list()
        if typ == "OK":
            for row in rows or []:
                if not row:
                    continue
                line = row.decode("utf-8", errors="replace") if isinstance(row, bytes) else str(row)
                # IMAP LIST ends with the mailbox name, quoted or atom-form.
                match = re.search(r'"((?:[^"\\\\]|\\\\.)*)"$', line)
                if match:
                    name = match.group(1).replace('\\"', '"').replace('\\\\', '\\')
                else:
                    parts = line.rsplit(" ", 1)
                    name = parts[-1].strip('"') if len(parts) == 2 else ""
                if name and not name.startswith("&"):
                    names.append(name)
        result = []
        for name in names:
            if name not in result:
                result.append(name)
        return result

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
            preferred = cfg.get("mailbox", "INBOX")
            self.on_status("Подключение к Mail.ru…")
            conn = imaplib.IMAP4_SSL(host, port, timeout=30)
            try:
                conn.login(address, password)
                mailboxes = self._mailboxes(conn, preferred)
                since = (datetime.now() - timedelta(days=30)).strftime("%d-%b-%Y")
                added = ignored = scanned = parsed = invalid = conflicts = 0
                folder_errors = []
                all_records = self.store.all()
                for mailbox in mailboxes:
                    typ, _ = conn.select(mailbox)
                    if typ != "OK":
                        folder_errors.append(mailbox)
                        continue
                    typ, data = conn.uid("search", None, "SINCE", since)
                    if typ != "OK":
                        folder_errors.append(mailbox)
                        continue
                    for uid in (data[0] or b"").split():
                        scanned += 1
                        uid_text = uid.decode("ascii", errors="ignore")
                        source_uid = mailbox + ":" + uid_text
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
                            company = next((r.get("company") for r in records if r.get("company")), "")
                        if not records:
                            ignored += 1
                            continue
                        parsed += len(records)
                        existing = [x for x in all_records if str(x.get("source_uid", "")) in (uid_text, source_uid)]
                        existing_keys = {(int(x.get("spot", 0) or 0), str(x.get("plate", "")).upper(), str(x.get("from", "")), str(x.get("to", ""))) for x in existing}
                        imported_this_message = 0
                        for record in records:
                            record["id"] = str(uuid.uuid4())
                            record["company"] = record.get("company") or company
                            record["source"] = "email"
                            record["source_uid"] = source_uid
                            record["source_subject"] = subject
                            record["source_sender"] = sender_address
                            record["created_at"] = datetime.now().isoformat(timespec="seconds")
                            try:
                                spot = int(record.get("spot", 0) or 0)
                            except (TypeError, ValueError):
                                spot = 0
                            if not (1 <= spot <= 256) or not record.get("plate"):
                                invalid += 1
                                continue
                            dedupe_key = (spot, str(record.get("plate", "")).upper(), str(record.get("from", "")), str(record.get("to", "")))
                            if dedupe_key in existing_keys:
                                continue
                            overlap = any(
                                int(x.get("spot", 0) or 0) == spot
                                and str(x.get("from", "")) <= str(record.get("to", ""))
                                and str(x.get("to", "")) >= str(record.get("from", ""))
                                and str(x.get("plate", "")).upper() != str(record.get("plate", "")).upper()
                                and not x.get("closed_at")
                                for x in all_records
                            )
                            is_change_notice = record.get("kind") == "Изменение из письма"
                            if overlap:
                                conflicts += 1
                                # Keep explicit change notices visible instead of silently
                                # discarding them; the tile will be marked as a conflict
                                # until the operator resolves the previous booking.
                                if not is_change_notice:
                                    continue
                            short_names = cfg.get("company_short_names", {})
                            record["company_short"] = short_names.get(domain, "") or record.get("company_short", "")
                            self.store.save(record)
                            all_records.append(record)
                            existing_keys.add(dedupe_key)
                            added += 1
                            imported_this_message += 1
                        # Mark only messages that yielded valid rows or were parsed but duplicate/conflicting.
                        if imported_this_message or records:
                            self.store.mark_mail_processed(source_uid, subject, sender_address,
                                "imported" if imported_this_message else "parsed_no_new_rows")
                            conn.uid("store", uid, "+FLAGS", "(\\Seen)")
                self.on_status(f"Почта проверена: папок {len(mailboxes)}, писем {scanned}, разобрано строк {parsed}, добавлено {added}, пропущено {invalid}, конфликтов {conflicts}")
                return {"added": added, "ignored": ignored, "invalid": invalid, "conflicts": conflicts,
                        "scanned": scanned, "parsed": parsed, "folders": len(mailboxes),
                        "folder_errors": folder_errors, "message": "Проверка завершена"}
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
