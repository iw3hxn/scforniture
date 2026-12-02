"""Step «access»: users, numbering and company settings, so the 6.1 users can start on 19.

1. Rights. The 28 migrated users (binding ``res_users_<id>``) get the 19 groups equivalent to their 6.1 groups
   (res_groups_users_rel), language it_IT, time zone Europe/Rome and the company. Users inactive in 6.1 stay
   inactive. 6.1 password hashes are not copied: the format differs, the first login goes through a reset.
   Rights are only added, never removed: a group given by hand in 19 survives a re-run.
2. Numbering. The 19 sequences continue the 6.1 counters. The 6.1 value is read from the PostgreSQL sequence
   behind each ir_sequence (``ir_sequence_<id>.last_value``): the ``number_next`` column of a «standard» 6.1
   sequence is stale. Invoices have no sequence in 19 (sequence.mixin: next number = last posted move of the
   journal); there the step sets how journals share the counter, like 6.1, where invoices and credit notes of a
   journal pair used one ir.sequence.
3. Settings as in 6.1: quotation validity, quantity precision, lots, warehouse name, partner payment terms.

Every number is proven in a savepoint that is rolled back: a sale order, a purchase order, a picking per type, a
delivery note, a repair, a visit and an invoice per journal are created (invoices posted), their names read, then
undone. The 19 sequences use the «no_gap» implementation so that the proof consumes no number.

Idempotent: run it again at the cut-over, after the last delta import, and it re-reads the 6.1 counters.
"""

import logging
from datetime import date

import psycopg2.extras

from odoo import Command, fields

from .common import QUIET
from .sales import shop_order_type

_logger = logging.getLogger("fo_etl")

# 6.1 group id → 19 groups (xmlid). Measured on the 01/12/2026 dump: res_groups + ir_module_category.
GROUPS = {
    # Sales Management
    8: ["sales_team.group_sale_manager"],
    19: ["sales_team.group_sale_salesman_all_leads"],
    7: ["sales_team.group_sale_salesman"],
    # Purchase Management
    36: ["purchase.group_purchase_manager"],
    35: ["purchase.group_purchase_user"],
    # Warehouse Management. why: the 6.1 «Assign DDT» wizard let every warehouse user force a DDT number
    # (94 DDT «26/1725»-style for 3 customers); in 19 that is l10n_it_delivery_note.can_change_number
    30: ["stock.group_stock_manager", "l10n_it_delivery_note.can_change_number"],
    29: ["stock.group_stock_user", "l10n_it_delivery_note.can_change_number"],
    # Accounting & Finance: Manager / Accountant / Invoicing & Payments
    28: ["account.group_account_manager", "account.group_account_user"],
    27: ["account.group_account_invoice", "account.group_account_user"],
    26: ["account.group_account_invoice"],
    # Human Resources
    16: ["hr.group_hr_manager"],
    15: ["hr.group_hr_user"],
    # Repair. why: 6.1 Repair/User could read, write and create repair.order and every user could create a
    # rapporto.tecnico. In 19 repair.order is open to Inventory/User only (no own Repairs group), the visit
    # (fsm.order) can be created from Field Service/Dispatcher up; contracts (6.1 repair.contract, all users) are
    # OCA agreements
    60: ["stock.group_stock_user", "fieldservice.group_fsm_manager", "agreement.group_agreement_user"],
    61: ["stock.group_stock_user", "fieldservice.group_fsm_dispatcher", "agreement.group_agreement_user"],
    # Partner Manager → contact creation
    9: ["base.group_partner_manager"],
    # Product / Can Create, Can Modify
    44: ["product.group_product_manager"],
    92: ["product.group_product_manager"],
    # Manufacturing / User
    37: ["mrp.group_mrp_user"],
    # Administration / Access Rights, Configuration
    1: ["base.group_system"],
    2: ["base.group_system"],
}
# 6.1 groups with nothing to give in 19: either every internal user has it, or 19 decides it by a company
# setting, or the module is not installed. Listed so that the issue file names only the real gaps.
NO_GROUP = {
    3: "Employee: every internal 19 user",
    5: "Extended View: no such split in 19",
    4: "Multi Companies: one company",
    6: "Technical Features: debug mode in 19",
    10: "DB Backup Manager: database manager outside Odoo",
    20: "auto_access_group: 6.1 technical group",
    65: "Manage Product Packaging: company setting",
    66: "Manage Properties of Product: no 19 counterpart",
    67: "Manage Serial Numbers: company setting (lots), enabled by this step",
    68: "Manage Logistic Serial Numbers: company setting",
    69: "Manage Inventory valuation: product category setting",
    70: "Manage Multiple Locations: company setting, already on",
    12: "Product UoS View: no 19 counterpart",
    102: "Product UoM View: company setting, already on",
}
TIME_ZONE = "Europe/Rome"
LANG = "it_IT"

# 19 sequence ← 6.1 ir_sequence id, with the 6.1 format.
# key: (label, how to find the 19 sequence, 6.1 sequence id, prefix, suffix, padding, yearly reset)
SEQUENCES = [
    ("sale.order «2026/0909/V» (shops Vendite, Me.Pa.)", ("code", "sale.order"), 35, "%(range_year)s/", "/V", 4, True),
    ("sale.order «26/0185/A» (shop Assistenza)", ("code", "sale.order.assistance"), 65, "%(range_y)s/", "/A", 4, True),
    ("purchase.order «PO0999/2026»", ("code", "purchase.order"), 34, "PO", "/%(range_year)s", 4, True),
    ("repair.order «26/1029»", ("picking_type", "repair_operation"), 47, "%(range_y)s/", "", 4, True),
    ("fsm.order (Rapporto Tecnico) «RT/17040»", ("code", "fsm.order"), 112, "RT/", "", 4, False),
    ("picking IN «IN/13815»", ("picking_type", "incoming"), 28, "IN/", "", 5, False),
    ("picking OUT «OUT/30681»", ("picking_type", "outgoing"), 29, "OUT/", "", 5, False),
    ("picking INT «INT/03135»", ("picking_type", "internal"), 30, "INT/", "", 5, False),
    ("DDT outgoing «0745/2026» (types In uscita, In uscita con prezzi)", ("delivery_note", "outgoing"), 38, "", "/%(range_year)s", 4, True),
]


class _Rollback(Exception):
    """Raised to undo the proof savepoint."""


class AccessStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.company = self.env.company
        self.report = []  # lines for the log: what was set and what the proof gave

    def run(self):
        self.settings()
        self.users()
        self.sequences()
        self.shop_types()
        self.journals()
        self.invoice_pdf_template()
        self.partner_payment_terms()
        self.env.flush_all()
        self.prove()
        for line in self.report:
            _logger.info("access: %s", line)

    # ------------------------------------------------------------------ users
    def users(self):
        users = self.etl.id_map("res_users")
        rows = self.etl.rows(
            """SELECT u.id, u.login, u.active, u.context_lang, u.context_tz, array_agg(r.gid) AS gids
               FROM res_users u LEFT JOIN res_groups_users_rel r ON r.uid = u.id GROUP BY u.id ORDER BY u.id"""
        )
        names61 = {r["id"]: r["name"] for r in self.etl.rows("SELECT id, name FROM res_groups")}
        Users = self.env["res.users"].with_context(active_test=False, **QUIET)
        counts = {"users": 0, "groups_added": 0}
        for row in rows:
            uid = users.get(row["id"])
            if not uid:
                self.etl.issue("user_not_migrated", "res_users", row["id"], row["login"], "utente 6.1 senza binding res_users")
                continue
            user = Users.browse(uid)
            if user.has_group("base.group_system") and row["id"] == 1:
                # admin keeps its 19 administrator role; only language and zone are aligned
                user.write({"lang": LANG, "tz": TIME_ZONE})
                continue
            wanted = self.env["res.groups"]
            for gid in row["gids"] or []:
                if gid is None:
                    continue
                if gid in GROUPS:
                    for xmlid in GROUPS[gid]:
                        group = self.env.ref(xmlid, raise_if_not_found=False)
                        if group:
                            wanted |= group
                        else:
                            self.etl.issue("group_target_missing", "res_groups", gid, names61.get(gid), f"{xmlid} non c'è in 19 (modulo non installato)")
                elif gid not in NO_GROUP:
                    self.etl.issue("group_not_mapped", "res_groups_users_rel", f"{row['id']}-{gid}", row["login"],
                                   f"gruppo 6.1 «{names61.get(gid)}» senza equivalente 19 (modulo non installato o vista 6.1)")
            missing = wanted - user.group_ids
            vals = {
                "lang": row["context_lang"] if row["context_lang"] in ("it_IT", "en_US") else LANG,
                "tz": row["context_tz"] or TIME_ZONE,
                "company_id": self.company.id,
                "company_ids": [Command.link(self.company.id)],
            }
            if missing:
                vals["group_ids"] = [Command.link(g.id) for g in missing]
            user.write(vals)
            if user.active != bool(row["active"]):
                # why: 6.1 inactive users (francesco, cborri, gformentini1) stay inactive in 19
                user.active = bool(row["active"])
            counts["users"] += 1
            counts["groups_added"] += len(missing)
        self.report.append(f"utenti allineati {counts['users']}, gruppi aggiunti {counts['groups_added']}")

    # --------------------------------------------------------------- settings
    def settings(self):
        company61 = self.etl.rows("SELECT default_sale_order_validity, tax_calculation_rounding_method FROM res_company WHERE id = 1")[0]
        vals = {}
        if company61["default_sale_order_validity"] and self.company.quotation_validity_days != company61["default_sale_order_validity"]:
            vals["quotation_validity_days"] = company61["default_sale_order_validity"]
        if company61["tax_calculation_rounding_method"] and self.company.tax_calculation_rounding_method != company61["tax_calculation_rounding_method"]:
            vals["tax_calculation_rounding_method"] = company61["tax_calculation_rounding_method"]
        if vals:
            self.company.write(vals)
        self.report.append(f"azienda: validità preventivo {self.company.quotation_validity_days} gg, arrotondamento imposte {self.company.tax_calculation_rounding_method}")

        # quantity precision: 6.1 «Product UoM» 3 decimals → 19 «Product Unit»
        uom61 = {r["name"]: r["digits"] for r in self.etl.rows("SELECT name, digits FROM decimal_precision")}
        precision = self.env["decimal.precision"].search([("name", "=", "Product Unit")])
        if precision and uom61.get("Product UoM") and precision.digits < uom61["Product UoM"]:
            precision.digits = uom61["Product UoM"]
        self.report.append(f"precisione quantità (Product Unit) {precision.digits} decimali (6.1 Product UoM {uom61.get('Product UoM')})")

        # lots: in 6.1 every warehouse user had «Manage Serial Numbers»; 19 makes it a company setting,
        # i.e. stock.group_production_lot implied by the internal user
        user_group = self.env.ref("base.group_user")
        lot_group = self.env.ref("stock.group_production_lot")
        if lot_group not in user_group.implied_ids:
            user_group.write({"implied_ids": [Command.link(lot_group.id)]})
        self.report.append("lotti/numeri di serie: attivi per tutti gli utenti interni")

        # warehouse: one in 6.1 («Sede SC», default of purchases and repairs), one in 19
        warehouse61 = self.etl.rows("SELECT name FROM stock_warehouse ORDER BY id LIMIT 1")[0]["name"]
        warehouses = self.env["stock.warehouse"].search([("company_id", "=", self.company.id)])
        if len(warehouses) == 1 and warehouses.name != warehouse61:
            warehouses.name = warehouse61
        self.report.append(f"magazzino predefinito «{warehouses[:1].name}» ({warehouses[:1].code}), ubicazione {warehouses[:1].lot_stock_id.complete_name}")

    # -------------------------------------------------------------- sequences
    def _sequence61(self, seq_id):
        """(last number given by 6.1, year of its reset period) for a 6.1 ir_sequence."""
        row = self.etl.rows("SELECT implementation, number_next, reset_time FROM ir_sequence WHERE id = %s", (seq_id,))[0]
        if row["implementation"] == "standard":
            last = self.etl.rows(f"SELECT last_value, is_called FROM ir_sequence_{seq_id:03d}")[0]  # id from a constant
            number = last["last_value"] if last["is_called"] else last["last_value"] - 1
        else:
            number = row["number_next"] - 1
        reset = row["reset_time"] or ""
        year = int(reset.split(":")[1]) if reset.startswith("year:") else None
        return number, year

    def _target(self, how):
        kind, key = how
        if kind == "code":
            return self.env["ir.sequence"].search([("code", "=", key), ("company_id", "in", (False, self.company.id))], limit=1)
        if kind == "picking_type":
            types = self.env["stock.picking.type"].search([("code", "=", key), ("company_id", "=", self.company.id)], order="sequence, id")
            # the warehouse's own type (IN / OUT / INT / RO), not PICK, PACK, QC…
            wh = types.filtered(lambda t: t.sequence_code in ("IN", "OUT", "INT", "RO"))
            return (wh or types)[:1].sequence_id
        if kind == "delivery_note":
            return self.env["stock.delivery.note.type"].search([("code", "=", key), ("company_id", "=", self.company.id)], limit=1).sequence_id
        return self.env["ir.sequence"]

    def sequences(self):
        today = fields.Date.context_today(self.env["res.users"])
        for label, how, seq61, prefix, suffix, padding, yearly in SEQUENCES:
            sequence = self._target(how)
            if not sequence:
                self.etl.issue("sequence_missing", "ir_sequence", seq61, label, "sequenza 19 non trovata")
                continue
            last, year = self._sequence61(seq61)
            if yearly and year and year != today.year:
                last = 0  # 6.1 had not issued any number in the current year yet
            vals = {"prefix": prefix, "suffix": suffix, "padding": padding, "implementation": "no_gap", "use_date_range": yearly}
            sequence.write(vals)
            if yearly:
                date_from, date_to = date(today.year, 1, 1), date(today.year, 12, 31)
                Range = self.env["ir.sequence.date_range"]
                current = Range.search([("sequence_id", "=", sequence.id), ("date_from", "<=", today), ("date_to", ">=", today)], limit=1)
                if current:
                    current.write({"number_next_actual": last + 1})
                else:
                    Range.create({"sequence_id": sequence.id, "date_from": date_from, "date_to": date_to, "number_next_actual": last + 1})
            else:
                sequence.number_next_actual = last + 1
            self.report.append(f"sequenza {label}: 6.1 ultimo {last}, 19 prossimo {last + 1} ({sequence.name})")

    def shop_types(self):
        """The 6.1 shop (sale_shop: Vendite, Me.Pa., Assistenza) is an OCA sale order type in 19.

        6.1 sale_shop.sequence_id numbered the new orders of the shop (Vendite and Me.Pa. «2026/0909/V», Assistenza
        «26/0184/A», 1.331 orders, none made from a repair: those took the repair number) and res_company.repair_shop_id
        was the shop of the orders made from a repair. The type gives team and number; the company «Repair Order
        Type» is the type of the repair shop. Every migrated order and its customer invoices get the type of the 6.1
        shop, in SQL: the names stay the 6.1 ones and nothing else is recomputed.
        """
        Type = self.env["sale.order.type"].with_context(active_test=False)
        for row in self.etl.rows("SELECT id, name FROM sale_shop ORDER BY id"):
            team = self.etl.new_id("sale_shop", row["id"])
            if not team:
                self.etl.issue("shop_not_migrated", "sale_shop", row["id"], row["name"], "negozio 6.1 senza team 19")
                continue
            sale_type = Type.browse(shop_order_type(self.etl, row["id"], team))
            # why: the sales step creates the type once; a re-run brings back the 6.1 sequence and team
            sale_type.write({"team_id": team, "active": True})
            self.report.append(f"tipo d'ordine «{sale_type.name}»: team «{sale_type.team_id.name}», numerazione {sale_type.sequence_id.name}")
        # the OCA default type «Normal Order» has no 6.1 shop: archived, so that a new order proposes the first shop
        normal = self.env.ref("sale_order_type.normal_sale_type", raise_if_not_found=False)
        if normal and normal.active and not self.env["sale.order"].search_count([("type_id", "=", normal.id)], limit=1):
            normal.active = False
        repair_shop = self.etl.rows("SELECT repair_shop_id FROM res_company WHERE id = 1")[0]["repair_shop_id"]
        self.company.repair_sale_type_id = Type.browse(self.etl.new_id("sale_shop_type", repair_shop))
        self.report.append(f"tipo d'ordine degli ordini da riparazione: «{self.company.repair_sale_type_id.name}»")
        self._order_types()

    def _order_types(self):
        """type_id of every migrated order from its 6.1 shop, then of the customer invoices of those orders."""
        orders = self.etl.id_map("sale_order")
        types = self.etl.id_map("sale_shop_type")
        values = [(orders[r["id"]], types[r["shop_id"]]) for r in self.etl.rows("SELECT id, shop_id FROM sale_order")
                  if r["id"] in orders and r["shop_id"] in types]
        self.env.flush_all()
        cr = self.env.cr
        if values:
            psycopg2.extras.execute_values(
                cr._obj,
                """UPDATE sale_order AS s SET type_id = v.type_id FROM (VALUES %s) AS v(id, type_id)
                   WHERE s.id = v.id AND s.type_id IS DISTINCT FROM v.type_id""",
                values,
                page_size=len(values),  # one statement, so that rowcount counts every order
            )
        orders_set = cr.rowcount if values else 0
        # an invoice takes the type of its orders when they agree (6.1 grouped invoices of one shop only)
        cr.execute("""
            UPDATE account_move AS m SET sale_type_id = t.type_id
              FROM (SELECT l.move_id, min(so.type_id) AS type_id
                      FROM sale_order_line_invoice_rel r
                      JOIN account_move_line l ON l.id = r.invoice_line_id
                      JOIN sale_order_line sol ON sol.id = r.order_line_id
                      JOIN sale_order so ON so.id = sol.order_id
                     WHERE so.type_id IS NOT NULL
                     GROUP BY l.move_id HAVING count(DISTINCT so.type_id) = 1) AS t
             WHERE m.id = t.move_id AND m.move_type IN ('out_invoice', 'out_refund')
               AND m.sale_type_id IS DISTINCT FROM t.type_id""")
        invoices_set = cr.rowcount
        self.env.invalidate_all()
        cr.execute("SELECT coalesce(t.name->>'it_IT', t.name->>'en_US'), count(*) FROM sale_order s LEFT JOIN sale_order_type t ON t.id = s.type_id GROUP BY 1 ORDER BY 1")
        by_type = ", ".join(f"{name or 'senza tipo'} {count}" for name, count in cr.fetchall())
        self.report.append(f"tipo d'ordine scritto su {orders_set} ordini e {invoices_set} fatture; ordini per tipo: {by_type}")

    # --------------------------------------------------------------- journals
    def journals(self):
        """Invoices and credit notes of one 6.1 journal pair shared one ir.sequence (SAJ + SCNJ «2026/», PA + SCNJP
        «PA/2026/», EAXJ + ECNJ «FA-2026-», SSP + SSPNC). 19 numbers by journal: credit notes go in the invoice
        journal with ``refund_sequence`` off, and the 6.1 credit-note journal is archived (its moves stay), otherwise
        a credit note made there would reuse a number already given to an invoice.
        """
        journals = self.etl.id_map("account_journal")
        rows = self.etl.rows(
            """SELECT id, code, name, type, sequence_id FROM account_journal
               WHERE type IN ('sale', 'sale_refund', 'purchase', 'purchase_refund') ORDER BY id"""
        )
        by_sequence = {}
        for row in rows:
            by_sequence.setdefault(row["sequence_id"], []).append(row)
        Journal = self.env["account.journal"].with_context(active_test=False)
        for _seq, group in by_sequence.items():
            # every journal of a 6.1 counter looks at the others for the last number (RN-002: a credit note in the
            # archived SCNJ can be the last number given; the next invoice in SAJ must not reuse it)
            group_journals = Journal.browse([journals[r["id"]] for r in group if journals.get(r["id"])])
            if len(group_journals) > 1:
                for journal in group_journals:
                    journal.sequence_shared_journal_ids = group_journals - journal
                self.report.append(f"contatore condiviso: {', '.join(group_journals.mapped('code'))}")
            mains = [r for r in group if r["type"] in ("sale", "purchase")]
            refunds = [r for r in group if r["type"].endswith("_refund")]
            for row in group:
                if not journals.get(row["id"]):
                    self.etl.issue("journal_not_migrated", "account_journal", row["id"], row["code"], "registro 6.1 senza binding")
            if len(mains) == 1:
                main = Journal.browse(journals.get(mains[0]["id"]))
                if main and refunds and main.refund_sequence:
                    main.refund_sequence = False
                for row in refunds:
                    refund = Journal.browse(journals.get(row["id"]))
                    if refund and refund.active:
                        refund.active = False
                if refunds:
                    self.report.append(
                        f"registro {main.code}: note di credito con la numerazione delle fatture; archiviati {', '.join(r['code'] for r in refunds)}"
                    )
            elif len(mains) > 1:
                codes = ", ".join(r["code"] for r in mains)
                self.etl.issue("journal_shared_counter", "account_journal", mains[0]["id"], codes,
                               f"in 6.1 {codes} usano lo stesso contatore; in 19 ogni registro conta da sé: numeri doppi possibili")

    def invoice_pdf_template(self):
        """The 6.1 invoice layout is the PDF that «Send», the portal and the FatturaPA attachment use (RN-003)."""
        report = self.env.ref("fornitureospedaliere_report.action_report_fo_invoice", raise_if_not_found=False)
        if not report:
            self.etl.issue("invoice_report_missing", "ir_act_report_xml", 0, "fattura", "fornitureospedaliere_report non installato")
            return
        sale_journals = self.env["account.journal"].search([("type", "=", "sale")])
        sale_journals.invoice_template_pdf_report_id = report
        self.report.append(f"stampa fattura 6.1 su «Invia»/FE per i registri {', '.join(sale_journals.mapped('code'))}")

    # ------------------------------------------------------- partner defaults
    def partner_payment_terms(self):
        """6.1 had one payment term per partner (ir_property property_payment_term), proposed on sale and on purchase
        orders alike (measured from 2024: 10.081 of 10.501 sale orders, 2.963 of 3.353 purchase orders). 19 splits it in
        customer and supplier term: both get the 6.1 term, only where empty.
        """
        terms = self.etl.id_map("account_payment_term")
        partners = self.etl.id_map("res_partner")
        rows = self.etl.rows(
            """SELECT substring(res_id from 13)::int AS partner, substring(value_reference from 22)::int AS term
               FROM ir_property WHERE name = 'property_payment_term' AND res_id LIKE 'res.partner,%%'
               AND value_reference LIKE 'account.payment.term,%%'"""
        )
        Partner = self.env["res.partner"].with_context(active_test=False, **QUIET).with_company(self.company)
        by_term = {}
        for row in rows:
            pid = partners.get(row["partner"])
            if not pid:
                continue  # partner not migrated: reported by the partners step
            tid = terms.get(row["term"])
            if not tid:
                self.etl.issue("partner_term_unmapped", "ir_property", row["partner"], str(row["term"]),
                               "termine 6.1 mai usato su un documento: non migrato, partner senza termine")
                continue
            by_term.setdefault(tid, []).append(pid)
        customer = supplier = 0
        for tid, pids in by_term.items():
            records = Partner.browse(pids)
            no_customer = records.filtered(lambda p: not p.property_payment_term_id)
            no_supplier = records.filtered(lambda p: not p.property_supplier_payment_term_id)
            if no_customer:
                no_customer.write({"property_payment_term_id": tid})
            if no_supplier:
                no_supplier.write({"property_supplier_payment_term_id": tid})
            customer += len(no_customer)
            supplier += len(no_supplier)
        self.report.append(f"termini di pagamento partner: cliente {customer}, fornitore {supplier} riempiti (6.1 proprietà {len(rows)})")

    # ------------------------------------------------------------------ proof
    def prove(self):
        """Create one document per numbering, read its name, undo everything."""
        results = []
        try:
            with self.env.cr.savepoint():
                results = self._prove_documents()
                self.env.flush_all()
                raise _Rollback()
        except _Rollback:
            pass
        self.env.invalidate_all()
        for line in results:
            self.report.append(f"prova: {line}")

    def _prove_documents(self):
        env = self.env
        out = []
        partner = env["res.partner"].search([("customer_rank", ">", 0), ("is_company", "=", True)], limit=1) or env.ref("base.res_partner_1", raise_if_not_found=False)
        supplier = env["res.partner"].search([("supplier_rank", ">", 0), ("is_company", "=", True)], limit=1) or partner
        product = env["product.product"].search([("sale_ok", "=", True), ("purchase_ok", "=", True), ("type", "=", "consu")], limit=1)
        today = fields.Date.context_today(env["res.users"])

        order = env["sale.order"].with_context(**QUIET).create({"partner_id": partner.id, "order_line": [Command.create({"product_id": product.id, "product_uom_qty": 1})]})
        out.append(f"sale.order {order.name} (validità fino al {order.validity_date})")
        for sale_type in env["sale.order.type"].search([("company_id", "in", (False, self.company.id))]):
            typed = env["sale.order"].with_context(**QUIET).create({"partner_id": partner.id, "type_id": sale_type.id})
            out.append(f"sale.order tipo {sale_type.name}: {typed.name} (team {typed.team_id.name})")
        purchase = env["purchase.order"].with_context(**QUIET).create({"partner_id": supplier.id, "order_line": [Command.create({"product_id": product.id, "product_qty": 1})]})
        out.append(f"purchase.order {purchase.name}")

        warehouse = env["stock.warehouse"].search([("company_id", "=", self.company.id)], limit=1)
        for ptype in (warehouse.in_type_id, warehouse.out_type_id, warehouse.int_type_id):
            picking = env["stock.picking"].with_context(**QUIET).create({
                "picking_type_id": ptype.id, "partner_id": partner.id,
                "location_id": ptype.default_location_src_id.id or warehouse.lot_stock_id.id,
                "location_dest_id": ptype.default_location_dest_id.id or warehouse.lot_stock_id.id,
            })
            out.append(f"stock.picking {ptype.sequence_code} {picking.name}")

        note_type = env["stock.delivery.note.type"].search([("code", "=", "outgoing"), ("company_id", "=", self.company.id)], limit=1)
        note = env["stock.delivery.note"].with_context(**QUIET).create({
            "partner_sender_id": self.company.partner_id.id, "partner_id": partner.id, "partner_shipping_id": partner.id,
            "type_id": note_type.id, "date": today,
        })
        note._action_confirm()
        out.append(f"stock.delivery.note {note.name}")

        repair = env["repair.order"].with_context(**QUIET).create({"partner_id": partner.id, "product_id": product.id})
        out.append(f"repair.order {repair.name}")
        location = env["fsm.location"].search([], limit=1)
        visit = env["fsm.order"].with_context(**QUIET).create({"location_id": location.id})
        out.append(f"fsm.order {visit.name}")

        # invoices: posted, so sequence.mixin gives the number; the date of today and the first day of next year
        Move = env["account.move"].with_context(**QUIET)
        cases = [
            ("SAJ", "out_invoice", partner), ("SAJ", "out_refund", partner), ("PA", "out_invoice", partner),
            ("PA", "out_refund", partner), ("EAXJ", "in_invoice", supplier), ("EAXJ", "in_refund", supplier),
        ]
        for code, move_type, who in cases:
            journal = env["account.journal"].search([("code", "=", code), ("company_id", "=", self.company.id)], limit=1)
            if not journal:
                continue
            for when in (today, date(today.year + 1, 1, 15)):
                move = Move.create({
                    "move_type": move_type, "journal_id": journal.id, "partner_id": who.id, "invoice_date": when, "date": when,
                    "invoice_line_ids": [Command.create({"product_id": product.id, "quantity": 1, "price_unit": 10.0})],
                })
                move.action_post()
                out.append(f"account.move {code} {move_type} {when}: {move.name}")
        return out
