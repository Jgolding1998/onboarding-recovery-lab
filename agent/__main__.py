"""Command line entry point."""
import argparse
import json
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path

from .crm import CRM
from .planner import OPS
from .policy import SECTORS
from .runner import Agent
from .seeds import CUSTOMERS, seed
from .services import Services
from .writer import Writer, ollama

ROOT = Path(__file__).resolve().parents[1]
DEMOS = {"happy": ["C-101"], "exceptions": [c["id"] for c in CUSTOMERS if c["id"] > "C-101"]}


def show_status(crm):
    print("\nCUSTOMER STATUS")
    for c in crm.rows("SELECT * FROM customers ORDER BY id"):
        count = {r["state"]: r["n"] for r in crm.rows(
            "SELECT state, COUNT(*) n FROM tasks WHERE customer=? GROUP BY state", c["id"])}
        print(f"{c['id']}  {c['name']:<25}{c['status']:<20}done={count.get('done', 0)} "
              f"pending={len(json.loads(c['plan']))} failed={count.get('failed', 0)}")
    for item in crm.rows("SELECT * FROM human_queue WHERE state='open' ORDER BY id"):
        print(f"HUMAN  {item['customer']}: {item['reason']}")


def show_outbox(world, bodies=False):
    print("\nSIMULATED OUTBOX")
    for m in world.rows("SELECT * FROM outbox ORDER BY id"):
        print(f"{m['day']}  {m['result']:<10}{m['kind']:<9}{m['recipient']}")
        if bodies:
            print(f"Subject: {m['subject']}\n\n{m['body']}\n{'=' * 60}")


def demo(name):
    """Run a scenario on throwaway state."""
    with tempfile.TemporaryDirectory() as folder:
        seed(folder, DEMOS.get(name, ["C-101"]))
        if name == "recovery":
            command = [sys.executable, "-m", "agent", "run", "--state", folder]
            first = subprocess.run(command + ["--crash-after", "send_welcome"], cwd=ROOT)
            print(f"\nFirst process exit code {first.returncode}. A new process resumes the same state.\n", flush=True)
            subprocess.run(command, check=True, cwd=ROOT)
        crm, world = CRM(folder), Services(folder)
        if name != "recovery":
            Agent(crm, world).run()
            show_status(crm)
        show_outbox(world, bodies=name == "happy")
        crm.db.close()
        world.db.close()


def main():
    parser = argparse.ArgumentParser(prog="python -m agent", description="Offline customer onboarding agent")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="run a scenario on throwaway state").add_argument(
        "name", choices=["happy", "exceptions", "recovery"])
    run, status, outbox, reopen = (commands.add_parser(name, help=text) for name, text in (
        ("run", "run or resume the agent"), ("status", "show customers and the human queue"),
        ("outbox", "show every simulated email"), ("reopen", "return a handed off case to the agent")))
    for sub in (run, status, outbox, reopen):
        sub.add_argument("--state", default=".state", help="folder that holds the two databases")
    run.add_argument("--days", type=int, default=40, help="simulated days to run")
    run.add_argument("--crash-after", choices=[op.name for op in OPS if not op.waits],
                     help="stop the process after this action and before the CRM commit")
    run.add_argument("--local-model", metavar="NAME", help="draft openings with a model served by local Ollama")
    reopen.add_argument("customer")
    reopen.add_argument("--email", help="add and use a new contact")
    reopen.add_argument("--sector", choices=sorted(SECTORS))
    reopen.add_argument("--confirm-unique", action="store_true", help="state that this is not a duplicate")
    args = parser.parse_args()
    if args.command == "demo":
        return demo(args.name)
    folder = Path(args.state)
    if not (folder / "crm.db").exists():
        if args.command != "run":
            parser.error("no state found, use the run command first")
        folder.mkdir(parents=True, exist_ok=True)
        seed(folder)
    crm, world = CRM(folder), Services(folder)
    if args.command == "run":
        writer = Writer(ollama(args.local_model)) if args.local_model else None
        Agent(crm, world, writer, partial(print, flush=True), args.crash_after).run(args.days)
        show_status(crm)
    elif args.command == "status":
        show_status(crm)
    elif args.command == "outbox":
        show_outbox(world, bodies=True)
    else:
        try:
            crm.reopen(args.customer, args.email, args.sector, args.confirm_unique)
        except (KeyError, ValueError) as error:
            parser.error(error.args[0])
        print(f"{args.customer} reopened")


if __name__ == "__main__":
    main()
