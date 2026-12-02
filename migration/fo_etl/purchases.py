"""Step «purchases»: the 6.1 purchase orders as 19 purchase orders, with lines, taxes and the links to the vendor bills.

6.1 shape (measured on the 01/12/2026 dump): 13.655 orders, 30.136 lines, all EUR, 2015 → 2026.
States: draft 7.288, done 5.814, cancel 287, approved 199, except_picking 67 (no «sent», no «confirmed»).
Fields really used: origin 11.237, fiscal position 13.602, payment term 13.000, validator 6.156, notes 1.114,
carrier 1.762, carriage condition 3.326, shop 13.648, partner_ref 40, dest_address 8; line discount ≠ 0 on 17.036
lines (27 cascades «40+20», whose effective discount 6.1 already stored), line notes on 3.967 lines.
Not used: requisition_id, incoterm, analytic account, purchase_order_request (0 rows each).

How
- the order is created as an RFQ and its final state (purchase / cancel, locked) is written after: no
  ``button_confirm``, so 19 makes no receipt, no vendor price list row and no mail; the pickings step brings the 6.1
  receipts;
- 6.1 «done» is 19 «purchase» locked, «approved» and «except_picking» are «purchase» still open;
- lines keep the 6.1 price, discount, taxes (TaxStep.line_taxes) and planned date; 19 computes the totals;
- every line is bound as ``purchase_order_line_<id>`` (the pickings step reads it for ``stock.move.purchase_line_id``);
- ``purchase_order_line_invoice_rel`` → ``account.move.line.purchase_line_id``, so «Billed Qty» is the 6.1 one;
- every order is compared with 6.1 (untaxed, total): differences are issues «total_differs», nothing forced.

Run per year (``--year 2016``); a run without ``--year`` imports what is left and writes the full verification
in ``etl_reports/purchases_verify.tsv``.
"""

import csv
import logging
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, time

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tools import plaintext2html

from .common import QUIET
from .taxes import TaxStep

_logger = logging.getLogger("fo_etl")

BATCH = 200
# 6.1 state → (19 state, locked)
STATES = {
    "draft": ("draft", False),
    "approved": ("purchase", False),
    "except_picking": ("purchase", False),
    "done": ("purchase", True),
    "cancel": ("cancel", False),
}
# 6.1 fiscal position → 19 fiscal position (l10n_it standard), by name
FISCAL_POSITIONS = {
    "Italia": "Nazionale",
    "Regime Extra CEE Autofattura": "Importazione/Esportazione",
    "Regime Intra CEE acquisti TD17": "Intra-Comunitario",
}
# 6.1 stock.picking.carriage_condition → l10n_it_delivery_note transport condition
TRANSPORT_CONDITIONS = {
    "FREEPORT": "l10n_it_delivery_note.transport_condition_PF",
    "CARRIAGE": "l10n_it_delivery_note.transport_condition_PA",
    "CHARGED ON INVOICE": "l10n_it_delivery_note.transport_condition_PAF",
}
ALIGN_LINE = "Allineamento alla scrittura 6.1"  # name of the lines invoices._align adds: not 6.1 invoice lines
CODE = re.compile(r"^\s*\[([^\]]+)\]")


def _clean(value):
    value = (value or "").strip()
    return value or False


def _at_midnight(day):
    return datetime.combine(day, time()) if day else False


class PurchaseStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.taxes = TaxStep(etl)
        self.year = etl.options.get("year")
        self.receipts = self.env["stock.picking.type"].search(
            [("code", "=", "incoming"), ("company_id", "=", self.env.company.id)], order="sequence, id", limit=1)

    # ------------------------------------------------------------ reference data
    def _references(self):
        fp61 = {r["id"]: r["name"] for r in self.etl.rows("SELECT id, name FROM account_fiscal_position")}
        Fp = self.env["account.fiscal.position"].with_context(lang="it_IT")
        self.fiscal_positions = {}
        for old, name in fp61.items():
            target = FISCAL_POSITIONS.get(name)
            self.fiscal_positions[old] = Fp.search([("name", "=", target)], limit=1).id if target else False
        self.fp61 = fp61
        self.carriers = {
            r["id"]: (self.etl.new_id("res_partner", r["partner_id"]), r["name"])
            for r in self.etl.rows("SELECT id, name, partner_id FROM delivery_carrier")
        }
        self.conditions = {
            r["id"]: self.env.ref(TRANSPORT_CONDITIONS[r["name"]]).id if r["name"] in TRANSPORT_CONDITIONS else False
            for r in self.etl.rows("SELECT id, name FROM stock_picking_carriage_condition")
        }
        self.locations = {r["id"]: r["name"] for r in self.etl.rows("SELECT id, name FROM stock_location")}
        self.payment_terms = {r["id"]: r["name"] for r in self.etl.rows("SELECT id, name FROM account_payment_term")}

    def _team(self, shop_id):
        """6.1 sale.shop (Vendite / Me.Pa. / Assistenza) → crm.team bound as ``sale_shop_<id>``, shared with the sales step."""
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

    def _product_from_code(self, line):
        """A 6.1 line without product: the product is deduced from the «[code]» its description starts with."""
        match = CODE.match(line["name"] or "")
        if not match:
            return False
        product = self.env["product.product"].with_context(active_test=False).search([("default_code", "=", match.group(1).strip())])
        return product.id if len(product) == 1 else False

    # ------------------------------------------------------------------- run
    def run(self):
        self._references()
        self.missing_terms = Counter()
        where = "WHERE extract(year FROM o.date_order) = %s" if self.year else ""
        params = (self.year,) if self.year else None
        orders = self.etl.rows(f"SELECT o.* FROM purchase_order o {where} ORDER BY o.date_order, o.id", params)
        self.scope = [o["id"] for o in orders]
        done = self.etl.id_map("purchase_order")
        todo = [o for o in orders if o["id"] not in done]
        _logger.info("purchases %s: %s orders, %s to import", self.year or "all", len(orders), len(todo))
        if todo:
            ids = [o["id"] for o in todo]
            lines = defaultdict(list)
            for line in self.etl.rows("SELECT * FROM purchase_order_line WHERE order_id = ANY(%s) ORDER BY order_id, id", (ids,)):
                lines[line["order_id"]].append(line)
            line_taxes = defaultdict(list)
            for row in self.etl.rows(
                "SELECT t.ord_id, t.tax_id FROM purchase_order_taxe t JOIN purchase_order_line l ON l.id = t.ord_id WHERE l.order_id = ANY(%s)",
                (ids,),
            ):
                line_taxes[row["ord_id"]].append(row["tax_id"])
            for start in range(0, len(todo), BATCH):
                chunk = todo[start:start + BATCH]
                self._create(chunk, lines, line_taxes)
                if self.etl.options.get("commit"):
                    self.env.cr.commit()  # one batch at a time: a re-run resumes after the last committed batch
                _logger.info("purchases %s: %s/%s", self.year or "all", start + len(chunk), len(todo))
        for term, count in self.missing_terms.items():
            self.etl.issue("payment_term_unmapped", "account_payment_term", term, term, f"{count} ordini senza termine di pagamento in 19")
        self._verify(orders)

    # ----------------------------------------------------------------- build
    def _order_vals(self, order, lines, line_taxes):
        state, locked = STATES.get(order["state"], ("draft", False))
        label = order["name"]
        partner = self.etl.new_id("res_partner_address", order["partner_address_id"]) or self.etl.new_id("res_partner", order["partner_id"])
        if not partner:
            return None, [], None
        if order["state"] not in STATES:
            self.etl.issue("unknown_state", "purchase_order", order["id"], label, f"stato 6.1 {order['state']!r} importato come bozza")
        if order["state"] == "except_picking":
            self.etl.issue("state_adapted", "purchase_order", order["id"], label, "6.1 «eccezione di spedizione»: in 19 ordine confermato, non bloccato")
        if order["active"] is False:
            self.etl.issue("archived_in_61", "purchase_order", order["id"], label,
                           f"ordine archiviato in 6.1 (stato {order['state']}): in 19 gli ordini non si archiviano, resta visibile")
        fiscal_position = self.fiscal_positions.get(order["fiscal_position"], False)
        if order["fiscal_position"] and not fiscal_position:
            self.etl.issue("fiscal_position_unmapped", "purchase_order", order["id"], label,
                           f"posizione fiscale 6.1 «{self.fp61[order['fiscal_position']]}» senza equivalente 19: lasciata vuota (le imposte di riga sono quelle 6.1)")
        payment_term = self.etl.new_id("account_payment_term", order["payment_term"])
        if order["payment_term"] and not payment_term:
            # one issue per order would be 13.000 rows: counted in the verification, named here only once per term
            self.missing_terms[self.payment_terms.get(order["payment_term"], order["payment_term"])] += 1
        if self.locations.get(order["location_id"]) != "Stock":
            self.etl.issue("destination_location", "purchase_order", order["id"], label,
                           f"destinazione 6.1 «{self.locations.get(order['location_id'])}» (consegna diretta?): in 19 tipo operazione Ricezioni")
        if _clean(order["delivery_address"]):
            self.etl.issue("delivery_address_text", "purchase_order", order["id"], label,
                           f"indirizzo di consegna in testo libero non portato: {order['delivery_address'][:120]!r}")
        carrier_partner, carrier_name = self.carriers.get(order["carrier_id"], (False, None))
        if order["carrier_id"] and not carrier_partner:
            self.etl.issue("carrier_unmapped", "purchase_order", order["id"], label, f"vettore 6.1 {carrier_name} senza partner migrato")
        order_lines, olds = [], []
        for line in lines:
            vals = self._line_vals(order, line, line_taxes.get(line["id"], []))
            order_lines.append(Command.create(vals))
            olds.append(line["id"] if not vals.get("display_type") else None)
        vals = {
            "name": order["name"],
            "partner_id": partner,
            "partner_ref": _clean(order["partner_ref"]),
            "origin": _clean(order["origin"]),
            "date_order": _at_midnight(order["date_order"]),
            "date_approve": _at_midnight(order["date_approve"] or (order["date_order"] if state == "purchase" else None)),
            "user_id": self.etl.new_id("res_users", order["user_id"]),
            "approver_id": self.etl.new_id("res_users", order["validator"]),
            "dest_address_id": self.etl.new_id("res_partner_address", order["dest_address_id"]),
            "fiscal_position_id": fiscal_position,
            "payment_term_id": payment_term,
            "picking_type_id": self.receipts.id,
            "currency_id": self.env.company.currency_id.id,
            "note": plaintext2html(order["notes"]) if _clean(order["notes"]) else False,
            "team_id": self._team(order["shop_id"]),
            "carrier_partner_id": carrier_partner,
            "transport_condition_id": self.conditions.get(order["carriage_condition_id"], False),
            "order_line": order_lines,
        }
        return vals, olds, {"state": state, "locked": locked}

    def _line_vals(self, order, line, old_taxes):
        label = order["name"]
        product = self.etl.new_id("product_variant", line["product_id"])
        name = (line["name"] or "").strip() or "/"
        notes = (line["notes"] or "").strip()
        if notes and notes not in name:
            name = f"{name}\n{notes}"  # 6.1 line notes: 19 has no separate field, they stay in the description
        if not product:
            product = self._product_from_code(line)
            if product:
                self.etl.issue("product_from_code", "purchase_order_line", line["id"], label,
                               f"riga senza prodotto in 6.1: prodotto dedotto dal codice nella descrizione «{name[:60]}»")
            else:
                self.etl.issue("line_as_note", "purchase_order_line", line["id"], label,
                               f"riga senza prodotto (6.1 prodotto {line['product_id']}): portata come nota, importo {float(line['product_qty']) * float(line['price_unit']):.2f} fuori dal totale")
                return {"display_type": "line_note", "name": f"{name} — {line['product_qty']} × {line['price_unit']}", "product_qty": 0}
        if line["string_discount"] and re.search(r"[^0-9., ]", line["string_discount"]):
            self.etl.issue("cascade_discount", "purchase_order_line", line["id"], label,
                           f"sconto a cascata 6.1 «{line['string_discount']}» portato come sconto effettivo {line['discount']}%")
        return {
            "product_id": product,
            "name": name,
            "product_qty": float(line["product_qty"] or 0),
            "product_uom_id": self.etl.line_uom(line["product_uom"], line["product_id"], product),
            "price_unit": float(line["price_unit"] or 0),
            "discount": float(line["discount"] or 0),
            # explicit, also when empty (75 lines without tax in 6.1): otherwise 19 takes the product taxes
            "tax_ids": [Command.set(self.taxes.line_taxes("purchase", old_taxes).ids)],
            "date_planned": _at_midnight(line["date_planned"] or order["minimum_planned_date"] or order["date_order"]),
        }

    def _create(self, chunk, lines, line_taxes):
        created = {}
        line_pairs = []
        for order in chunk:
            vals, olds, final = self._order_vals(order, lines[order["id"]], line_taxes)
            if vals is None:
                self.etl.issue("order_skipped", "purchase_order", order["id"], order["name"], "fornitore non migrato")
                continue
            try:
                with self.env.cr.savepoint():
                    record = self.etl.create_batch("purchase_order", "purchase.order", [(order["id"], vals)], context=QUIET)
                    # why: created as an RFQ, then the final state is written. Not button_confirm, which makes receipts,
                    # vendor price list rows and mails; and not created as «purchase», because 19 then treats every
                    # line as added to a confirmed order: a receipt per order and an «Extra line» message per line
                    # (seen on the first 2015 run: 387 receipts, 1.293 messages, purged). Receipts come from the pickings step.
                    if final["state"] != "draft" or final["locked"]:
                        record.with_context(**QUIET).write(final)
            except (UserError, ValidationError) as error:
                self.etl.id_map("purchase_order").pop(order["id"], None)
                self.etl.issue("order_skipped", "purchase_order", order["id"], order["name"], str(error).splitlines()[0][:200])
                continue
            created[order["id"]] = record
            for old, new in zip(olds, record.order_line.sorted("id")):
                if old:
                    line_pairs.append((old, new.id))
        self.etl.bind("purchase_order_line", "purchase.order.line", line_pairs)
        self._link_bills([old for old, _new in line_pairs])
        self.env.flush_all()
        # restamp: the bill links recompute stored fields and rewrite write_date
        self.etl.stamp("purchase_order", "purchase.order", [(old, rec.id) for old, rec in created.items()])
        self.etl.stamp("purchase_order_line", "purchase.order.line", line_pairs)

    # ------------------------------------------------------------ bill links
    def _bill_lines(self, invoice_ids):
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
        self.env.cr.execute(
            """SELECT l.move_id, l.id, l.product_id, m.move_type FROM account_move_line l JOIN account_move m ON m.id = l.move_id
               WHERE l.move_id = ANY(%s) AND l.display_type = 'product' AND coalesce(l.name, '') <> %s ORDER BY l.move_id, l.id""",
            ([m for m in moves.values() if m], ALIGN_LINE),
        )
        move_types = {}
        for move_id, line_id, product_id, move_type in self.env.cr.fetchall():
            new_lines[move_id].append((line_id, product_id))
            move_types[move_id] = move_type
        products = self.etl.id_map("product_variant")
        for old, move in moves.items():
            olds, news = old_lines.get(old, []), new_lines.get(move, [])
            if not move or move_types.get(move) == "entry" or len(olds) != len(news) or any(
                products.get(o["product_id"], False) != (n[1] or False) for o, n in zip(olds, news)
            ):
                self.unpaired_invoices.add(old)
                continue
            result.update({o["id"]: n[0] for o, n in zip(olds, news)})
        return result

    def _link_bills(self, old_line_ids):
        if not old_line_ids:
            return
        self.unpaired_invoices = set()
        rel = self.etl.rows(
            """SELECT r.order_line_id, r.invoice_id AS invoice_line_id, il.invoice_id, i.number, i.state
               FROM purchase_order_line_invoice_rel r JOIN account_invoice_line il ON il.id = r.invoice_id
               JOIN account_invoice i ON i.id = il.invoice_id
               WHERE r.order_line_id = ANY(%s) ORDER BY r.invoice_id, r.order_line_id""",
            (old_line_ids,),
        )
        if not rel:
            return
        bill_lines = self._bill_lines({r["invoice_id"] for r in rel})
        po_lines = self.etl.id_map("purchase_order_line")
        updates = {}
        for r in rel:
            aml = bill_lines.get(r["invoice_line_id"])
            if not aml:
                reason = "fattura non migrata" if not self.etl.new_id("account_invoice", r["invoice_id"]) else "righe della fattura 19 non appaiabili a quelle 6.1"
                self.etl.issue("bill_line_unlinked", "purchase_order_line", r["order_line_id"], r["number"] or "",
                               f"riga fattura 6.1 {r['invoice_line_id']} ({r['state']}): {reason}")
                continue
            if aml in updates:
                # 19 links a bill line to one order line: the first 6.1 order line keeps it
                self.etl.issue("bill_line_shared", "purchase_order_line", r["order_line_id"], r["number"] or "",
                               f"riga fattura 6.1 {r['invoice_line_id']} legata in 6.1 anche alla riga d'ordine {updates[aml][0]}: in 19 resta a quella")
                continue
            updates[aml] = (r["order_line_id"], po_lines[r["order_line_id"]])
        if not updates:
            return
        # why: SQL, not write(): an ORM write on the posted bill lines would rewrite their audit dates (the 6.1
        # history); only the link is set, then the billed quantities are recomputed through the ORM
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE account_move_line AS l SET purchase_line_id = v.pol FROM (SELECT unnest(%s) AS aml, unnest(%s) AS pol) AS v WHERE l.id = v.aml",
            (list(updates), [pol for _old, pol in updates.values()]),
        )
        self.env.invalidate_all()
        lines = self.env["purchase.order.line"].browse(sorted({pol for _old, pol in updates.values()}))
        lines.modified(["invoice_lines"])
        self.env.flush_all()

    # ---------------------------------------------------------- verification
    @staticmethod
    def _cause(du, dt, nlines):
        """6.1 rounds subtotal and tax line by line, 19 rounds once per order (the company setting, shared with the
        invoices): up to one cent per line is that rounding, anything more is a real difference."""
        if not du and not dt:
            return "lines_differ"
        if abs(du) <= 0.01 * max(nlines, 1) and abs(dt) <= 0.01 * max(nlines, 1):
            return "rounding_per_line_61"
        return "total_differs"

    def _verify(self, orders):
        """Counts per state and, order by order, 6.1 vs 19 amounts and billed lines → purchases[_<year>]_verify.tsv."""
        self.env.flush_all()
        ids = self.etl.id_map("purchase_order")
        new_ids = [ids[o["id"]] for o in orders if o["id"] in ids]
        self.env.cr.execute(
            """SELECT po.id, po.state, po.locked, po.amount_untaxed, po.amount_total,
                      (SELECT count(*) FROM purchase_order_line l WHERE l.order_id = po.id AND l.display_type IS NULL),
                      (SELECT count(*) FROM purchase_order_line l WHERE l.order_id = po.id
                          AND EXISTS (SELECT 1 FROM account_move_line a WHERE a.purchase_line_id = l.id))
               FROM purchase_order po WHERE po.id = ANY(%s)""",
            (new_ids,),
        )
        new = {r[0]: r[1:] for r in self.env.cr.fetchall()}
        billed61 = {r["order_id"]: r["n"] for r in self.etl.rows(
            """SELECT l.order_id, count(DISTINCT l.id) AS n FROM purchase_order_line l
               JOIN purchase_order_line_invoice_rel r ON r.order_line_id = l.id WHERE l.order_id = ANY(%s) GROUP BY 1""",
            ([o["id"] for o in orders],),
        )}
        lines61 = {r["order_id"]: r["n"] for r in self.etl.rows(
            "SELECT order_id, count(*) AS n FROM purchase_order_line WHERE order_id = ANY(%s) GROUP BY 1", ([o["id"] for o in orders],))}
        states = Counter()
        diffs = []
        totals = {"untaxed61": 0.0, "untaxed19": 0.0, "total61": 0.0, "total19": 0.0}
        for o in orders:
            rid = ids.get(o["id"])
            state19 = "missing"
            if rid in new:
                state, locked, untaxed, total, nlines, billed = new[rid]
                state19 = f"{state}{' locked' if locked else ''}"
                u61, t61 = float(o["amount_untaxed"] or 0), float(o["amount_total"] or 0)
                totals["untaxed61"] += u61
                totals["total61"] += t61
                totals["untaxed19"] += float(untaxed or 0)
                totals["total19"] += float(total or 0)
                du, dt = round(float(untaxed or 0) - u61, 2), round(float(total or 0) - t61, 2)
                if abs(du) >= 0.01 or abs(dt) >= 0.01 or nlines != lines61.get(o["id"], 0) or billed != billed61.get(o["id"], 0):
                    diffs.append([o["id"], o["name"], o["state"], state19, f"{u61:.2f}", f"{float(untaxed or 0):.2f}", f"{du:+.2f}",
                                  f"{t61:.2f}", f"{float(total or 0):.2f}", f"{dt:+.2f}", lines61.get(o["id"], 0), nlines,
                                  billed61.get(o["id"], 0), billed, self._cause(du, dt, nlines)])
            states[(o["state"], state19)] += 1
        report_dir = self.etl.options.get("report_dir")
        os.makedirs(report_dir, exist_ok=True)
        suffix = "" if self.etl.options.get("commit") else "_dryrun"
        path = os.path.join(report_dir, f"purchases{'_' + str(self.year) if self.year else ''}_verify{suffix}.tsv")
        with open(path, "w", newline="") as fh:
            writer = csv.writer(fh, delimiter="\t")
            writer.writerow(["# stato 6.1", "stato 19", "ordini"])
            for (s61, s19), n in sorted(states.items()):
                writer.writerow([f"# {s61}", s19, n])
            writer.writerow(["# totali", "imponibile 6.1", f"{totals['untaxed61']:.2f}", "imponibile 19", f"{totals['untaxed19']:.2f}",
                             "totale 6.1", f"{totals['total61']:.2f}", "totale 19", f"{totals['total19']:.2f}"])
            writer.writerow(["id61", "ordine", "stato61", "stato19", "imponibile61", "imponibile19", "diff_imponibile",
                             "totale61", "totale19", "diff_totale", "righe61", "righe19", "righe_fatturate61", "righe_fatturate19", "causa"])
            writer.writerows(diffs)
        _logger.info("purchases verify: states %s; totals %s; %s orders differ → %s", dict(states),
                     {k: round(v, 2) for k, v in totals.items()}, len(diffs), path)
        for row in diffs:
            if row[6] != "+0.00" or row[9] != "+0.00":
                self.etl.issue(row[14], "purchase_order", row[0], row[1], f"imponibile 19−6.1 = {row[6]}; totale 19−6.1 = {row[9]}")
