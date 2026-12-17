"""Business rules, kept apart from planning so they can be reviewed on their own."""
import re
from datetime import date, timedelta

HOME_COUNTRY = "IN"
SECTORS = {"packaging", "food", "chemicals", "textiles"}
REPLY_WINDOW_DAYS = 3
MAX_FOLLOWUPS = 3
MIN_VALIDITY_DAYS = 30

LABELS = {
    "company_registration": "Company registration certificate",
    "tax_certificate": "Tax registration certificate",
    "food_safety_licence": "Food safety licence",
    "hazardous_goods_permit": "Hazardous goods permit",
    "trade_licence": "Cross border trade licence",
    "bank_reference": "Bank reference letter",
}


def normalise(text):
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def required_documents(customer):
    """Map each required document to the profile fact that makes it necessary."""
    docs = {"company_registration": "needed for every business account",
            "tax_certificate": "needed for every business account"}
    if customer["sector"] == "food":
        docs["food_safety_licence"] = "you operate in the food sector"
    if customer["sector"] == "chemicals":
        docs["hazardous_goods_permit"] = "you handle chemicals"
    if customer["country"] != HOME_COUNTRY:
        docs["trade_licence"] = f"you are registered outside {HOME_COUNTRY}"
    if customer["wants_credit"]:
        docs["bank_reference"] = "you asked for credit terms"
    return docs


def document_problem(upload, customer, today):
    """Return the reason a document must be replaced, or None when it is acceptable."""
    if normalise(upload["holder"]) != normalise(customer["name"]):
        return f"it is issued to {upload['holder']} instead of {customer['name']}"
    if date.fromisoformat(upload["expires"]) < today + timedelta(days=MIN_VALIDITY_DAYS):
        return f"it expires on {upload['expires']} and needs {MIN_VALIDITY_DAYS} days of validity"
    return None
