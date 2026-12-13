"""Read dated results, keeping leading zeros and draw dates in WIB."""
from datetime import date, timedelta
from html.parser import HTMLParser
import re
import urllib.request

SLUGS = dict(SYDNEY="sdy", HONGKONG="hk", SGP="sgp")
SLUGS.update({f"TTM {h}": f"toto-macau-{h % 24:02}" for h in (13,16,19,22,23,24)})
MARKETS = [*SLUGS, "CAMBODIA", "CHINA", "TAIWAN", "PCSO", "BULLSEYE"]
MONTHS = "jan feb mar apr mei jun jul agu sep okt nov des".split()
MACAU = ["TTM 24", "TTM 13", "TTM 16", "TTM 19", "TTM 22", "TTM 23"]


class Table(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.row = []
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        if tag in ("td", "th"):
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.row.append("".join(self.cell).strip())
            self.cell = None
        if tag == "tr" and self.row:
            self.rows.append(self.row)


def parse(html, kind, market, today):
    table = Table()
    table.feed(html)
    results = {}
    for row in table.rows:
        if len(row) < 3:
            continue
        try:
            if kind == "invested":
                match = re.search(r"\b(\d{1,2})/(\d{1,2})\b", row[0])
                if not match:
                    continue
                day, month = map(int, match.groups())
                year = today.year - int(today.month == 1 and month == 12)
                when = date(year, month, day)
                digits = [x for x in row[1:] if re.fullmatch("[0-9]", x)]
                if len(digits) < 4:
                    continue
                raw = "".join(digits[:4])
            else:
                match = re.fullmatch(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", row[0])
                if not match:
                    continue
                day, month, year = match.groups()
                when = date(int(year), MONTHS.index(month.lower()[:3])+1, int(day))
                raw = row[2 + MACAU.index(market)] if kind == "macau" else row[2]
        except (ValueError, IndexError):
            continue
        size = {"CHINA": 6, "BULLSEYE": 6, "TAIWAN": 8}.get(market, 4)
        if (0 <= (today-when).days <= 35 and len(raw) == size
                and raw.isascii() and raw.isdigit()):
            results.setdefault(when.isoformat(), raw[-4:])
    return results


def endpoints(name):
    base = "https://angkanetofficial.com/data-pengeluaran/"
    if name == "BULLSEYE":
        return [("angkanet", base+"nz-bullseye/")]
    if name in ("TAIWAN", "CAMBODIA", "CHINA"):
        return [("itotodata", f"https://itotodata.com/keluaran-toto-{name.lower()}/")]
    if name == "PCSO":
        return [("pcso", "https://itotodata.com/keluaran-toto-pcso/")]
    slug = SLUGS[name]
    urls = [("invested", "https://investeddata.com/data/"+slug),
            ("angkanet", base+slug+"/")]
    if name in MACAU:
        urls.append(("macau", "https://itotodata.com/data-toto-macau/"))
    return urls


def fetch(name, today, required):
    found = {}
    for kind, url in endpoints(name):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "TeleBotResults/1.0"})
            with urllib.request.urlopen(req, timeout=7) as response:
                html = response.read(4000000).decode("utf-8", "replace")
            rows = parse(html, kind, name, today)
        except Exception as exc:
            print(name, kind, type(exc).__name__)
            continue
        for key, value in rows.items():
            found.setdefault(key, value)
        if required and set(required) <= found.keys():
            break
    return found
