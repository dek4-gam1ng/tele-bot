"""One BBFS per draw, with explicit sampling and scoring rules."""
from collections import Counter
from datetime import timedelta
import secrets

DIGITS = "0123456789"
VERSION = "hybrid-four-v2"


def draw_date(name, day):
    return day + timedelta(days=int(name == "TTM 24"))


def previous_dates(name, day, is_off):
    dates = []
    while len(dates) < 4:
        day -= timedelta(days=1)
        if not is_off(name, day.weekday()):
            dates.append(draw_date(name, day).isoformat())
    return dates


def generate(results, rng=None):
    if len(results) != 4 or any(len(s) != 4 or not s.isascii() or not s.isdigit() for s in results):
        raise ValueError("Expected four 4D results, newest first")
    rng = rng or secrets.SystemRandom()
    counts = Counter("".join(results))
    days = Counter(d for row in results for d in set(row))
    digits = list(DIGITS)
    rng.shuffle(digits)
    missing = [d for d in digits if not counts[d]][:2]
    seen = [d for d in digits if counts[d]]
    consecutive = [d for d in seen if d in results[0] and d in results[1]]
    repeated = [d for d in seen if days[d] >= 2]
    candidates = consecutive or repeated or seen
    # Prefer a digit not doubled in the latest result.
    repeat = min(candidates, key=lambda d: results[0].count(d) > 1)
    rare = sorted((d for d in seen if d != repeat),
                  key=lambda d: (counts[d], next(i for i,r in enumerate(results) if d in r)))
    picks = missing + rare[:min(3, 4-len(missing))]
    while len(picks) < 4:
        pool = [d for d in seen if d not in picks and d != repeat] or seen
        picks.append(max(pool, key=counts.get))
    picks.append(repeat)
    # On revisions, check digit multiplicity and both ascending and descending 2D pairs.
    rng.shuffle(picks)
    return "".join(picks)


def score(bbfs, result, four_pairs=False):
    matched = sum((Counter(bbfs) & Counter(result[-3:])).values())
    if not four_pairs:
        pairs = [bbfs[:2], bbfs[1:3], bbfs[3:]]
        return {"matched": matched, "3d": matched == 3, "2d": result[-2:] in pairs}

    hits = {
        "depan": result[:2] == bbfs[:2],
        "tengah": result[1:3] in (bbfs[1:3], bbfs[2:4]),
        "belakang": result[-2:] == bbfs[3:5],
    }
    return {"matched": matched, "3d": matched == 3, "2d": any(hits.values()), "2d_positions": hits}
