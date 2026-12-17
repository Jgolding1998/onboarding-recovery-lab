import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

from agent.crm import CRM
from agent.planner import OPS, choose
from agent.runner import Agent
from agent.seeds import CUSTOMERS, seed
from agent.services import Services
from agent.writer import Writer, check_opening, ollama

ROOT = Path(__file__).resolve().parents[1]


class SimulatedCrash(Exception):
    pass


def crash():
    raise SimulatedCrash


class AgentCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.trace = []

    def connect(self):
        self.crm, self.world = CRM(self.folder), Services(self.folder)
        self.addCleanup(self.crm.db.close)
        self.addCleanup(self.world.db.close)

    def start(self, ids=None, customers=None, **options):
        seed(self.folder, ids, customers)
        self.connect()
        self.go(**options)

    def go(self, days=40, **options):
        Agent(self.crm, self.world, log=self.trace.append, **options).run(days)

    def one(self, **fields):
        """Run a single invented customer with the given traits."""
        self.start(customers=[{"id": "T-1", "name": "Test Fern Foods", "reg": "SYN-1", "sector": "food", **fields}])

    def status(self, cid):
        return self.crm.customer(cid)["status"]

    def mail(self, cid):
        return [(m["kind"], m["day"], m["result"], json.loads(m["docs"]))
                for m in self.world.rows("SELECT * FROM outbox WHERE customer=? ORDER BY id", cid)]

    def actions(self, cid, state="done"):
        return [t["action"] for t in self.crm.rows(
            "SELECT action FROM tasks WHERE customer=? AND state=? ORDER BY id", cid, state)]

    def reason(self, cid):
        return self.crm.one("SELECT reason FROM human_queue WHERE customer=? AND state='open'", cid)["reason"]


class JourneyTests(AgentCase):
    def test_happy_path_reaches_active_with_one_personal_email(self):
        self.start(["C-101"])
        self.assertEqual(self.status("C-101"), "active")
        self.assertEqual([m[0] for m in self.mail("C-101")], ["welcome"])
        body = self.world.rows("SELECT body FROM outbox")[0]["body"]
        self.assertIn("Paper Kite Packaging", body)
        self.assertIn("recyclable cartons", body)

    def test_second_run_changes_nothing(self):
        self.start()
        before = list(self.crm.db.iterdump()), list(self.world.db.iterdump())
        self.go()
        self.assertEqual(before, (list(self.crm.db.iterdump()), list(self.world.db.iterdump())))

    def test_bounce_switches_contact_and_expired_document_is_replaced(self):
        self.start(["C-102"])
        self.assertEqual(self.status("C-102"), "active")
        mail = self.mail("C-102")
        self.assertEqual([(m[0], m[2]) for m in mail],
                         [("welcome", "bounced"), ("welcome", "delivered"), ("followup", "delivered")])
        self.assertEqual(mail[2][3], ["food_safety_licence"])
        self.assertIn("expires on", self.world.rows("SELECT body FROM outbox WHERE kind='followup'")[0]["body"])

    def test_document_for_another_company_is_rejected(self):
        self.one(script={"tax_certificate": [[1, 1, "wrong_name"], [2, 1, "ok"]]})
        self.assertEqual(self.status("T-1"), "active")
        self.assertEqual(self.mail("T-1")[1][3], ["tax_certificate"])

    def test_duplicate_is_closed_without_email(self):
        self.start(["C-103"])
        self.assertEqual(self.status("C-103"), "duplicate")
        self.assertEqual(self.mail("C-103"), [])

    def test_duplicate_without_a_contact_is_closed_instead_of_handed_off(self):
        self.start(customers=[CUSTOMERS[0], {**CUSTOMERS[3], "blocked": True}])
        self.assertEqual(self.status("C-103"), "duplicate")

    def test_two_new_records_for_one_company_keep_only_the_first(self):
        self.start(customers=[dict(id=i, name=n, reg=r, sector="food") for i, n, r in
                              (("T-1", "Fern Foods", "SYN-7"), ("T-2", "Fern Food Co", "syn 7"))])
        self.assertEqual([self.status("T-1"), self.status("T-2")], ["active", "duplicate"])

    def test_ambiguous_match_waits_for_a_person_then_continues(self):
        twin = dict(id="T-1", name="Amber Loom Textiles", reg="SYN-5", sector="textiles")
        self.start(customers=[CUSTOMERS[0], twin])
        self.assertIn("possible duplicate of C-001", self.reason("T-1"))
        self.assertEqual(self.mail("T-1"), [])
        self.crm.reopen("T-1", confirm_unique=True)
        self.go()
        self.assertEqual(self.status("T-1"), "active")

    def test_silence_gets_three_spaced_followups_then_a_person(self):
        self.start(["C-104"])
        self.assertEqual(self.status("C-104"), "needs_human")
        days = [date.fromisoformat(m[1]) for m in self.mail("C-104")]
        self.assertEqual([(b - a).days for a, b in zip(days, days[1:])], [3, 3, 3])
        self.assertTrue(all(m[3] == ["bank_reference"] for m in self.mail("C-104")[1:]))
        self.assertIn("bank_reference", self.reason("C-104"))

    def test_unreachable_customer_is_never_emailed_until_a_person_adds_a_contact(self):
        self.start(["C-107"])
        self.assertEqual(self.mail("C-107"), [])
        self.crm.reopen("C-107", email="new@velvetorchardfoods.example")
        self.go()
        self.assertEqual(self.status("C-107"), "active")


class ToolFailureTests(AgentCase):
    def test_registry_outage_makes_the_agent_ask_the_customer(self):
        self.start(["C-105"])
        self.assertEqual(self.status("C-105"), "active")
        self.assertEqual(self.actions("C-105", "failed"), ["enrich_profile"])
        self.assertIn("record_profile", self.actions("C-105"))
        self.assertEqual(set(self.mail("C-105")[1][3]), {"company_registration", "tax_certificate",
                                                        "food_safety_licence", "trade_licence"})

    def test_registry_is_preferred_when_it_works(self):
        self.one(sector=None, registry="food")
        self.assertEqual([m[0] for m in self.mail("T-1")], ["welcome"])
        self.assertIn("enrich_profile", self.actions("T-1"))

    def test_unknown_sector_is_not_guessed(self):
        self.one(sector=None, script={"sector": "space mining"})
        self.assertEqual(self.reason("T-1"), "the sector has no document policy")

    def test_unanswered_profile_question_goes_to_a_person_who_can_answer_it(self):
        self.one(sector=None)
        self.assertIn("profile question", self.reason("T-1"))
        self.crm.reopen("T-1", sector="food")
        self.go()
        self.assertEqual(self.status("T-1"), "active")

    def test_lost_mail_response_does_not_send_twice(self):
        self.start(["C-106"])
        self.assertEqual(len(self.mail("C-106")), 1)
        self.assertEqual(self.crm.one("SELECT attempts FROM tasks WHERE action='send_welcome'")[0], 3)

    def test_one_day_mail_outage_recovers_and_two_days_goes_to_a_person(self):
        for timeouts, expected in ((3, "active"), (6, "needs_human")):
            with self.subTest(timeouts=timeouts), tempfile.TemporaryDirectory() as self.folder:
                self.one(faults=[("mail", timeouts, 0)])
                self.assertEqual(self.status("T-1"), expected)
                self.crm.db.close()
                self.world.db.close()


class RecoveryTests(AgentCase):
    def test_crash_after_every_action_gives_the_same_result(self):
        def outcome():
            status = [tuple(r) for r in self.crm.rows("SELECT id, status FROM customers")]
            return status, [tuple(r) for r in self.world.rows("SELECT key, day, result FROM outbox ORDER BY key")]

        with tempfile.TemporaryDirectory() as self.folder:
            self.start()
            expected = outcome()
            self.crm.db.close()
            self.world.db.close()
        for action in (op.name for op in OPS if not op.waits):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as self.folder:
                with self.assertRaises(SimulatedCrash):
                    self.start(crash_after=action, crash=crash)
                self.crm.db.close()
                self.world.db.close()
                self.connect()
                self.go()
                result = outcome()
                interrupted = self.crm.rows("SELECT action FROM tasks WHERE state='interrupted'")
                self.crm.db.close()
                self.world.db.close()
                self.assertEqual(result, expected)
                self.assertEqual([r["action"] for r in interrupted], [action])

    def test_real_process_exit_and_resume(self):
        command = [sys.executable, "-m", "agent", "run", "--state", self.folder]
        first = subprocess.run(command + ["--crash-after", "send_welcome"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(first.returncode, 70, first.stderr)
        second = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("already sent, not repeated", second.stdout)

    def test_run_can_stop_and_continue_on_a_later_day(self):
        self.start(["C-101"], days=1)
        self.assertEqual(self.status("C-101"), "awaiting_documents")
        self.go()
        self.assertEqual(self.status("C-101"), "active")


class PlannerTests(unittest.TestCase):
    facts = dict(status="onboarding", identity="unique", identity_checked=True, profile="incomplete",
                 enrichable=True, profile_asked="no", profile_reply=False, contact=True, alternate=False, welcomed=False, docs="unknown", asked=True,
                 followups_left=True)

    def test_blocked_tool_changes_the_route(self):
        self.assertEqual(choose(self.facts)[1][0].name, "enrich_profile")
        self.assertEqual(choose(self.facts, {"enrich_profile"})[1][0].name, "ask_profile")

    def test_handoff_only_when_activation_is_unreachable(self):
        self.assertEqual(choose(self.facts)[0], "active")
        self.assertEqual(choose({**self.facts, "contact": False})[0], "needs_human")


class WriterTests(unittest.TestCase):
    customer = dict(name="Test Fern Foods", sector="food", interest="fresh herbs")

    def test_valid_local_draft_is_used(self):
        text = "Welcome aboard, Test Fern Foods. We look forward to helping with fresh herbs."
        writer = Writer(lambda prompt: json.dumps({"opening": text}))
        self.assertEqual(writer.opening(self.customer), text)
        self.assertEqual(writer.source, "local model")

    def test_unsafe_or_broken_drafts_fall_back(self):
        name = self.customer["name"]
        for raw in ("not json", "[]", '{"opening": 5}', json.dumps({"opening": "Hello there, valued customer."}),
                    json.dumps({"opening": f"{name}, your account is approved today."}),
                    json.dumps({"opening": f"{name}, visit https://bad.example now."}),
                    json.dumps({"opening": f"Welcome aboard, {name}.", "status": "active"})):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    check_opening(raw, self.customer)
                writer = Writer(lambda prompt, raw=raw: raw)
                self.assertIn("glad to start working", writer.opening(self.customer))
                self.assertIn("draft failed", writer.source)

    def test_remote_model_server_is_refused(self):
        with self.assertRaises(ValueError):
            ollama("any", "http://models.example:11434")


if __name__ == "__main__":
    unittest.main()
