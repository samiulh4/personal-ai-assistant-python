"""Read Google Chrome, Microsoft Edge and Mozilla Firefox browsing history and save it to SQLite."""

import os
from contextlib import closing
import shutil
import sqlite3
import tempfile
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DB_NAME = "browser_history.db"

_CHROME_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)
_UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    visit_date  TEXT    NOT NULL,   -- local day, YYYY-MM-DD
    browser     TEXT    NOT NULL,
    profile     TEXT    NOT NULL,
    url         TEXT    NOT NULL,
    title       TEXT,
    visit_count INTEGER,            -- visits on that day
    last_visit  TEXT,               -- ISO time of the last visit that day
    saved_at    TEXT    NOT NULL,
    UNIQUE (visit_date, browser, profile, url)
);
CREATE INDEX IF NOT EXISTS idx_history_date ON history (visit_date);
"""


def _to_date(day):
    """None -> today; accepts a date, datetime or 'YYYY-MM-DD' string."""
    if day is None:
        return date.today()
    if isinstance(day, datetime):
        return day.date()
    if isinstance(day, date):
        return day
    return date.fromisoformat(str(day))


def _day_bounds(day):
    """Local midnight .. next local midnight, as UTC datetimes."""
    start = datetime.combine(day, time.min).astimezone()
    end = datetime.combine(day + timedelta(days=1), time.min).astimezone()
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def _micros_since(epoch, dt):
    return (dt - epoch) // timedelta(microseconds=1)


class BrowserHistory:
    """Access Chrome / Edge / Firefox history and store it in <data_dir>/browser_history.db.

    `day` (a date, datetime or 'YYYY-MM-DD' string) is the day every method works on;
    leave it as None to use today's date.
    """

    def __init__(self, day=None, data_dir=DATA_DIR, db_name=DB_NAME):
        self.day = _to_date(day)
        self.data_dir = Path(data_dir)
        self.db_path = self.data_dir / db_name

    # ---------- locating databases ----------
    @staticmethod
    def _chromium_history_paths(*parts):
        local = os.environ.get("LOCALAPPDATA", "")
        base = Path(local).joinpath(*parts, "User Data")
        if not base.is_dir():
            return []
        # "Default" plus any "Profile N" folders
        return [p / "History" for p in sorted(base.iterdir())
                if (p.name == "Default" or p.name.startswith("Profile ")) and (p / "History").is_file()]

    @staticmethod
    def _firefox_history_paths():
        roaming = os.environ.get("APPDATA", "")
        base = Path(roaming) / "Mozilla" / "Firefox" / "Profiles"
        if not base.is_dir():
            return []
        return [p / "places.sqlite" for p in sorted(base.iterdir()) if (p / "places.sqlite").is_file()]

    # ---------- reading browser databases ----------
    @staticmethod
    def _query_copy(db_path, sql, params):
        """Copy the DB (the browser keeps it locked) and run a query on the copy."""
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "history.db"
            shutil.copy2(db_path, copy)
            for suffix in ("-wal", "-shm"):  # include uncommitted WAL data
                side = Path(str(db_path) + suffix)
                if side.is_file():
                    shutil.copy2(side, str(copy) + suffix)
            conn = sqlite3.connect(copy)
            try:
                return conn.execute(sql, params).fetchall()
            finally:
                conn.close()

    def _read(self, browser, paths, sql, params, to_datetime):
        entries = []
        for path in paths:
            profile = path.parent.name
            try:
                rows = self._query_copy(path, sql, params)
            except (sqlite3.Error, OSError):
                continue
            for url, title, count, ts in rows:
                entries.append(self._entry(browser, profile, url, title, count, to_datetime(ts) if ts else None))
        return entries

    @staticmethod
    def _chrome_time(ts):
        return _CHROME_EPOCH + timedelta(microseconds=ts)

    @staticmethod
    def _firefox_time(ts):
        return _UNIX_EPOCH + timedelta(microseconds=ts)

    def _chromium_day(self, browser, paths, limit):
        start, end = _day_bounds(self.day)
        sql = ("SELECT u.url, u.title, COUNT(*), MAX(v.visit_time) FROM visits v "
               "JOIN urls u ON u.id = v.url WHERE v.visit_time >= ? AND v.visit_time < ? "
               "GROUP BY u.id ORDER BY MAX(v.visit_time) DESC LIMIT ?")
        params = (_micros_since(_CHROME_EPOCH, start), _micros_since(_CHROME_EPOCH, end), limit)
        return self._sorted(self._read(browser, paths, sql, params, self._chrome_time), limit)

    def get_chrome_history(self, limit=1000):
        """Pages visited in Chrome on self.day."""
        return self._chromium_day("chrome", self._chromium_history_paths("Google", "Chrome"), limit)

    def get_edge_history(self, limit=1000):
        """Pages visited in Edge on self.day."""
        return self._chromium_day("edge", self._chromium_history_paths("Microsoft", "Edge"), limit)

    def get_firefox_history(self, limit=1000):
        """Pages visited in Firefox on self.day."""
        start, end = _day_bounds(self.day)
        sql = ("SELECT p.url, p.title, COUNT(*), MAX(v.visit_date) FROM moz_historyvisits v "
               "JOIN moz_places p ON p.id = v.place_id WHERE v.visit_date >= ? AND v.visit_date < ? "
               "GROUP BY p.id ORDER BY MAX(v.visit_date) DESC LIMIT ?")
        params = (_micros_since(_UNIX_EPOCH, start), _micros_since(_UNIX_EPOCH, end), limit)
        return self._sorted(self._read("firefox", self._firefox_history_paths(), sql, params, self._firefox_time), limit)

    def get_all_history(self, limit=1000):
        """Chrome + Edge + Firefox history for self.day."""
        return self._sorted(self.get_chrome_history(limit) + self.get_edge_history(limit)
                            + self.get_firefox_history(limit), limit)

    # ---------- most visited (all time) ----------
    def _all_time(self, pool):
        chromium_sql = ("SELECT url, title, visit_count, last_visit_time FROM urls "
                        "ORDER BY last_visit_time DESC LIMIT ?")
        firefox_sql = ("SELECT url, title, visit_count, last_visit_date FROM moz_places "
                       "WHERE last_visit_date IS NOT NULL ORDER BY last_visit_date DESC LIMIT ?")
        return (self._read("chrome", self._chromium_history_paths("Google", "Chrome"), chromium_sql, (pool,), self._chrome_time)
                + self._read("edge", self._chromium_history_paths("Microsoft", "Edge"), chromium_sql, (pool,), self._chrome_time)
                + self._read("firefox", self._firefox_history_paths(), firefox_sql, (pool,), self._firefox_time))

    def most_visited(self, limit=10, pool=5000):
        """Top pages by visit count (same URL merged across browsers/profiles)."""
        pages = {}
        for e in self._all_time(pool):
            p = pages.setdefault(e["url"], {"url": e["url"], "title": e["title"],
                                            "visit_count": 0, "last_visit": e["last_visit"]})
            p["visit_count"] += e["visit_count"] or 0
        return sorted(pages.values(), key=lambda p: p["visit_count"], reverse=True)[:limit]

    def most_visited_sites(self, limit=10, pool=5000):
        """Top websites (by domain) with total visits."""
        sites = {}
        for e in self._all_time(pool):
            domain = (urlparse(e["url"]).hostname or "").removeprefix("www.")
            if domain:
                sites[domain] = sites.get(domain, 0) + (e["visit_count"] or 0)
        ranked = sorted(sites.items(), key=lambda kv: kv[1], reverse=True)[:limit]
        return [{"site": d, "visit_count": c} for d, c in ranked]

    # ---------- SQLite storage ----------
    def _connect(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.executescript(_SCHEMA)
        return conn

    def save(self, limit=1000):
        """Fetch history for self.day from all browsers and upsert it into SQLite.

        Re-running for the same day updates existing rows instead of duplicating them.
        Returns the number of rows written.
        """
        entries = self.get_all_history(limit)
        saved_at = datetime.now(timezone.utc).isoformat()
        rows = [(self.day.isoformat(), e["browser"], e["profile"], e["url"], e["title"],
                 e["visit_count"], e["last_visit"], saved_at) for e in entries]
        with closing(self._connect()) as conn, conn:
            conn.executemany(
                "INSERT INTO history (visit_date, browser, profile, url, title, visit_count, last_visit, saved_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (visit_date, browser, profile, url) DO UPDATE SET "
                "title = excluded.title, visit_count = excluded.visit_count, "
                "last_visit = excluded.last_visit, saved_at = excluded.saved_at",
                rows)
        return len(rows)

    def load(self, browser=None, limit=1000):
        """Read saved history for self.day from SQLite, newest first."""
        sql = ("SELECT browser, profile, url, title, visit_count, last_visit FROM history "
               "WHERE visit_date = ?")
        params = [self.day.isoformat()]
        if browser:
            sql += " AND browser = ?"
            params.append(browser)
        sql += " ORDER BY last_visit DESC LIMIT ?"
        params.append(limit)
        with closing(self._connect()) as conn:
            return [dict(r) for r in conn.execute(sql, params)]

    # ---------- helpers ----------
    @staticmethod
    def _entry(browser, profile, url, title, count, visited):
        return {
            "browser": browser,
            "profile": profile,
            "url": url,
            "title": title or "",
            "visit_count": count,
            "last_visit": visited.astimezone().isoformat() if visited else None,
        }

    @staticmethod
    def _sorted(entries, limit):
        entries.sort(key=lambda e: e["last_visit"] or "", reverse=True)
        return entries[:limit]


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # titles may hold non-Latin text
    target = sys.argv[1] if len(sys.argv) > 1 else None  # optional YYYY-MM-DD
    service = BrowserHistory(target)
    count = service.save()
    print(f"Saved {count} entries for {service.day} to {service.db_path}")
    for row in service.load(limit=10):
        print(f"- [{row['browser']}] {(row['title'] or row['url'])[:70]} ({row['visit_count']} visits)")
