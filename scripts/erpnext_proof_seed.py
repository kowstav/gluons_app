"""Seed only the disposable Frappe Docker site used in the ERPNext proof."""
import os
import sys
from datetime import date

import frappe
from erpnext.setup.setup_wizard.setup_wizard import setup_complete
from frappe.permissions import add_permission, update_permission_property

COMPANY = "Demo Workshop Supply"
ROLE = "Gluons Pilot Draft"
ACCOUNT = "gluons-pilot@example.invalid"
READER_ROLE = "Gluons Pilot Readback"
READER_ACCOUNT = "gluons-readback@example.invalid"

os.chdir("sites")
frappe.init(site="frontend", sites_path=".")
frappe.connect()
frappe.set_user("Administrator")
if sys.argv[1:] == ["revoke-writer"]:
    if not frappe.db.exists("Company", COMPANY) or not frappe.db.exists("User", READER_ACCOUNT):
        raise RuntimeError("The credential revocation requires the disposable proof site")
    if frappe.db.get_value("User", ACCOUNT, "api_key") != os.environ["GLUONS_ERP_PROOF_KEY"]:
        raise RuntimeError("The disposable writer does not match the seeded credential")
    frappe.db.set_value("User", ACCOUNT, "api_key", "")
    frappe.db.commit()
    frappe.clear_cache(user=ACCOUNT)
    print("Revoked the disposable writer API key.")
    sys.exit(0)
if sys.argv[1:]:
    raise RuntimeError("Unknown ERP proof fixture operation")
if frappe.db.count("Company") or frappe.db.count("Sales Order"):
    raise RuntimeError("The ERP proof requires an empty disposable site")

year = date.today().year
setup_complete(frappe._dict(
    company_name=COMPANY, company_abbr="DWS", country="United States", currency="USD",
    domain="Distribution", fy_start_date=f"{year}-01-01", fy_end_date=f"{year}-12-31",
))
frappe.get_doc({
    "doctype": "Customer", "customer_name": "Harbor Bistro", "customer_type": "Company",
    "customer_group": "Commercial", "territory": "All Territories",
}).insert()
for code, name, rate in (("FISH-1", "Workshop Kit", 89), ("RICE-2", "Supply Pack", 31)):
    frappe.get_doc({
        "doctype": "Item", "item_code": code, "item_name": name,
        "item_group": "All Item Groups", "stock_uom": "Nos", "is_stock_item": 0,
    }).insert()
    frappe.get_doc({
        "doctype": "Item Price", "item_code": code, "price_list": "Standard Selling", "price_list_rate": rate,
    }).insert()

frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 1}).insert()
for doctype in ("Sales Order", "Customer", "Item", "Company", "Price List", "Warehouse", "UOM", "Currency"):
    add_permission(doctype, ROLE, 0)
    update_permission_property(doctype, ROLE, 0, "read", 1)
update_permission_property("Sales Order", ROLE, 0, "create", 1)
frappe.get_doc({
    "doctype": "User", "email": ACCOUNT, "first_name": "Gluons Pilot", "send_welcome_email": 0,
    "api_key": os.environ["GLUONS_ERP_PROOF_KEY"], "api_secret": os.environ["GLUONS_ERP_PROOF_SECRET"],
    "roles": [{"role": ROLE}],
}).insert()
frappe.get_doc({"doctype": "Role", "role_name": READER_ROLE, "desk_access": 1}).insert()
add_permission("Sales Order", READER_ROLE, 0)
update_permission_property("Sales Order", READER_ROLE, 0, "read", 1)
frappe.get_doc({
    "doctype": "User", "email": READER_ACCOUNT, "first_name": "Gluons Readback", "send_welcome_email": 0,
    "api_key": os.environ["GLUONS_ERP_PROOF_READ_KEY"], "api_secret": os.environ["GLUONS_ERP_PROOF_READ_SECRET"],
    "roles": [{"role": READER_ROLE}],
}).insert()
frappe.db.commit()
print("Fictional ERPNext company, catalog, draft writer and readback account seeded.")
