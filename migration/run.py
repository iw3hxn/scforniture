#!/usr/bin/env python3
"""Run one ETL step OpenERP 6.1 → Odoo 19 for SC Forniture Ospedaliere.

Default is a dry run: the step runs in a transaction that is rolled back. ``--commit`` keeps it.

    .venv/bin/python fornitureospedaliere/migration/run.py -c etc/odoo_fornitureospedaliere.conf \
        -d fornitureospedaliere19 --source fornitureospedaliere61 --step partners [--commit]

Issues (rows kept but changed, or skipped) are written to <report-dir>/<step>_issues.tsv.
"""

import argparse
import csv
import importlib
import logging
import os
import sys
import time
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "..", "odoo")))  # the odoo19 source tree

import odoo  # noqa: E402
from odoo import SUPERUSER_ID, api  # noqa: E402
from odoo.modules.registry import Registry  # noqa: E402

from fo_etl.common import Etl  # noqa: E402
from fo_etl.partners import PartnerStep  # noqa: E402
from fo_etl.products import ProductStep  # noqa: E402
from fo_etl.equipment import EquipmentStep  # noqa: E402
from fo_etl.accounts import AccountStep  # noqa: E402
from fo_etl.taxes import TaxStep  # noqa: E402
from fo_etl.stamp import StampStep  # noqa: E402
from fo_etl.invoices import InvoiceStep  # noqa: E402
from fo_etl.moves import MoveStep  # noqa: E402
from fo_etl.reconcile import ReconcileStep  # noqa: E402
from fo_etl.verify import VerifyStep  # noqa: E402

# steps written later live in their own module and are imported only when run: fo_etl.<module>.<Class>
LAZY_STEPS = {
    "sales": ("sales", "SaleStep"),
    "purchases": ("purchases", "PurchaseStep"),
    "pickings": ("pickings", "PickingStep"),
    "repairs": ("repairs", "RepairStep"),
    "contracts": ("contracts", "ContractStep"),
    "attachments": ("attachments", "AttachmentStep"),
    "complete": ("complete", "CompleteStep"),
    "access": ("access", "AccessStep"),
    "settings": ("settings", "SettingsStep"),
    # moduli_61_19.md §2-§3 (A1-A9, D1-D13), approved 02/12/2026
    "price_history": ("price_history", "PriceHistoryStep"),
    "fiscal_years": ("fiscal_years", "FiscalYearStep"),
    "sales_extra": ("sales_extra", "SalesExtraStep"),
    "riba_history": ("riba_history", "RibaHistoryStep"),
    "vat_settlements": ("vat_settlements", "VatSettlementStep"),
    "partners_extra": ("partners_extra", "PartnersExtraStep"),
    "expenses": ("expenses", "ExpensesStep"),
    "flows": ("flows", "FlowStep"),
    "sales_status": ("sales_extra", "SaleInvoiceStatusStep"),
    "tools": ("tools", "ToolsStep"),
    # 03/12/2026: year-end closings, bank statements and cash registers
    "closings": ("closings", "ClosingStep"),
    "credit_calls": ("credit_calls", "CreditCallStep"),  # 6.1 payment reminder calls → OCA overdue reminders and call activities
    "statements": ("statements", "StatementStep"),
    "statements_open": ("statements", "OpenStatementStep"),  # 2026 draft statements: cut-over only, not in travaso.sh
}

STEPS = {"partners": PartnerStep, "products": ProductStep, "equipment": EquipmentStep, "accounts": AccountStep, "taxes": TaxStep, "stamp": StampStep, "invoices": InvoiceStep, "moves": MoveStep, "reconcile": ReconcileStep, "verify": VerifyStep}

_logger = logging.getLogger("fo_etl")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-c", "--config", required=True)
    ap.add_argument("-d", "--database", required=True)
    ap.add_argument("--source", required=True, help="local copy of the 6.1 database")
    ap.add_argument("--step", required=True, choices=sorted(set(STEPS) | set(LAZY_STEPS)))
    ap.add_argument("--commit", action="store_true")
    ap.add_argument("--year", type=int, help="document steps: only this year")
    ap.add_argument("--report-dir", default=os.path.expanduser("~/PycharmProjects/odoo19/deliverables/fornitureospedaliere_migrazione/etl_reports"))
    args = ap.parse_args()

    odoo.tools.config.parse_config(["-c", args.config, "-d", args.database, "--no-http"])
    odoo.netsvc.init_logger()
    start = time.time()
    registry = Registry(args.database)
    with registry.cursor() as cr:
        env = api.Environment(cr, SUPERUSER_ID, {"lang": "it_IT"})
        etl = Etl(env, args.source, {"year": args.year, "commit": args.commit, "report_dir": args.report_dir})
        if args.step in STEPS:
            step_class = STEPS[args.step]
        else:
            module, name = LAZY_STEPS[args.step]
            step_class = getattr(importlib.import_module(f"fo_etl.{module}"), name)
        step_class(etl).run()
        env.flush_all()
        if args.commit:
            cr.commit()
        else:
            cr.rollback()

    os.makedirs(args.report_dir, exist_ok=True)
    # a dry run never overwrites the issues of the committed runs
    suffix = "_issues.tsv" if args.commit else "_issues_dryrun.tsv"
    report = os.path.join(args.report_dir, f"{args.step}{'_' + str(args.year) if args.year else ''}{suffix}")
    fields = ["category", "table", "id", "label", "detail"]
    rows = {}
    if args.commit and os.path.exists(report):
        # a committed re-run only reports what it created now: keep the issues of the earlier committed runs
        with open(report, newline="") as fh:
            for row in csv.DictReader(fh, delimiter="\t"):
                rows[(row["category"], row["table"], row["id"])] = row
    for issue in etl.issues:
        rows[(issue["category"], issue["table"], str(issue["id"]))] = issue
    with open(report, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, delimiter="\t")
        writer.writeheader()
        writer.writerows(rows.values())
    counts = Counter(issue["category"] for issue in etl.issues)
    _logger.info(
        "step %s %s in %.0fs; issues %s → %s",
        args.step, "COMMITTED" if args.commit else "rolled back (dry run)", time.time() - start, dict(counts), report,
    )


if __name__ == "__main__":
    main()
