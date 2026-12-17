"""Observe, plan, act loop with a durable task journal."""
import json
import os
from datetime import date, timedelta

from .planner import OPS, choose
from .policy import MAX_FOLLOWUPS, REPLY_WINDOW_DAYS, SECTORS, document_problem, normalise, required_documents
from .services import ToolTimeout
from .writer import Writer

MAX_ATTEMPTS = 3
MAX_FAILED_DAYS = 2
MAX_STEPS_PER_DAY = 40


class Agent:
    def __init__(self, crm, world, writer=None, log=print, crash_after=None, crash=lambda: os._exit(70)):
        self.crm, self.world = crm, world
        self.writer, self.log = writer or Writer(), log
        self.crash_after, self.crash = crash_after, crash

    # Observation

    def observe(self, cid):
        """Derive planning facts from stored evidence. Nothing is assumed from an earlier plan."""
        crm, c = self.crm, self.crm.customer(cid)
        contact = crm.contact(cid)
        others = crm.one("SELECT 1 FROM contacts WHERE customer=? AND state='ok' AND id IS NOT ?",
                         cid, c["contact_id"])
        outstanding = crm.outstanding(cid)
        question = self.profile_question(cid)
        if not crm.one("SELECT 1 FROM requirements WHERE customer=?", cid):
            docs = "unknown"
        elif not outstanding:
            docs = "accepted"
        else:
            docs = "to_review" if self.unreviewed(cid) else "outstanding"
        return {
            "status": c["status"], "identity": c["identity"], "identity_checked": c["identity"] != "unknown",
            "profile": ("incomplete" if not c["sector"] else
                        "complete" if c["sector"] in SECTORS else "unsupported"),
            "enrichable": bool(c["enrichable"]),
            "profile_asked": ("no" if not question else
                              "yes" if self.due(question) > crm.today else "expired"),
            "profile_reply": self.world.profile_reply(cid) is not None,
            "contact": bool(contact and contact["state"] == "ok"), "alternate": bool(others),
            "welcomed": bool(crm.one("SELECT 1 FROM messages WHERE customer=? AND kind='welcome'", cid)),
            "docs": docs, "asked": all(self.request_is_live(cid, doc) for doc in outstanding),
            "followups_left": crm.followups(cid) - c["followup_base"] < MAX_FOLLOWUPS,
        }

    def profile_question(self, cid):
        return self.crm.one("SELECT * FROM messages WHERE customer=? AND kind='profile' ORDER BY id DESC", cid)

    @staticmethod
    def due(message):
        return date.fromisoformat(message["day"]) + timedelta(days=REPLY_WINDOW_DAYS)

    def unreviewed(self, cid):
        seen = {r["upload"] for r in self.crm.rows("SELECT upload FROM reviews WHERE customer=?", cid)}
        return [u for u in self.world.uploads(cid) if u["id"] not in seen]

    def request_is_live(self, cid, doc):
        """A request is live when it is recent and newer than any rejection of that document."""
        request, review = self.crm.last_request(cid, doc), self.crm.last_review(cid, doc)
        return bool(request and self.due(request) > self.crm.today
                    and (not review or request["id"] > review["after_message"]))

    # Control loop

    def run(self, max_days=40):
        for task in self.crm.rows("SELECT * FROM tasks WHERE state='running'"):
            self.log(f"recovered: {task['customer']} was interrupted during {task['action']}, checking the evidence")
        self.crm.write("UPDATE tasks SET state='interrupted' WHERE state='running'")
        self.crm.db.commit()
        for _ in range(max_days):
            self.world.step(self.crm.today)
            for cid in self.crm.open_customers():
                if self.is_awake(cid):
                    self.work(cid)
            if not self.crm.open_customers():
                break
            self.crm.next_day()

    def is_awake(self, cid):
        wake = self.crm.customer(cid)["wake_at"]
        if not wake or date.fromisoformat(wake) <= self.crm.today or self.unreviewed(cid):
            return True
        facts = self.observe(cid)
        return facts["profile"] == "incomplete" and facts["profile_reply"]

    def work(self, cid):
        """Advance one case until it finishes or has to wait."""
        self.log(f"\n[{self.crm.today}] {cid} {self.crm.customer(cid)['name']}")
        for _ in range(MAX_STEPS_PER_DAY):
            facts = self.observe(cid)
            self.report_surprise(cid, facts)
            failed_today, retired = self.failed_actions(cid)
            goal, path = choose(facts, failed_today | retired)
            if goal == "needs_human" and choose(facts, retired)[0] != goal:
                self.sleep(cid, self.crm.today + timedelta(days=1), "a needed tool is down")
                return
            names = [op.name for op in path]
            if names and names != json.loads(self.crm.customer(cid)["plan"]):
                self.log(f"  plan for {goal}: {' > '.join(names)}")
            if not path:
                self.crm.db.commit()
                return
            op = path[0]
            self.crm.update(cid, plan=json.dumps(names[1:]), expected=json.dumps(op.expects))
            if op.waits:
                self.sleep(cid, self.deadline(cid, op.name), op.name)
                return
            self.execute(cid, op.name, facts)
        self.execute(cid, "hand_off", {**self.observe(cid), "stuck": True})

    def report_surprise(self, cid, facts):
        for key, value in json.loads(self.crm.customer(cid)["expected"]).items():
            if facts[key] != value:
                self.log(f"  surprise: expected {key}={value}, observed {facts[key]}")
        self.crm.update(cid, expected="{}")

    def failed_actions(self, cid):
        """Return actions that failed today and actions that failed on too many days."""
        days = {}
        for row in self.crm.rows("SELECT action, day FROM tasks WHERE customer=? AND state='failed'", cid):
            days.setdefault(row["action"], set()).add(row["day"])
        today = self.crm.today.isoformat()
        return ({a for a, d in days.items() if today in d},
                {a for a, d in days.items() if len(d) >= MAX_FAILED_DAYS})

    def deadline(self, cid, wait):
        if wait == "wait_for_profile":
            return self.due(self.profile_question(cid))
        return min(self.due(self.crm.last_request(cid, doc)) for doc in self.crm.outstanding(cid))

    def sleep(self, cid, until, reason):
        self.crm.update(cid, wake_at=until.isoformat())
        self.crm.db.commit()
        self.log(f"  sleep: {reason}, wake on {until} or on customer activity")

    def execute(self, cid, action, facts):
        """Journal the intent, act, then commit the CRM change and the result together."""
        crm = self.crm
        task = crm.write("INSERT INTO tasks(customer,action,state,day) VALUES(?,?,'running',?)",
                         cid, action, crm.today.isoformat())
        crm.db.commit()
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                detail, state = getattr(self, f"do_{action}")(cid, facts), "done"
                break
            except ToolTimeout as error:
                crm.db.rollback()
                detail, state = str(error), "failed"
                self.log(f"  timeout: {action} attempt {attempt} of {MAX_ATTEMPTS}, {error}")
        if self.crash_after == action:
            self.crash_after = None
            self.log(f"  CRASH: process stopped after {action} acted and before the CRM saved it")
            self.crash()
        crm.write("UPDATE tasks SET state=?, attempts=?, detail=? WHERE id=?", state, attempt, detail, task)
        crm.note(cid, f"{action}: {detail}")
        crm.db.commit()
        self.log(f"  {state}: {action}, {detail}")

    # Actions

    def do_check_identity(self, cid, facts):
        c, verdict, match = self.crm.customer(cid), "unique", None
        for other in self.crm.rows("SELECT * FROM customers WHERE id<>? AND status<>'duplicate' ORDER BY id", cid):
            if normalise(c["registration"]) and normalise(other["registration"]) == normalise(c["registration"]):
                if other["status"] == "active" or other["id"] < cid:
                    verdict, match = "duplicate", other["id"]
                    break
            elif other["domain"] == c["domain"] or normalise(other["name"]) == normalise(c["name"]):
                verdict, match = "ambiguous", other["id"]
        self.crm.update(cid, identity=verdict, duplicate_of=match, status="onboarding")
        return verdict + (f", matches {match}" if match else "")

    def do_enrich_profile(self, cid, facts):
        sector = self.world.lookup_sector(cid, self.crm.customer(cid)["registration"])
        self.crm.update(cid, enrichable=0, **({"sector": sector} if sector else {}))
        return f"registry says {sector}" if sector else "registry has no record"

    def do_record_profile(self, cid, facts):
        sector = normalise(self.world.profile_reply(cid)) or "unknown"
        self.crm.update(cid, sector=sector)
        return f"customer says {sector}"

    def do_select_documents(self, cid, facts):
        docs = required_documents(self.crm.customer(cid))
        for doc, reason in docs.items():
            self.crm.write("INSERT OR IGNORE INTO requirements VALUES(?,?,?)", cid, doc, reason)
        return ", ".join(docs)

    def do_switch_contact(self, cid, facts):
        new = self.crm.one("SELECT * FROM contacts WHERE customer=? AND state='ok' ORDER BY id", cid)
        self.crm.update(cid, contact_id=new["id"])
        return f"now using {new['email']}"

    def do_ask_profile(self, cid, facts):
        return self.send(cid, "profile", 1, self.writer.profile(self.crm.customer(cid), self.crm.contact(cid)), [])

    def do_send_welcome(self, cid, facts):
        reasons = {r["doc"]: r["reason"] for r in self.crm.rows(
            "SELECT * FROM requirements WHERE customer=? ORDER BY rowid", cid)}
        mail = self.writer.welcome(self.crm.customer(cid), self.crm.contact(cid), reasons)
        return self.send(cid, "welcome", 1, mail, list(reasons)) + f" (opening: {self.writer.source})"

    def do_send_followup(self, cid, facts):
        number = self.crm.followups(cid) + 1
        reviews = {doc: self.crm.last_review(cid, doc) for doc in self.crm.outstanding(cid)}
        problems = {doc: review["problem"] if review else None for doc, review in reviews.items()}
        mail = self.writer.followup(self.crm.customer(cid), self.crm.contact(cid), problems, number)
        return self.send(cid, "followup", number, mail, list(problems))

    def send(self, cid, kind, number, mail, docs):
        """Send with a key that stays the same until the CRM has recorded the message."""
        contact = self.crm.contact(cid)
        key = f"{cid}:{kind}:{number}:{contact['id']}"
        result, replay = self.world.send_mail(key, cid, contact["email"], kind, *mail, docs, self.crm.today)
        if result == "bounced":
            self.crm.write("UPDATE contacts SET state='bounced' WHERE id=?", contact["id"])
            return f"{contact['email']} bounced"
        self.crm.write("INSERT INTO messages(key,customer,kind,day,docs) VALUES(?,?,?,?,?)",
                       key, cid, kind, self.crm.today.isoformat(), json.dumps(docs))
        if docs:
            self.crm.update(cid, status="awaiting_documents")
        about = f" about {', '.join(docs)}" if docs else ""
        return f"to {contact['email']}{about}" + (" (already sent, not repeated)" if replay else "")

    def do_review_documents(self, cid, facts):
        c, notes = self.crm.customer(cid), []
        latest = self.crm.one("SELECT COALESCE(MAX(id), 0) FROM messages WHERE customer=?", cid)[0]
        for upload in self.unreviewed(cid):
            problem = document_problem(upload, c, self.crm.today)
            self.crm.write("INSERT INTO reviews VALUES(?,?,?,?,?)", upload["id"], cid, upload["doc"], problem, latest)
            notes.append(f"{upload['doc']} " + (f"rejected because {problem}" if problem else "accepted"))
        return ", ".join(notes)

    def do_activate(self, cid, facts):
        if self.crm.outstanding(cid):
            raise RuntimeError("activation attempted with outstanding documents")
        self.crm.update(cid, status="active")
        return "all requirements are met"

    def do_close_duplicate(self, cid, facts):
        self.crm.update(cid, status="duplicate")
        return f"linked to {self.crm.customer(cid)['duplicate_of']}, no email sent"

    def do_hand_off(self, cid, facts):
        reason = self.explain(cid, facts)
        self.crm.write("INSERT INTO human_queue(customer,reason,state,day) VALUES(?,?,'open',?)",
                       cid, reason, self.crm.today.isoformat())
        self.crm.update(cid, status="needs_human")
        return reason

    def explain(self, cid, facts):
        """Say which missing fact removed every route to activation."""
        retired = self.failed_actions(cid)[1]
        if facts.get("stuck"):
            return "the daily step limit was reached"
        if facts["identity"] == "ambiguous":
            return f"possible duplicate of {self.crm.customer(cid)['duplicate_of']}, a person must decide"
        if facts["profile"] == "unsupported":
            return "the sector has no document policy"
        if not facts["contact"] and not facts["alternate"]:
            return "no contact may be emailed"
        if facts["docs"] == "outstanding" and not facts["followups_left"]:
            return f"no valid reply after {MAX_FOLLOWUPS} follow ups, missing {', '.join(self.crm.outstanding(cid))}"
        if retired:
            return f"tool kept failing for {', '.join(sorted(retired))}"
        return "the customer did not answer the profile question"


assert all(op.waits or hasattr(Agent, f"do_{op.name}") for op in OPS)
