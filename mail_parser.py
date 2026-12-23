"""Mail.ru IMAP request parsing helpers for Parking Manager.

Supports:
1) weekly HTML tables: parking-space rows, date columns, person/car data in cells;
2) individual plain-text requests with vehicle make, plate and explicit floor/space.

This module deliberately parses messages only; the application must review/commit
records and mark the IMAP message processed only after a successful database write.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from html.parser import HTMLParser
from email.message import Message
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from typing import Any

MONTHS = {
    "янв": 1, "фев": 2, "мар": 3, "апр": 4, "мая": 5, "май": 5,
    "июн": 6, "июл": 7, "авг": 8, "сен": 9, "окт": 10, "ноя": 11, "дек": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
PLATE_RE = re.compile(r"(?<![А-ЯЁA-Z0-9])[АВЕКМНОРСТУХABEKMHOPCTYX]{1}\s*\d{3}\s*[АВЕКМНОРСТУХABEKMHOPCTYX]{2}\s*\d{2,3}(?!\d)", re.I)


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").replace("\xa0", " ")).strip(" \t\r\n·•")


class _Tables(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self.table = None
        self.row = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "table":
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("td", "th") and self.cell is not None:
            self.row.append(_clean(" ".join(self.cell)))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if any(self.row):
                self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            if self.table:
                self.tables.append(self.table)
            self.table = None


def message_bodies(msg: Message) -> tuple[str, str]:
    plain, html = [], []
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        if part.get_content_disposition() == "attachment":
            continue
        typ = part.get_content_type()
        if typ not in ("text/plain", "text/html"):
            continue
        try:
            raw = part.get_payload(decode=True)
            charset = part.get_content_charset() or "utf-8"
            value = raw.decode(charset, errors="replace") if raw else str(part.get_payload())
        except Exception:
            value = str(part.get_payload())
        (html if typ == "text/html" else plain).append(value)
    return "\n".join(plain), "\n".join(html)


def _date_from_header(text: str, year: int) -> date | None:
    s = _clean(text).lower().replace(".", " ")
    m = re.search(r"(\d{1,2})\s+([a-zа-яё]{3,})", s)
    if not m:
        m = re.search(r"(\d{1,2})\s*[./-]\s*(\d{1,2})", s)
        if m:
            try:
                return date(year, int(m.group(2)), int(m.group(1)))
            except ValueError:
                return None
        return None
    month = next((v for k, v in MONTHS.items() if m.group(2).startswith(k)), None)
    try:
        return date(year, month, int(m.group(1))) if month else None
    except ValueError:
        return None


def _year_hint(subject: str, plain: str, html: str, received: str = "") -> int:
    text = " ".join((subject, plain[:1200], html[:1200], received))
    years = re.findall(r"\b(20\d{2})\b", text)
    if years:
        return int(years[0])
    try:
        return parsedate_to_datetime(received).year
    except Exception:
        return date.today().year


def _company_from_text(text: str) -> str:
    # Common signature forms used by corporate parking requests.
    m = re.search(r"(?im)^\s*(?:АО|ООО|ПАО)\s*[«\"]?([^\n]+)", text)
    if m:
        return _clean(m.group(0))
    m = re.search(r"(?im)^\s*(Рекитт\s+Бенкизер)(?:,|$)", text)
    return _clean(m.group(1)) if m else ""


def _vehicle_fields(cell: str) -> dict[str, str]:
    cell = _clean(cell)
    plate_match = PLATE_RE.search(cell.upper())
    plate = re.sub(r"\s+", "", plate_match.group(0)).upper() if plate_match else ""
    without_plate = PLATE_RE.sub(" ", cell)
    car_match = re.search(r"\b(BMW|БМВ|SKODA|ШКОДА|HYUNDAI|ХЕНДАЙ|HONDA|ХОНДА|RENAULT|РЕНО|KIA|КИА|HAVAL|ХАВАЛ|TOYOTA|ТОЙОТА|VOLKSWAGEN|VW|MERCEDES|МЕРСЕДЕС)\b(?:\s+[A-ZА-ЯЁ0-9-]+){0,2}", without_plate, re.I)
    car = _clean(car_match.group(0)) if car_match else ""
    person = without_plate
    if car_match:
        person = _clean(person[:car_match.start()] + " " + person[car_match.end():])
    person = re.sub(r"\b(а/м|автомобиль|марка автомобиля|гос\.? номер)\b", " ", person, flags=re.I)
    return {"person": _clean(person), "plate": plate, "car": car}


def parse_individual(subject: str, plain: str, html: str = "", received: str = "") -> list[dict[str, Any]]:
    text = re.sub(r"<[^>]+>", " ", html) if html else plain
    text = _clean(re.sub(r"&nbsp;|&#160;", " ", text, flags=re.I))
    year = _year_hint(subject, plain, html, received)

    # Change notices from Reckitt: one parking place can be booked on several
    # non-consecutive dates, e.g. "месту № 242 на 22.12.2026, 24.12.2026, 25.12.2026".
    change_match = re.search(
        r"изменени[ея].*?парковочн(?:ому месту|ое место)\s*№?\s*(\d{1,3})\s+на\s+(.+?)(?:[.]\s*Парковочное место|$)",
        text, re.I
    )
    if change_match:
        spot = int(change_match.group(1))
        if not 1 <= spot <= 256:
            return []
        date_tokens = re.findall(r"(?<!\d)(\d{1,2})[.]\s*(\d{1,2})[.]\s*(20\d{2})(?!\d)", change_match.group(2))
        dates = []
        for day, month, date_year in date_tokens:
            try:
                parsed = date(int(date_year), int(month), int(day))
                if parsed not in dates:
                    dates.append(parsed)
            except ValueError:
                continue
        if not dates:
            return []
        occupant_match = re.search(
            r"Парковочное место\s+займ[её]т\s+(.+?)(?:,\s*машина\s*:|$)",
            text, re.I
        )
        person = _clean(occupant_match.group(1)) if occupant_match else ""
        plate_match = PLATE_RE.search(text.upper())
        if not plate_match:
            return []
        plate = re.sub(r"\s+", "", plate_match.group(0)).upper()
        vehicle_tail = text[plate_match.end():]
        vehicle_tail = re.split(r"[.!?\\n]", vehicle_tail, maxsplit=1)[0]
        car = _clean(vehicle_tail)
        if car.lower().startswith("хэндэ"):
            car = "Hyundai " + car[len("хэндэ"):].strip()
        elif car.lower().startswith("хендай"):
            car = "Hyundai " + car[len("хендай"):].strip()
        company = _company_from_text(text)
        return [
            {"spot": spot, "from": day.isoformat(), "to": day.isoformat(),
             "person": person, "company": company, "plate": plate,
             "car": car, "kind": "Изменение из письма"}
            for day in dates
        ]
    # Guest passes from OKB and similar senders list several separate
    # arrival dates and use the label "Марка и номер машины".
    if re.search(r"Дата\\s+заезда", text, re.I) or re.search(r"Марка\\s+и\\s+номер\\s+машины", text, re.I):
        date_tokens = re.findall(r"(?<!\\d)(\\d{1,2})[.]\\s*(\\d{1,2})[.]\\s*(20\\d{2})(?!\\d)", text)
        dates = []
        for day, month, date_year in date_tokens:
            try:
                parsed = date(int(date_year), int(month), int(day))
                if parsed not in dates:
                    dates.append(parsed)
            except ValueError:
                continue
        spot_match = re.search(r"Парковочное\\s+место\\s*:\\s*№?\\s*(\\d{1,3})", text, re.I)
        plate_match = PLATE_RE.search(text.upper())
        if not dates or not spot_match or not plate_match:
            return []
        spot = int(spot_match.group(1))
        if not 1 <= spot <= 256:
            return []
        plate = re.sub(r"\\s+", "", plate_match.group(0)).upper()
        car_match = re.search(
            r"Марка\\s+и\\s+номер\\s+машины\\s*(.+?)(?=" + r"[А-ЯЁA-Z]\\s*\\d{3}\\s*[А-ЯЁA-Z]{2}\\s*\\d{2,3})",
            text, re.I
        )
        car = _clean(car_match.group(1)) if car_match else ""
        person_match = re.search(r"С\\s+уважением,?\\s*(.+?)(?=Секретарь|Должность|Тел\\.|$)", text, re.I)
        person = _clean(person_match.group(1)) if person_match else ""
        company = "АО ОКБ" if re.search(r"АО\\s+ОКБ", subject, re.I) else _company_from_text(text)
        return [
            {"spot": spot, "from": day.isoformat(), "to": day.isoformat(),
             "person": person, "company": company, "plate": plate,
             "car": car, "kind": "Индивидуальная из письма"}
            for day in dates
        ]
    # Дата заявки должна быть явно указана в письме. Дата получения письма
    # не является датой парковки: иначе старые письма массово попадали бы на сегодня.
    date_text = subject + " " + text
    date_matches = list(re.finditer(r"(?<!\d)(\d{1,2})[.]\s*(\d{1,2})[.]\s*(20\d{2})(?!\d)", date_text))
    parsed_dates = []
    for match in date_matches:
        try:
            parsed_dates.append(date(int(match.group(3)), int(match.group(2)), int(match.group(1))))
        except ValueError:
            continue
    if not parsed_dates:
        return []
    start = parsed_dates[0]
    end = start
    if len(parsed_dates) >= 2:
        between = date_text[date_matches[0].end():date_matches[1].start()].lower()
        if re.search(r"(?:\\bпо\\b|\\bдо\\b|[—–-])", between) or re.search(r"с\\s*$", date_text[:date_matches[0].start()].lower()):
            end = parsed_dates[1]
    if end < start:
        start, end = end, start
    floor_match = re.search(r"(-1|-2)\s*этаж", text, re.I)
    spot_match = re.search(r"место\s*(?:№|#)?\s*(\d{1,3})", text, re.I)
    if not spot_match:
        spot_match = re.search(r"парковочное место\s*№?\s*(\d{1,3})", text, re.I)
    if not spot_match:
        return []
    spot = int(spot_match.group(1))
    if not 1 <= spot <= 256:
        return []
    if floor_match and ((spot <= 111 and floor_match.group(1) != "-1") or (spot >= 112 and floor_match.group(1) != "-2")):
        return []
    plate_match = PLATE_RE.search(text.upper())
    if not plate_match:
        return []
    plate = re.sub(r"\s+", "", plate_match.group(0)).upper()
    make = ""
    make_match = re.search(r"Марка автомобиля\s*:\s*(.+?)(?:Гос\.?\s*номер|$)", text, re.I)
    if make_match:
        make = _clean(make_match.group(1))
    person_match = re.search(r"С уважением,\s*(.+?)(?:Административный ассистент|$)", text, re.I)
    sender_name = _clean(person_match.group(1)) if person_match else ""
    company_match = re.search(r"(?:АО|ООО|ПАО)\s*[«\"]?([^\n,]+)", text, re.I)
    company = _clean(company_match.group(0)) if company_match else ""
    return [{"spot": spot, "from": start.isoformat(), "to": end.isoformat(),
             "person": sender_name, "company": company, "plate": plate,
             "car": make, "kind": "Индивидуальная из письма"}]


def parse_weekly_table(subject: str, plain: str, html: str, received: str = "") -> list[dict[str, Any]]:
    parser = _Tables()
    if html:
        try:
            parser.feed(html)
        except Exception:
            pass
    if not parser.tables:
        return []
    year = _year_hint(subject, plain, html, received)
    company = _company_from_text(plain + "\n" + re.sub(r"<[^>]+>", " ", html))
    out = []
    for table in parser.tables:
        if not table:
            continue
        header = table[0]
        date_cols = {}
        for idx, label in enumerate(header):
            parsed = _date_from_header(label, year)
            if parsed:
                date_cols[idx] = parsed
        if not date_cols:
            # Fallback for merged headers such as "7 декабря".
            continue
        for row in table[1:]:
            if len(row) < 3:
                continue
            spot_match = re.search(r"\b(\d{1,3})\b", row[0])
            if not spot_match:
                continue
            spot = int(spot_match.group(1))
            if not 1 <= spot <= 256:
                continue
            for col, day in date_cols.items():
                if col >= len(row) or not _clean(row[col]):
                    continue
                fields = _vehicle_fields(row[col])
                # Keep the original cell if the parser cannot confidently split it.
                if not fields["person"] and not fields["plate"]:
                    continue
                out.append({"spot": spot, "from": day.isoformat(), "to": day.isoformat(),
                            **fields, "company": company, "kind": "Табличная из письма"})
    return out



def _decode_mime_header(value: str) -> str:
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:
        return value or ""

def parse_message(msg: Message) -> list[dict[str, Any]]:
    subject = _clean(_decode_mime_header(str(msg.get("Subject", ""))))
    received = str(msg.get("Date", ""))
    plain, html = message_bodies(msg)
    weekly = parse_weekly_table(subject, plain, html, received)
    if weekly:
        return weekly
    return parse_individual(subject, plain, html, received)
