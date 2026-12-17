"""Simulated CRM. It owns customer records, case state, the task journal and the clock."""
import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE customers(
  id TEXT PRIMARY KEY, name TEXT, registration TEXT, domain TEXT, sector TEXT, country TEXT,
  wants_credit INTEGER, interest TEXT, manager TEXT, status TEXT DEFAULT 'new',
  identity TEXT DEFAULT 'unknown', duplicate_of TEXT, enrichable INTEGER DEFAULT 1,
  contact_id INTEGER, followup_base INTEGER DEFAULT 0, wake_at TEXT,
  plan TEXT DEFAULT '[]', expected TEXT DEFAULT '{}');
CREATE TABLE contacts(id INTEGER PRIMARY KEY, customer TEXT, name TEXT, email TEXT,
  state TEXT DEFAULT 'ok');
CREATE TABLE requirements(customer TEXT, doc TEXT, reason TEXT, PRIMARY KEY(customer, doc));
CREATE TABLE messages(id INTEGER PRIMARY KEY, key TEXT UNIQUE, customer TEXT, kind TEXT,
  day TEXT, docs TEXT);
CREATE TABLE reviews(upload TEXT PRIMARY KEY, customer TEXT, doc TEXT, problem TEXT,
  after_message INTEGER);
CREATE TABLE tasks(id INTEGER PRIMARY KEY, customer TEXT, action TEXT, state TEXT,
  attempts INTEGER DEFAULT 0, day TEXT, detail TEXT);
CREATE TABLE human_queue(id INTEGER PRIMARY KEY, customer TEXT, reason TEXT, state TEXT, day TEXT);
CREATE TABLE history(id INTEGER PRIMARY KEY, customer TEXT, day TEXT, note TEXT);
"""


class CRM:
    def __init__(self, folder):
        path = Path(folder) / "crm.db"
        fresh = not path.exists()
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        if fresh:
            self.db.executescript(SCHEMA)

    def rows(self, sql, *args):
        return self.db.execute(sql, args).fetchall()

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def write(self, sql, *args):
        """Write inside the open transaction. The caller decides when to commit."""
        return self.db.execute(sql, args).lastrowid

    @property
    def today(self):
        return date.fromisoformat(self.one("SELECT value FROM meta WHERE key='today'")[0])

    def set_today(self, day):
        self.write("INSERT OR REPLACE INTO meta VALUES('today', ?)", day.isoformat())
        self.db.commit()

    def next_day(self):
        self.set_today(self.today + timedelta(days=1))

    def customer(self, cid):
        row = self.one("SELECT * FROM customers WHERE id=?", cid)
        if row is None:
            raise KeyError(f"unknown customer {cid}")
        return row

    def update(self, cid, **fields):
        names = ", ".join(f"{name}=?" for name in fields)
        self.write(f"UPDATE customers SET {names} WHERE id=?", *fields.values(), cid)

    def note(self, cid, text):
        self.write("INSERT INTO history(customer, day, note) VALUES(?,?,?)", cid, self.today.isoformat(), text)

    def open_customers(self):
        return [r["id"] for r in self.rows(
            "SELECT id FROM customers WHERE status IN ('new','onboarding','awaiting_documents') ORDER BY id")]

    def contact(self, cid):
        return self.one("SELECT * FROM contacts WHERE id=?", self.customer(cid)["contact_id"])

    def followups(self, cid):
        return self.one("SELECT COUNT(*) FROM messages WHERE customer=? AND kind='followup'", cid)[0]

    def outstanding(self, cid):
        """Required documents with no accepted review."""
        return [r["doc"] for r in self.rows(
            "SELECT doc FROM requirements q WHERE customer=? AND NOT EXISTS (SELECT 1 FROM reviews v "
            "WHERE v.customer=q.customer AND v.doc=q.doc AND v.problem IS NULL) ORDER BY rowid", cid)]

    def last_review(self, cid, doc):
        return self.one("SELECT * FROM reviews WHERE customer=? AND doc=? ORDER BY rowid DESC", cid, doc)

    def last_request(self, cid, doc):
        for row in self.rows("SELECT * FROM messages WHERE customer=? ORDER BY id DESC", cid):
            if doc in json.loads(row["docs"]):
                return row
        return None

    def reopen(self, cid, email=None, sector=None, confirm_unique=False):
        """Apply a human decision and give the case back to the agent."""
        row = self.customer(cid)
        if row["status"] != "needs_human":
            raise ValueError(f"{cid} is {row['status']} and is not waiting for a human")
        if email:
            new = self.write("INSERT INTO contacts(customer,name,email) VALUES(?,?,?)", cid, "there", email)
            self.update(cid, contact_id=new)
        if sector:
            self.update(cid, sector=sector)
        if confirm_unique:
            self.update(cid, identity="unique", duplicate_of=None)
        self.update(cid, status="onboarding", followup_base=self.followups(cid), wake_at=None, expected="{}")
        self.write("UPDATE tasks SET state='superseded' WHERE customer=? AND state='failed'", cid)
        self.write("UPDATE human_queue SET state='resolved' WHERE customer=?", cid)
        self.note(cid, "reopened by a human")
        self.db.commit()
