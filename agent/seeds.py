"""Synthetic customers. Every name is invented and every address uses the reserved .example domain."""
import json
from datetime import date

from .crm import CRM
from .services import Services

START = date(2027, 1, 4)

# script maps a document to [request number, delay in days, quality] reactions.
# An unlisted document arrives in good order one day after the first request.
# faults hold (tool, number of timeouts, whether the request took effect before the timeout).
CUSTOMERS = [
    dict(id="C-001", name="Amber Loom Textiles", reg="SYN-9001", sector="textiles", status="active"),
    dict(id="C-101", name="Paper Kite Packaging", reg="SYN-1101", sector="packaging",
         interest="recyclable cartons for a spring launch", script={"tax_certificate": [[1, 2, "ok"]]}),
    dict(id="C-102", name="Juniper Bowl Foods", reg="SYN-1102", sector="food",
         interest="weekly deliveries to three kitchens", contacts=["orders", "finance"], dead=["orders"],
         script={"food_safety_licence": [[1, 1, "expired"], [2, 1, "ok"]]}),
    dict(id="C-103", name="Amber Loom Textile Co", reg="syn 9001", sector="textiles"),
    dict(id="C-104", name="Quiet Harbour Chemicals", reg="SYN-1104", sector="chemicals", credit=1,
         interest="sixty day credit terms", script={"bank_reference": []}),
    dict(id="C-105", name="Blue Dune Trading", reg="SYN-1105", sector=None, country="AE",
         interest="a first shipment before the holidays", script={"sector": "food"},
         faults=[("registry", 99, 0)]),
    dict(id="C-106", name="Copper Finch Packaging", reg="SYN-1106", sector="packaging",
         faults=[("mail", 1, 0), ("mail", 1, 1)]),
    dict(id="C-107", name="Velvet Orchard Foods", reg="SYN-1107", sector="food", blocked=True),
]


def seed(folder, ids=None, customers=None):
    """Create both databases. Customers that are already active are always included."""
    crm, world = CRM(folder), Services(folder)
    for c in customers or CUSTOMERS:
        status = c.get("status", "new")
        if ids and c["id"] not in ids and status == "new":
            continue
        domain = c.get("domain", c["name"].lower().replace(" ", "") + ".example")
        crm.write("INSERT INTO customers(id,name,registration,domain,sector,country,wants_credit,interest,"
                  "manager,status) VALUES(?,?,?,?,?,?,?,?,?,?)", c["id"], c["name"], c["reg"], domain,
                  c["sector"], c.get("country", "IN"), c.get("credit", 0), c.get("interest"),
                  "The onboarding desk", status)
        for role in c.get("contacts", ["accounts"]):
            contact = crm.write("INSERT INTO contacts(customer,name,email,state) VALUES(?,?,?,?)", c["id"],
                                f"{role} team", f"{role}@{domain}", "do_not_contact" if c.get("blocked") else "ok")
            if crm.customer(c["id"])["contact_id"] is None:
                crm.update(c["id"], contact_id=contact)
        for role in c.get("dead", []):
            world.db.execute("INSERT INTO dead_mailboxes VALUES(?)", (f"{role}@{domain}",))
        for tool, times, lost in c.get("faults", []):
            world.db.execute("INSERT INTO faults VALUES(?,?,?,?)", (c["id"], tool, times, lost))
        if c.get("registry"):
            world.db.execute("INSERT INTO registry VALUES(?,?)", (c["reg"], c["registry"]))
        world.db.execute("INSERT INTO behaviour VALUES(?,?,?)",
                         (c["id"], c["name"], json.dumps(c.get("script", {}))))
    crm.set_today(START)
    crm.db.close()
    world.db.close()
