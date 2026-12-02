"""Step «sales»: 6.1 sale orders, repair final orders and price lists, as 19 sale documents.

6.1 shape (measured on the 01/12/2026 dump): 46.800 sale_order rows. Two 6.1 models live on that table through
``_inherits``: ``temp.sale.order`` (17.009, the «Consuntivo» of a repair: a real order, invoiced) and
``repair.sale.order`` (17.085, the repair quotation). ``sale_order_version`` keeps old versions as inactive rows
referenced by ``sale_version_id`` of the next version (1.373 sale, 16.715 temp → its repair quotation).

What enters as a 19 sale.order (bound ``sale_order_<id>``):
- 28.976 orders: every order that is not an old version (11.560 sales; 17.009 «Consuntivo», also bound
  ``temp_sale_order_<temp id>`` for the repairs step; 370 active repair quotations, also bound
  ``repair_sale_order_<id>``: 268 invoiced, 198 delivered without a «Consuntivo», a flow older than the current one);
- plus an old version when an invoice or a delivery points at it (37): the document must have its order;
- the other 17.824 old versions become a note in the chatter of the version that replaced them.

States: the order is created as a draft, then the 6.1 state is written in SQL and the dependent fields are
recomputed with ``modified()``. why: ``action_confirm`` (and a line created on a confirmed order) would launch
procurements, pickings, field service orders, projects and mails; the historical deliveries come from the pickings
step. The original state stays in ``legacy_state``.

Lines are linked to the invoice lines already migrated (6.1 sale_order_line_invoice_rel), so qty_invoiced and the
invoice status come back; qty_delivered is computed from the pickings of the pickings step.

Shared reference data created here when missing, bound fo61 so other steps reuse it: payment terms
(``account_payment_term_<id>``), sale channels (``sale_shop_<id>``, the same binding of the purchases step),
sale order types (``sale_shop_type_<id>``, the 6.1 shop with its numbering: see ``shop_order_type``), price lists (``product_pricelist_<id>``, rules ``product_pricelist_item_<id>``), sale kits (``mrp_bom_<id>``).

Run per year (``--year 2015``) or all at once.
"""

import csv
import logging
import os
import re
from collections import defaultdict
from datetime import datetime, time

import psycopg2.extras
from markupsafe import Markup, escape

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tools import plaintext2html

from .common import QUIET
from .taxes import TaxStep

# 6.1 ir_sequence of a shop → code of the 19 sequence of its order type (access.SEQUENCES continues the counters)
SHOP_SEQUENCES = {35: "sale.order", 65: "sale.order.assistance"}

_logger = logging.getLogger("fo_etl")

BATCH = 200
ALIGN_LINE = "Allineamento alla scrittura 6.1"  # lines the invoices step adds: not 6.1 invoice lines
CODE = re.compile(r"^\s*\[([^\]]+)\]")

# 6.1 state → (19 state, locked)
STATES = {
    "draft": ("draft", False),
    "wait_technical_validation": ("draft", False),
    "wait_manager_validation": ("draft", False),
    "wait_supervisor_validation": ("draft", False),
    # sale_order_confirm: validated, the e-mail to the customer is still to be sent
    "send_to_customer": ("draft", False),
    # sale_order_confirm: sent, waiting for the customer's approval
    "wait_customer_validation": ("sent", False),
    "manual": ("sale", False),
    "progress": ("sale", False),
    "shipping_except": ("sale", False),
    "invoice_except": ("sale", False),
    "done": ("sale", True),
    "cancel": ("cancel", False),
}
# 6.1 fiscal position → 19 l10n_it fiscal position (xmlid without the company prefix); the rest stays empty
FISCAL_POSITIONS = {
    "Italia": "it",
    "Italia Split Payment": "split_payment_fiscal_position",
    "Italia Split Payment Privati": "split_payment_fiscal_position",
    "Regime San Marino": "extra",
    "Regime Extra CEE": "extra",
    "Regime Extra CEE Autofattura": "extra",
    "Regime Intra CEE acquisti TD17": "intra",
}
TRANSPORT_CONDITIONS = {
    "FREEPORT": "l10n_it_delivery_note.transport_condition_PF",
    "CARRIAGE": "l10n_it_delivery_note.transport_condition_PA",
    "CHARGED ON INVOICE": "l10n_it_delivery_note.transport_condition_PAF",
}
GOODS_APPEARANCES = {
    "CARTONI": "l10n_it_delivery_note.goods_appearance_CAR",
    "PALLETS": "l10n_it_delivery_note.goods_appearance_BAN",
    "SFUSI": "l10n_it_delivery_note.goods_appearance_SFU",
    "CARTONI-PALLETS": "l10n_it_delivery_note.goods_appearance_CBA",
}
STATE_LABELS = {
    "draft": "bozza", "send_to_customer": "da inviare al cliente", "wait_customer_validation": "in attesa del cliente",
    "wait_technical_validation": "validazione tecnica", "wait_manager_validation": "validazione responsabile",
    "manual": "da fatturare", "progress": "in corso", "shipping_except": "eccezione spedizione",
    "invoice_except": "eccezione fattura", "done": "completato", "cancel": "annullato",
}
# 6.1 price list item base: 1 list price, 2 cost, -1 other price list, -2 supplier price (no 19 equivalent)
PRICE_BASES = {1: "list_price", 2: "standard_price", -1: "pricelist", -2: "standard_price"}
NO_PRODUCT = "sale_line_no_product"  # fo61 binding of the archived product that carries 6.1 lines without product


def _clean(value):
    value = (value or "").strip() if isinstance(value, str) else value
    return value or False


def _at_midnight(day):
    return datetime.combine(day, time()) if day else False


def _money(value):
    return f"{float(value or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")



def shop_order_type(etl, shop_id, team_id):
    """6.1 sale.shop → OCA sale order type, bound ``sale_shop_type_<id>`` (``sale_shop_<id>`` is the crm.team).

    The type carries what the 6.1 shop gave a new order and 19 can hold: the team (channel), the numbering
    (Vendite and Me.Pa. «2026/0909/V», Assistenza «26/0185/A») and the warehouse. Not the price list and the payment
    term: the shops had «Public Pricelist» and «30 Days End of Month», but the orders took the partner's ones (15.385
    orders on price list 97 of 375 partners, payment term 1 on none of the 6 most used); on the type they would
    override the partner's in every new order. A type of the same team made by the module migration is reused.
    """
    if not shop_id:
        return False
    found = etl.new_id("sale_shop_type", shop_id)
    if found:
        return found
    env = etl.env
    shop = etl.rows("SELECT id, name, sequence_id, sequence, warehouse_id FROM sale_shop WHERE id = %s", (shop_id,))[0]
    company = env.company
    Type = env["sale.order.type"].with_context(active_test=False)
    sale_type = Type.search([("team_id", "=", team_id), ("company_id", "in", (False, company.id))], limit=1)
    code = SHOP_SEQUENCES.get(shop["sequence_id"])
    sequence = env["ir.sequence"]
    if code:
        sequence = env["ir.sequence"].search([("code", "=", code), ("company_id", "in", (False, company.id))], limit=1)
    else:
        etl.issue("shop_sequence_unmapped", "sale_shop", shop_id, shop["name"], f"sequenza 6.1 {shop['sequence_id']} senza equivalente: tipo con la numerazione standard")
    warehouses = env["stock.warehouse"].search([("company_id", "=", company.id)])
    vals = {
        "name": shop["name"],
        "team_id": team_id,
        "sequence_id": sequence.id or env.ref("sale.seq_sale_order").id,
        "sequence": shop["sequence"],
        "company_id": company.id,
        # one warehouse in 6.1 («Sede SC», all three shops) and in 19
        "warehouse_id": warehouses.id if len(warehouses) == 1 else False,
        "active": True,
    }
    if sale_type:
        sale_type.with_context(**QUIET).write(vals)
    else:
        sale_type = Type.with_context(**QUIET).create(vals)
    etl.bind("sale_shop_type", "sale.order.type", [(shop_id, sale_type.id)])
    return sale_type.id


class SaleStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.taxes = TaxStep(etl)
        self.year = etl.options.get("year")
        self.commit = etl.options.get("commit")

    # =============================================================== run
    def run(self):
        self._references()
        self._pricelists()
        self._kits()
        self._checkpoint()
        orders = self._population()
        done = self.etl.id_map("sale_order")
        todo = [o for o in orders if o["id"] not in done]
        _logger.info("sales %s: %s orders, %s to import", self.year or "all", len(orders), len(todo))
        if todo:
            ids = [o["id"] for o in todo]
            lines = defaultdict(list)
            for line in self.etl.rows(
                """SELECT l.*, tl.id AS temp_line_id FROM sale_order_line l
                   LEFT JOIN temp_sale_order_line tl ON tl.sale_order_line_id = l.id
                   WHERE l.order_id = ANY(%s) ORDER BY l.order_id, coalesce(l.option, '0'), l.sequence, l.id""",
                (ids,),
            ):
                lines[line["order_id"]].append(line)
            line_taxes = defaultdict(list)
            for row in self.etl.rows(
                "SELECT t.order_line_id, t.tax_id FROM sale_order_tax t JOIN sale_order_line l ON l.id = t.order_line_id WHERE l.order_id = ANY(%s)",
                (ids,),
            ):
                line_taxes[row["order_line_id"]].append(row["tax_id"])
            for start in range(0, len(todo), BATCH):
                chunk = todo[start:start + BATCH]
                self._create(chunk, lines, line_taxes)
                self._checkpoint()  # one batch at a time: a re-run resumes after the last committed batch
                _logger.info("sales %s: %s/%s", self.year or "all", start + len(chunk), len(todo))
        self._relink()
        self._verify()

    def _relink(self):
        """Order lines migrated without their invoice link (a 19 invoice line was missing): try again."""
        mapping = self.etl.id_map("sale_order_line")
        self.env.cr.execute("SELECT DISTINCT order_line_id FROM sale_order_line_invoice_rel")
        linked = {r[0] for r in self.env.cr.fetchall()}
        candidates = [old for old, new in mapping.items() if new not in linked]
        if not candidates:
            return
        with_rel = [r["order_line_id"] for r in self.etl.rows(
            "SELECT DISTINCT order_line_id FROM sale_order_line_invoice_rel WHERE order_line_id = ANY(%s)", (candidates,))]
        if with_rel:
            self._link_invoices(with_rel)
            self._checkpoint()

    def _checkpoint(self):
        self.env.flush_all()
        if self.commit:
            self.env.cr.commit()

    # ======================================================== population
    def _population(self):
        """Orders to import: all but the old versions nobody points at (those become chatter notes)."""
        where = "AND extract(year FROM so.date_order) = %s" if self.year else ""
        return self.etl.rows(
            f"""WITH prev AS (SELECT DISTINCT sale_version_id AS id FROM sale_order WHERE sale_version_id IS NOT NULL),
                    linked AS (SELECT order_id AS id FROM sale_order_invoice_rel
                               UNION SELECT sale_id FROM stock_picking WHERE sale_id IS NOT NULL
                               UNION SELECT l.order_id FROM sale_order_line l JOIN sale_order_line_invoice_rel r ON r.order_line_id = l.id)
                SELECT so.*, t.id AS temp_id, r.id AS quote_id,
                       CASE WHEN t.id IS NOT NULL THEN 'temp' WHEN r.id IS NOT NULL THEN 'repair' ELSE 'sale' END AS kind,
                       so.id IN (SELECT id FROM prev) AS is_prev
                FROM sale_order so
                LEFT JOIN temp_sale_order t ON t.sale_order_id = so.id
                LEFT JOIN repair_sale_order r ON r.sale_order_id = so.id
                WHERE (so.id NOT IN (SELECT id FROM prev) OR so.id IN (SELECT id FROM linked)) {where}
                ORDER BY so.date_order, so.id""",
            (self.year,) if self.year else None,
        )

    # ======================================================== references
    def _references(self):
        fp61 = {r["id"]: r["name"] for r in self.etl.rows("SELECT id, name FROM account_fiscal_position")}
        prefix = f"account.{self.env.company.id}_"
        self.fp61 = fp61
        self.fiscal_positions = {
            old: (self.env.ref(prefix + FISCAL_POSITIONS[name], raise_if_not_found=False) or self.env["account.fiscal.position"]).id
            if name in FISCAL_POSITIONS else False
            for old, name in fp61.items()
        }
        self.conditions = self._by_name("stock_picking_carriage_condition", TRANSPORT_CONDITIONS)
        self.appearances = self._by_name("stock_picking_goods_description", GOODS_APPEARANCES)
        self.conditions61 = {r["id"]: r["name"] for r in self.etl.rows("SELECT id, name FROM stock_picking_carriage_condition")}
        self.appearances61 = {r["id"]: r["name"] for r in self.etl.rows("SELECT id, name FROM stock_picking_goods_description")}
        self._payment_terms()
        self.no_product = self._no_product()

    def _by_name(self, table, xmlids):
        result = {}
        for row in self.etl.rows(f"SELECT id, name FROM {table}"):  # table names are constants
            found = self.etl.new_id(table, row["id"])  # bound by the pickings step, when it has run
            if not found and row["name"] in xmlids:
                found = self.env.ref(xmlids[row["name"]]).id
            result[row["id"]] = found
        return result

    def _team(self, shop_id):
        """6.1 sale.shop (Vendite / Me.Pa. / Assistenza) → crm.team bound as ``sale_shop_<id>``, shared with purchases."""
        if not shop_id:
            return False
        found = self.etl.new_id("sale_shop", shop_id)
        if found:
            return found
        shop = self.etl.rows("SELECT id, name FROM sale_shop WHERE id = %s", (shop_id,))[0]
        Team = self.env["crm.team"].with_context(active_test=False)
        team = Team.search([("name", "=", shop["name"])], limit=1) or Team.with_context(**QUIET).create({"name": shop["name"]})
        self.etl.bind("sale_shop", "crm.team", [(shop_id, team.id)])
        return team.id

    def _payment_terms(self):
        """Every 6.1 payment term used by a document, as a 19 term bound ``account_payment_term_<id>``.

        6.1 line: value balance/procent, days, months (Didotech), days2 (-1 end of month, N day of next month).
        19: nb_days = days + 30 × months (approximation of «+ N months», recorded as an issue); end of month →
        ``days_end_of_month_on_the`` with day 0; day N → the same with day N.
        """
        terms = self.etl.rows(
            """SELECT * FROM account_payment_term t WHERE EXISTS (SELECT 1 FROM sale_order s WHERE s.payment_term = t.id)
               OR EXISTS (SELECT 1 FROM purchase_order p WHERE p.payment_term = t.id)
               OR EXISTS (SELECT 1 FROM account_invoice i WHERE i.payment_term = t.id) ORDER BY id"""
        )
        todo = [t for t in terms if not self.etl.new_id("account_payment_term", t["id"])]
        if not todo:
            return
        lines = defaultdict(list)
        for row in self.etl.rows("SELECT * FROM account_payment_term_line WHERE payment_id = ANY(%s) ORDER BY payment_id, sequence, id",
                                 ([t["id"] for t in todo],)):
            lines[row["payment_id"]].append(row)
        items = []
        for term in todo:
            commands, total, approx = [], 0.0, False
            rows = lines.get(term["id"]) or [{"value": "balance", "value_amount": 0, "days": 0, "days2": 0, "months": 0}]
            for index, row in enumerate(rows):
                months = row["months"] or 0
                approx = approx or bool(months)
                if row["value"] == "procent" and index < len(rows) - 1:
                    percent = round(float(row["value_amount"] or 0) * 100, 4)
                else:
                    percent = round(100.0 - total, 4)  # the balance line closes at 100% like 6.1
                total += percent
                vals = {"value": "percent", "value_amount": percent, "nb_days": (row["days"] or 0) + 30 * months}
                if row["days2"] == -1:
                    vals.update(delay_type="days_end_of_month_on_the", days_next_month="0")
                elif (row["days2"] or 0) > 0:
                    vals.update(delay_type="days_end_of_month_on_the", days_next_month=str(min(row["days2"], 31)))
                else:
                    vals["delay_type"] = "days_after"
                commands.append(Command.create(vals))
            if approx:
                self.etl.issue("payment_term_months", "account_payment_term", term["id"], term["name"],
                               "6.1 conta i mesi di calendario, 19 i giorni: mesi × 30 giorni (scadenze future ±1-2 giorni)")
            items.append((term["id"], {"name": term["name"], "active": bool(term["active"]), "note": term["note"] or False, "line_ids": commands}))
        self.etl.create_batch("account_payment_term", "account.payment.term", items, context=QUIET)

    def _no_product(self):
        found = self.etl.id_map(NO_PRODUCT).get(0)
        if found:
            return found
        product = self.env["product.product"].with_context(**QUIET).create({
            "name": "Line without product (OpenERP 6.1)",
            "type": "service",
            "invoice_policy": "order",
            "sale_ok": False,
            "purchase_ok": False,
            "active": False,  # history only
        })
        self.etl.bind(NO_PRODUCT, "product.product", [(0, product.id)])
        return product.id

    # ========================================================= price lists
    def _pricelists(self):
        """93 price lists; a 6.1 version becomes the date interval of its rules (only active versions).

        Purchase price lists (90) have no 19 counterpart (19 price lists are for sales): they enter archived, so
        their rules stay readable; their supplier discounts belong to the vendor prices.
        """
        lists = self.etl.rows("SELECT * FROM product_pricelist ORDER BY id")
        todo = [p for p in lists if not self.etl.new_id("product_pricelist", p["id"])]
        currency = self.env.company.currency_id.id
        self.etl.create_batch("product_pricelist", "product.pricelist", [
            (p["id"], {"name": p["name"], "currency_id": currency, "active": bool(p["active"]) and p["type"] == "sale", "item_ids": []})
            for p in todo
        ], context=QUIET)
        for p in todo:
            if p["type"] != "sale":
                self.etl.issue("pricelist_purchase_archived", "product_pricelist", p["id"], p["name"],
                               "listino d'acquisto 6.1: in 19 i listini sono di vendita, importato archiviato")
        items = self.etl.rows(
            """SELECT i.*, v.pricelist_id, v.date_start, v.date_end, v.active AS version_active, v.name AS version_name
               FROM product_pricelist_item i JOIN product_pricelist_version v ON v.id = i.price_version_id ORDER BY v.pricelist_id, i.sequence, i.id"""
        )
        vals_list = []
        for item in items:
            if self.etl.new_id("product_pricelist_item", item["id"]):
                continue
            if not item["version_active"]:
                self.etl.issue("pricelist_version_inactive", "product_pricelist_item", item["id"], item["version_name"],
                               "regola di una versione non attiva del listino: non importata")
                continue
            vals = {
                "pricelist_id": self.etl.new_id("product_pricelist", item["pricelist_id"]),
                "min_quantity": item["min_quantity"] or 0,
                "date_start": _at_midnight(item["date_start"]),
                "date_end": datetime.combine(item["date_end"], time(23, 59, 59)) if item["date_end"] else False,
                "compute_price": "formula",
                "base": PRICE_BASES.get(item["base"], "list_price"),
                # 6.1: price = base × (1 + discount) + surcharge; 19: price = base × (1 − discount %) + surcharge
                "price_discount": -float(item["price_discount"] or 0) * 100,
                "price_surcharge": float(item["price_surcharge"] or 0),
                "price_round": float(item["price_round"] or 0),
                "price_min_margin": float(item["price_min_margin"] or 0),
                "price_max_margin": float(item["price_max_margin"] or 0),
            }
            if item["base"] == -1:
                vals["base_pricelist_id"] = self.etl.new_id("product_pricelist", item["base_pricelist_id"]) or False
                if not vals["base_pricelist_id"]:
                    # 6.1 base «other price list» without a list: computed on the list price
                    vals["base"] = "list_price"
            if item["base"] == -2:
                self.etl.issue("pricelist_base_supplier", "product_pricelist_item", item["id"], item["name"] or "",
                               "base 6.1 «prezzo fornitore» non esiste in 19: calcolata sul costo del prodotto")
            if item["fixed_price"]:
                vals.update(compute_price="fixed", fixed_price=float(item["fixed_price"]))
            if item["product_id"]:
                vals.update(applied_on="0_product_variant", product_id=self.etl.new_id("product_variant", item["product_id"]))
            elif item["product_tmpl_id"]:
                vals.update(applied_on="1_product", product_tmpl_id=self.etl.new_id("product_template", item["product_tmpl_id"]))
            elif item["categ_id"]:
                vals.update(applied_on="2_product_category", categ_id=self.etl.new_id("product_category", item["categ_id"]))
            else:
                vals["applied_on"] = "3_global"
            if any(vals.get(k) is False for k in ("product_id", "product_tmpl_id", "categ_id") if k in vals):
                self.etl.issue("pricelist_item_target_missing", "product_pricelist_item", item["id"], item["name"] or "",
                               "prodotto o categoria della regola non migrati: regola saltata")
                continue
            vals_list.append((item["id"], vals))
        self.etl.create_batch("product_pricelist_item", "product.pricelist.item", vals_list, context=QUIET)
        self._partner_pricelists()

    def _partner_pricelists(self):
        """Customer price list of the partner (6.1 ir_property property_product_pricelist)."""
        rows = self.etl.rows(
            """SELECT res_id, value_reference FROM ir_property
               WHERE name = 'property_product_pricelist' AND res_id LIKE 'res.partner,%%' AND value_reference LIKE 'product.pricelist,%%'"""
        )
        by_list = defaultdict(list)
        for row in rows:
            partner = self.etl.new_id("res_partner", int(row["res_id"].split(",")[1]))
            pricelist = self.etl.new_id("product_pricelist", int(row["value_reference"].split(",")[1]))
            if partner and pricelist:
                by_list[pricelist].append(partner)
        Partner = self.env["res.partner"].with_context(**QUIET, active_test=False)
        for pricelist, partners in by_list.items():
            records = Partner.browse(partners).filtered(lambda p, pl=pricelist: p.property_product_pricelist.id != pl)
            if records:
                records.write({"property_product_pricelist": pricelist})

    # =============================================================== kits
    def _kits(self):
        """6.1 sale_bom kits → 19 kit BoMs (phantom), so the deliveries of the components count on the kit line.

        6.1 has no production (0 manufacturing orders): the 13 «normal» heads are kits sold the same way.
        """
        heads = self.etl.rows("SELECT * FROM mrp_bom WHERE bom_id IS NULL ORDER BY id")
        todo = [h for h in heads if not self.etl.new_id("mrp_bom", h["id"])]
        if not todo:
            return
        components = defaultdict(list)
        for row in self.etl.rows("SELECT * FROM mrp_bom WHERE bom_id = ANY(%s) ORDER BY bom_id, sequence, id", ([h["id"] for h in todo],)):
            components[row["bom_id"]].append(row)
        Product = self.env["product.product"].with_context(active_test=False)
        items = []
        for head in todo:
            product = Product.browse(self.etl.new_id("product_variant", head["product_id"]))
            if not product:
                self.etl.issue("kit_skipped", "mrp_bom", head["id"], head["name"], "prodotto del kit non migrato")
                continue
            lines = []
            for comp in components.get(head["id"], []):
                comp_product = self.etl.new_id("product_variant", comp["product_id"])
                if not comp_product:
                    self.etl.issue("kit_component_skipped", "mrp_bom", comp["id"], head["name"], f"componente 6.1 {comp['product_id']} non migrato")
                    continue
                lines.append(Command.create({
                    "product_id": comp_product,
                    "product_qty": float(comp["product_qty"] or 0),
                    "product_uom_id": self.etl.new_id("product_uom", comp["product_uom"]) or Product.browse(comp_product).uom_id.id,
                    "sequence": comp["sequence"] or 10,
                }))
            if not lines:
                self.etl.issue("kit_skipped", "mrp_bom", head["id"], head["name"], "kit senza componenti")
                continue
            if head["type"] != "phantom":
                self.etl.issue("kit_from_normal_bom", "mrp_bom", head["id"], head["name"], "distinta «normale» in 6.1, usata come kit di vendita: importata come kit")
            items.append((head["id"], {
                "product_tmpl_id": product.product_tmpl_id.id,
                "product_id": product.id,
                "product_qty": float(head["product_qty"] or 1),
                "product_uom_id": self.etl.new_id("product_uom", head["product_uom"]) or product.uom_id.id,
                "type": "phantom",
                "code": _clean(head["code"]),
                "active": bool(head["active"]),
                "bom_line_ids": lines,
            }))
        for start in range(0, len(items), BATCH):
            self.etl.create_batch("mrp_bom", "mrp.bom", items[start:start + BATCH], context=QUIET)

    # ============================================================== orders
    def _order_vals(self, order, lines, line_taxes):
        label = order["name"]
        partner = self.etl.new_id("res_partner", order["partner_id"])
        if not partner:
            return None, []
        invoice = self.etl.new_id("res_partner_address", order["partner_invoice_id"]) or partner
        shipping = self.etl.new_id("res_partner_address", order["partner_shipping_id"]) or partner
        if order["state"] not in STATES:
            self.etl.issue("unknown_state", "sale_order", order["id"], label, f"stato 6.1 {order['state']!r} importato come bozza")
        fiscal_position = self.fiscal_positions.get(order["fiscal_position"], False)
        if order["fiscal_position"] and not fiscal_position:
            self.etl.issue("fiscal_position_unmapped", "sale_order", order["id"], label,
                           f"posizione fiscale 6.1 «{self.fp61[order['fiscal_position']]}» senza equivalente 19: lasciata vuota (le imposte di riga sono quelle 6.1)")
        condition = self.conditions.get(order["carriage_condition_id"], False)
        if order["carriage_condition_id"] and not condition:
            self.etl.issue("transport_condition_unmapped", "sale_order", order["id"], label,
                           f"resa 6.1 «{self.conditions61.get(order['carriage_condition_id'])}» senza equivalente 19")
        appearance = self.appearances.get(order["goods_description_id"], False)
        if order["goods_description_id"] and not appearance:
            self.etl.issue("goods_appearance_unmapped", "sale_order", order["id"], label,
                           f"aspetto dei beni 6.1 «{self.appearances61.get(order['goods_description_id'])}» senza equivalente 19")
        pricelist = self.etl.new_id("product_pricelist", order["pricelist_id"])
        order_lines, olds = [], []
        for line in lines:
            vals = self._line_vals(order, line, line_taxes.get(line["id"], []))
            vals["sequence"] = 10 * (len(order_lines) + 1)  # 6.1 order: option, sequence, id
            order_lines.append(Command.create(vals))
            olds.append(line["id"])
        vals = {
            "name": order["name"],
            "partner_id": partner,
            "partner_invoice_id": invoice,
            "partner_shipping_id": shipping,
            "pricelist_id": pricelist,
            "date_order": _at_midnight(order["date_order"]),
            "validity_date": order["validity"] or False,
            "commitment_date": _at_midnight(order["minimum_planned_date"]),
            "client_order_ref": _clean(order["client_order_ref"]),
            "origin": _clean(order["origin"]),
            "user_id": self.etl.new_id("res_users", order["user_id"]),
            "team_id": self._team(order["shop_id"]),
            "type_id": shop_order_type(self.etl, order["shop_id"], self._team(order["shop_id"])),
            "payment_term_id": self.etl.new_id("account_payment_term", order["payment_term"]),
            "fiscal_position_id": fiscal_position,
            "note": plaintext2html(order["note"]) if _clean(order["note"]) else False,
            "l10n_it_cig": _clean(order["cig"]),
            "l10n_it_cup": _clean(order["cup"]),
            "default_transport_condition_id": condition,
            "default_goods_appearance_id": appearance,
            "convention_code": _clean(order["codice_commessa_convenzione"]),
            "contact_partner_id": self.etl.new_id("res_partner_address_contact", order["contact_id"]),
            "delivery_days": order["day_delivery"] or 0,
            "legacy_state": order["state"] if order["state"] in STATES else False,
            "is_legacy_archived": order["active"] is False,
            "order_line": order_lines,
        }
        if not pricelist:
            vals.pop("pricelist_id")
            self.etl.issue("pricelist_unmapped", "sale_order", order["id"], label, f"listino 6.1 {order['pricelist_id']} non migrato: listino del cliente")
        return vals, olds

    def _line_vals(self, order, line, old_taxes):
        label = order["name"]
        product = self.etl.new_id("product_variant", line["product_id"])
        name = (line["name"] or "").strip() or "/"
        notes = (line["notes"] or "").strip()
        if notes and notes not in name:
            name = f"{name}\n{notes}"  # 6.1 line notes are printed under the line: 19 has the description only
        qty = float(line["product_uom_qty"] or 0)
        price = float(line["price_unit"] or 0)
        if not product:
            match = CODE.match(line["name"] or "")
            if match:
                found = self.env["product.product"].with_context(active_test=False).search([("default_code", "=", match.group(1).strip())])
                product = found.id if len(found) == 1 else False
                if product:
                    self.etl.issue("product_from_code", "sale_order_line", line["id"], label, f"prodotto dedotto dal codice nella descrizione «{name[:60]}»")
            if not product and not (qty and price):
                # why: 19 forbids quantity and price on a note line; 6.1 descriptive lines carry no amount
                return {"display_type": "line_note", "name": name if not qty else f"{name} — {qty:g}", "product_uom_qty": 0, "price_unit": 0}
            if not product:
                product = self.no_product
                self.etl.issue("line_without_product", "sale_order_line", line["id"], label,
                               f"riga con importo senza prodotto in 6.1 ({qty:g} × {price:.2f}): portata sul prodotto archiviato «Line without product (OpenERP 6.1)»")
        uom = self.etl.line_uom(line["product_uom"], line["product_id"], product)
        return {
            "product_id": product,
            "name": name,
            "product_uom_qty": qty,
            "product_uom_id": uom,
            "price_unit": price,
            "discount": float(line["discount"] or 0),
            # explicit, also when empty (68 lines without tax in 6.1): otherwise 19 takes the product taxes
            "tax_ids": [Command.set(self.taxes.line_taxes("sale", old_taxes).ids)],
            "multiple_discount": _clean(line["string_discount"]),
            "quote_option": line["option"] if line["option"] in ("0", "1", "2", "3", "4") else False,
            "is_free": bool(line["is_free"]),
            "preferred_supplier_id": self.etl.new_id("res_partner", line["supplier_id"]),
            "legacy_cost_price": float(line["purchase_price"] or 0),
        }

    def _create(self, chunk, lines, line_taxes):
        created = {}
        line_pairs = []
        for order in chunk:
            vals, olds = self._order_vals(order, lines[order["id"]], line_taxes)
            if vals is None:
                self.etl.issue("order_skipped", "sale_order", order["id"], order["name"], f"cliente 6.1 {order['partner_id']} non migrato")
                continue
            try:
                with self.env.cr.savepoint():
                    record = self.etl.create_batch("sale_order", "sale.order", [(order["id"], vals)], context=QUIET)
            except (UserError, ValidationError) as error:
                self.etl.id_map("sale_order").pop(order["id"], None)
                self.etl.issue("order_skipped", "sale_order", order["id"], order["name"], str(error).splitlines()[0][:200])
                continue
            created[order["id"]] = (order, record)
            for old, new in zip(olds, record.order_line.sorted("id")):
                line_pairs.append((old, new.id))
        if not created:
            return
        self.etl.bind("sale_order_line", "sale.order.line", line_pairs)
        self.etl.bind("temp_sale_order", "sale.order", [(o["temp_id"], r.id) for o, r in created.values() if o["temp_id"]])
        self.etl.bind("repair_sale_order", "sale.order", [(o["quote_id"], r.id) for o, r in created.values() if o["quote_id"]])
        self._write_states(created)
        self._link_invoices([old for old, _new in line_pairs])
        self._notes(created)
        self.env.flush_all()
        # restamp: states and invoice links recompute stored fields and rewrite write_date
        self.etl.stamp("sale_order", "sale.order", [(old, rec.id) for old, (_o, rec) in created.items()])
        self.etl.stamp("sale_order_line", "sale.order.line", line_pairs)
        self._compare(created)

    def _write_states(self, created):
        """Write the 6.1 final state without the 19 confirmation.

        why: ``action_confirm`` and lines created on a confirmed order launch procurements (pickings), field service
        orders, projects and mails. The state is written in SQL, then ``modified()`` recomputes what depends on it
        (line state, invoice status, quantities to invoice) through the ORM.
        """
        values = []
        for old, (order, record) in created.items():
            state, locked = STATES.get(order["state"], ("draft", False))
            if state != "draft" or locked:
                values.append((record.id, state, locked))
        if not values:
            return
        self.env.flush_all()
        self._execute_values(
            "UPDATE sale_order AS s SET state = v.state, locked = v.locked FROM (VALUES %s) AS v(id, state, locked) WHERE s.id = v.id",
            values,
        )
        orders = self.env["sale.order"].browse([v[0] for v in values])
        orders.invalidate_recordset(["state", "locked"])
        orders.modified(["state", "locked"])
        self.env.flush_all()

    def _execute_values(self, sql, values):
        if values:
            psycopg2.extras.execute_values(self.env.cr._obj, sql, values)

    # ======================================================= invoice links
    def _invoice_lines(self, invoice_ids):
        """{6.1 account_invoice_line id: 19 account.move.line id} for the given 6.1 invoices.

        The invoices step creates the 19 product lines in the 6.1 order (sequence, id) and binds only the invoice:
        lines are paired by position, and only when count and products agree.
        """
        result = {}
        old_lines = defaultdict(list)
        for row in self.etl.rows(
            "SELECT id, invoice_id, product_id FROM account_invoice_line WHERE invoice_id = ANY(%s) ORDER BY invoice_id, sequence, id",
            (list(invoice_ids),),
        ):
            old_lines[row["invoice_id"]].append(row)
        moves = {old: self.etl.new_id("account_invoice", old) for old in invoice_ids}
        new_lines = defaultdict(list)
        move_types = {}
        self.env.cr.execute(
            """SELECT l.move_id, l.id, l.product_id, m.move_type FROM account_move_line l JOIN account_move m ON m.id = l.move_id
               WHERE l.move_id = ANY(%s) AND l.display_type = 'product' AND coalesce(l.name, '') <> %s ORDER BY l.move_id, l.id""",
            ([m for m in moves.values() if m], ALIGN_LINE),
        )
        for move_id, line_id, product_id, move_type in self.env.cr.fetchall():
            new_lines[move_id].append((line_id, product_id))
            move_types[move_id] = move_type
        products = self.etl.id_map("product_variant")
        self.unpaired = {}
        for old, move in moves.items():
            olds, news = old_lines.get(old, []), new_lines.get(move, [])
            if not move:
                self.unpaired[old] = "fattura non migrata"
            elif move_types.get(move) == "entry":
                self.unpaired[old] = "fattura importata come scrittura contabile"
            elif len(olds) == len(news) and all(products.get(o["product_id"], False) == (n[1] or False) for o, n in zip(olds, news)):
                result.update({o["id"]: n[0] for o, n in zip(olds, news)})
            else:
                # 19 has fewer lines (a 6.1 line became the receivable line in the invoices step): walk both lists
                # in order and pair only lines with the same product; the 6.1 lines left over stay unlinked
                self.unpaired[old] = "riga mancante nella fattura 19 (righe appaiate per prodotto, nell'ordine)"
                index = 0
                for o in olds:
                    if index < len(news) and products.get(o["product_id"], False) == (news[index][1] or False):
                        result[o["id"]] = news[index][0]
                        index += 1
        return result

    def _link_invoices(self, old_line_ids):
        if not old_line_ids:
            return
        rel = self.etl.rows(
            """SELECT r.order_line_id, r.invoice_id AS invoice_line_id, il.invoice_id, i.number
               FROM sale_order_line_invoice_rel r JOIN account_invoice_line il ON il.id = r.invoice_id
               JOIN account_invoice i ON i.id = il.invoice_id
               WHERE r.order_line_id = ANY(%s) ORDER BY r.order_line_id, r.invoice_id""",
            (old_line_ids,),
        )
        if not rel:
            return
        invoice_lines = self._invoice_lines({r["invoice_id"] for r in rel})
        so_lines = self.etl.id_map("sale_order_line")
        pairs = []
        for r in rel:
            aml = invoice_lines.get(r["invoice_line_id"])
            if not aml:
                self.etl.issue("invoice_line_unlinked", "sale_order_line", r["order_line_id"], r["number"] or "",
                               f"riga d'ordine non legata alla fattura: {self.unpaired.get(r['invoice_id'], 'riga fattura non trovata')}")
                continue
            pairs.append((so_lines[r["order_line_id"]], aml))
        if not pairs:
            return
        self.env.flush_all()
        # why: SQL on the relation, then modified(): writing invoice_lines on a confirmed line would go through
        # sale.order.line.write (protected fields, stock rules); the recompute of qty_invoiced is the same
        self._execute_values(
            "INSERT INTO sale_order_line_invoice_rel (order_line_id, invoice_line_id) VALUES %s ON CONFLICT DO NOTHING", pairs)
        lines = self.env["sale.order.line"].browse({p[0] for p in pairs})
        lines.invalidate_recordset(["invoice_lines"])
        lines.modified(["invoice_lines"])
        self.env.flush_all()

    # ============================================================== notes
    def _notes(self, created):
        """Old versions (sale_order_version) not imported → a note on the order that replaced them."""
        imported = self.etl.id_map("sale_order")
        heads = {old: rec for old, (order, rec) in created.items() if order["sale_version_id"] or order["revision_note"]}
        if not heads:
            return
        chain = {}
        for old, (order, _rec) in created.items():
            if old in heads:
                chain[old] = []
                prev = order["sale_version_id"]
                seen = set()
                while prev and prev not in imported and prev not in seen:
                    seen.add(prev)
                    chain[old].append(prev)
                    prev = self._prev_of(prev)
        prev_ids = {p for ids in chain.values() for p in ids}
        prevs = {r["id"]: r for r in self.etl.rows(
            """SELECT so.id, so.name, so.state, so.date_order, so.amount_untaxed, so.amount_total, so.revision_note, so.write_date,
                      CASE WHEN r.id IS NOT NULL THEN 'preventivo di riparazione' WHEN t.id IS NOT NULL THEN 'consuntivo' ELSE 'ordine' END AS kind
               FROM sale_order so LEFT JOIN repair_sale_order r ON r.sale_order_id = so.id LEFT JOIN temp_sale_order t ON t.sale_order_id = so.id
               WHERE so.id = ANY(%s)""", (list(prev_ids),))} if prev_ids else {}
        bodies, dates = {}, {}
        for old, rec in heads.items():
            order = created[old][0]
            parts = []
            if _clean(order["revision_note"]):
                parts.append(Markup("<p>Nota di revisione 6.1: %s</p>") % order["revision_note"])
            for prev_id in chain.get(old, []):
                p = prevs.get(prev_id)
                if not p:
                    continue
                text = escape(f"{p['kind'].capitalize()} {p['name']} del {p['date_order']:%d/%m/%Y}, stato «{STATE_LABELS.get(p['state'], p['state'])}», "
                              f"imponibile {_money(p['amount_untaxed'])} €, totale {_money(p['amount_total'])} €")
                if _clean(p["revision_note"]):
                    text += escape(f"; nota di revisione: {p['revision_note']}")
                parts.append(Markup("<li>%s</li>") % text)
            if not parts:
                continue
            versions = [x for x in parts if str(x).startswith("<li>")]
            body = Markup("").join(x for x in parts if not str(x).startswith("<li>"))
            if versions:
                body += Markup("<p>Versioni precedenti in OpenERP 6.1 (non importate come ordini):</p><ul>%s</ul>") % Markup("").join(versions)
            bodies[rec.id] = body
            dates[rec.id] = order["create_date"]
        if not bodies:
            return
        records = self.env["sale.order"].browse(list(bodies)).with_context(**QUIET)
        messages = records._message_log_batch(bodies=bodies, message_type="comment")
        # the note keeps the date of the 6.1 version it describes, not the day of the migration
        self._execute_values(
            "UPDATE mail_message AS m SET date = v.d FROM (VALUES %s) AS v(id, d) WHERE m.id = v.id",
            [(m.id, dates[m.res_id]) for m in messages if dates.get(m.res_id)],
        )

    def _prev_of(self, old_id):
        if not hasattr(self, "_versions"):
            self._versions = {r["id"]: r["sale_version_id"] for r in self.etl.rows("SELECT id, sale_version_id FROM sale_order WHERE sale_version_id IS NOT NULL")}
        return self._versions.get(old_id)

    # ============================================================ compare
    def _compare(self, created):
        for old, (order, rec) in created.items():
            diffs = {}
            for label, a, b in (("imponibile", order["amount_untaxed"], rec.amount_untaxed), ("totale", order["amount_total"], rec.amount_total)):
                d = round(float(b or 0) - float(a or 0), 2)
                if abs(d) >= 0.01:
                    diffs[label] = d
            if diffs:
                self.etl.issue("document_total_differs", "sale_order", old, order["name"], "; ".join(f"{k} 19−6.1 = {v:+.2f}" for k, v in diffs.items()))

    def _verify(self):
        """Counts by state and totals per document, 6.1 vs 19, for every order migrated so far (all years)."""
        mapping = self.etl.id_map("sale_order")
        if not mapping:
            return
        self.env.flush_all()
        # 6.1 invoices tied to the order only (advances, manual invoices): 19 links an invoice through its lines
        for row in self.etl.rows(
            """SELECT r.order_id, so.name, i.number FROM sale_order_invoice_rel r JOIN sale_order so ON so.id = r.order_id
               JOIN account_invoice i ON i.id = r.invoice_id WHERE r.order_id = ANY(%s) AND NOT EXISTS (
                 SELECT 1 FROM sale_order_line l JOIN sale_order_line_invoice_rel x ON x.order_line_id = l.id
                 JOIN account_invoice_line il ON il.id = x.invoice_id WHERE l.order_id = r.order_id AND il.invoice_id = r.invoice_id)""",
            (list(mapping),),
        ):
            self.etl.issue("invoice_order_level_only", "sale_order", row["order_id"], row["name"],
                           f"fattura {row['number']} legata in 6.1 all'ordine e non alle righe: in 19 non risulta tra le fatture dell'ordine (resta l'origine sulla fattura)")
        src = {r["id"]: r for r in self.etl.rows(
            """SELECT so.id, so.name, so.state, so.amount_untaxed, so.amount_total,
                      CASE WHEN t.id IS NOT NULL THEN 'temp' WHEN r.id IS NOT NULL THEN 'repair' ELSE 'sale' END AS kind
               FROM sale_order so LEFT JOIN temp_sale_order t ON t.sale_order_id = so.id LEFT JOIN repair_sale_order r ON r.sale_order_id = so.id
               WHERE so.id = ANY(%s)""", (list(mapping),))}
        self.env.cr.execute("SELECT id, name, state, locked, amount_untaxed, amount_total, invoice_status FROM sale_order WHERE id = ANY(%s)",
                            (list(mapping.values()),))
        dst = {r[0]: r for r in self.env.cr.fetchall()}
        report_dir = self.etl.options.get("report_dir")
        os.makedirs(report_dir, exist_ok=True)
        name = "sales_verify.tsv" if self.commit else "sales_verify_dryrun.tsv"
        counts = defaultdict(lambda: [0, 0.0, 0.0])
        rows = []
        for old, new in mapping.items():
            s, d = src.get(old), dst.get(new)
            if not s or not d:
                continue
            key = (s["kind"], s["state"], d[2], d[3])
            counts[key][0] += 1
            counts[key][1] += float(s["amount_total"] or 0)
            counts[key][2] += float(d[5] or 0)
            du = round(float(d[4] or 0) - float(s["amount_untaxed"] or 0), 2)
            dt = round(float(d[5] or 0) - float(s["amount_total"] or 0), 2)
            if abs(du) >= 0.01 or abs(dt) >= 0.01:
                rows.append([s["kind"], old, s["name"], s["state"], d[2], f"{float(s['amount_untaxed'] or 0):.2f}", f"{float(d[4] or 0):.2f}",
                             f"{du:+.2f}", f"{float(s['amount_total'] or 0):.2f}", f"{float(d[5] or 0):.2f}", f"{dt:+.2f}"])
        with open(os.path.join(report_dir, name), "w", newline="") as fh:
            writer = csv.writer(fh, delimiter="\t")
            writer.writerow(["# conteggi", "tipo 6.1", "stato 6.1", "stato 19", "bloccato", "documenti", "totale 6.1", "totale 19"])
            for (kind, s61, s19, locked), (n, t61, t19) in sorted(counts.items()):
                writer.writerow(["count", kind, s61, s19, locked, n, f"{t61:.2f}", f"{t19:.2f}"])
            writer.writerow([])
            writer.writerow(["tipo 6.1", "id 6.1", "numero", "stato 6.1", "stato 19", "imponibile 6.1", "imponibile 19", "diff",
                             "totale 6.1", "totale 19", "diff"])
            writer.writerows(sorted(rows, key=lambda r: abs(float(r[10])), reverse=True))
        _logger.info("sales verify: %s orders, %s with a different total → %s", len(mapping), len(rows), name)
