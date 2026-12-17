"""Simulated outside world: mail, business registry, upload portal and customer behaviour.

It has its own database, so a crash can leave it ahead of the CRM exactly as a real service would.
"""
import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE outbox(id INTEGER PRIMARY KEY, key TEXT UNIQUE, customer TEXT, recipient TEXT, kind TEXT,
  subject TEXT, body TEXT, docs TEXT, day TEXT, result TEXT);
CREATE TABLE uploads(id TEXT PRIMARY KEY, customer TEXT, doc TEXT, holder TEXT, expires TEXT);
CREATE TABLE replies(customer TEXT PRIMARY KEY, sector TEXT);
CREATE TABLE dead_mailboxes(email TEXT PRIMARY KEY);
CREATE TABLE registry(registration TEXT PRIMARY KEY, sector TEXT);
CREATE TABLE faults(customer TEXT, tool TEXT, remaining INTEGER, lost_response INTEGER);
CREATE TABLE behaviour(customer TEXT PRIMARY KEY, name TEXT, script TEXT);
"""


class ToolTimeout(Exception):
    """The caller cannot know whether the request took effect."""


class Services:
    def __init__(self, folder):
        path = Path(folder) / "services.db"
        fresh = not path.exists()
        self.db = sqlite3.connect(path, isolation_level=None)  # every write commits at once
        self.db.row_factory = sqlite3.Row
        if fresh:
            self.db.executescript(SCHEMA)

    def rows(self, sql, *args):
        return self.db.execute(sql, args).fetchall()

    def _fault(self, customer, tool, lost_response):
        hit = self.db.execute(
            "UPDATE faults SET remaining=remaining-1 WHERE customer=? AND tool=? AND remaining>0 "
            "AND lost_response=?", (customer, tool, int(lost_response))).rowcount
        if hit:
            raise ToolTimeout(f"{tool} timed out")

    def send_mail(self, key, customer, recipient, kind, subject, body, docs, day):
        """Store at most one message per key. A repeated key returns the first result."""
        self._fault(customer, "mail", False)
        dead = self.rows("SELECT 1 FROM dead_mailboxes WHERE email=?", recipient)
        added = self.db.execute(
            "INSERT OR IGNORE INTO outbox(key,customer,recipient,kind,subject,body,docs,day,result) "
            "VALUES(?,?,?,?,?,?,?,?,?)", (key, customer, recipient, kind, subject, body, json.dumps(docs),
                                          day.isoformat(), "bounced" if dead else "delivered")).rowcount
        self._fault(customer, "mail", True)
        return self.rows("SELECT result FROM outbox WHERE key=?", key)[0]["result"], not added

    def lookup_sector(self, customer, registration):
        self._fault(customer, "registry", False)
        found = self.rows("SELECT sector FROM registry WHERE registration=?", registration)
        return found[0]["sector"] if found else None

    def uploads(self, customer):
        return self.rows("SELECT * FROM uploads WHERE customer=? ORDER BY rowid", customer)

    def profile_reply(self, customer):
        found = self.rows("SELECT sector FROM replies WHERE customer=?", customer)
        return found[0]["sector"] if found else None

    def step(self, today):
        """Let synthetic customers react to mail that was really delivered to them."""
        for person in self.rows("SELECT * FROM behaviour"):
            script = json.loads(person["script"])
            asked = {}
            for mail in self.rows("SELECT * FROM outbox WHERE customer=? AND result='delivered' ORDER BY id",
                                  person["customer"]):
                sent = date.fromisoformat(mail["day"])
                if mail["kind"] == "profile" and script.get("sector") and sent + timedelta(days=1) <= today:
                    self.db.execute("INSERT OR IGNORE INTO replies VALUES(?,?)",
                                    (person["customer"], script["sector"]))
                for doc in json.loads(mail["docs"]):
                    asked[doc] = asked.get(doc, 0) + 1
                    for number, delay, quality in script.get(doc, [[1, 1, "ok"]]):
                        if number == asked[doc] and sent + timedelta(days=delay) <= today:
                            self._upload(person, doc, number, quality, sent)

    def _upload(self, person, doc, number, quality, sent):
        holder = "Unrelated Trading" if quality == "wrong_name" else person["name"]
        expires = sent + timedelta(days=-10 if quality == "expired" else 365)
        self.db.execute("INSERT OR IGNORE INTO uploads VALUES(?,?,?,?,?)",
                        (f"{person['customer']}:{doc}:{number}", person["customer"], doc, holder,
                         expires.isoformat()))
