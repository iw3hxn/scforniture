"""Step «pickings»: the 6.1 transfers (in / out / internal) with their moves, lots and delivery notes (DDT).

6.1 shape (measured on the 01/12/2026 dump):
- 36.853 stock_picking: out 21.614, in 12.862, internal 2.377; done 34.431, cancel 2.278, the rest open (144);
- 115.384 stock_move: done 94.756 (86.730 in a picking, 8.026 without: inventories and scraps), cancel 13.550,
  confirmed 2.672 (2.612 without picking: chained procurement leftovers), assigned 4.161, draft 245;
- lots on 44.691 done moves; sale_line_id on 40.170, purchase_line_id on 23.164;
- ddt_number filled on 23.182 pickings, of which 2.400 with an empty string: 20.782 real DDT numbers;
- custom fields really used: CIG 12.366, CUP 12.356, causale (stock_journal) 32.927, delivery address 35.443,
  carriage condition 18.994, goods appearance 14.438, transport by (sender/recipient/carrier) 11.371,
  carrier 3.383, packages 10.688, gross / net weight 51 / 56, supplier DDT number / date 14.054 / 11.931;
- 45 stock_inventory (39 done): not documents in 19, their moves become inventory adjustments.

How
- pickings and moves are created in draft through the ORM (``stock_picking_<id>``, ``stock_move_<id>``), so 19
  fills its stored fields; no ``action_confirm``: no procurement, no purchase, no reservation;
- the 6.1 final state is then written in SQL: state, quantity and date of the moves, one move line per done move
  (lot included), ``date_done`` of the picking. ``modified()`` lets the ORM recompute what depends on the moves:
  picking state, sale ``qty_delivered``, purchase ``qty_received``. No ``_action_done``: it would move quants one by
  one, stamp today's date and send the picking mails / SMS;
- quants are rebuilt at the end of every run from the done move lines (sum by product, location, lot): the
  documented replacement of the quant updates that ``_action_done`` would make;
- valuation: the company and every category are «periodic» in 19, so a done move makes no journal entry; the move
  value is set with ``_set_value()`` like ``_action_done`` does (standard cost: the product cost does not change);
- every picking with a DDT number gets a ``stock.delivery.note`` (l10n_it_delivery_note) with the 6.1 number and
  date, the causale, carriage, goods appearance, transport by, carrier, packages and weights. Pickings with the same
  number, date, type and recipient share one DDT, as in 6.1.

Run per year (``--year 2016``, on the picking date); a run without ``--year`` imports what is left (pickings with
odd or missing dates included), links backorders and writes the verification in ``etl_reports/pickings_verify*.tsv``.
"""

import csv
import logging
import os
import re
from collections import Counter, defaultdict

import psycopg2.extras

from odoo.tools import plaintext2html

from .common import QUIET

_logger = logging.getLogger("fo_etl")

BATCH = 200
# 6.1 locations: the ones 19 has already, by xmlid; the others are created (internal under WH, virtual on their own)
STANDARD_LOCATIONS = {
    8: "stock.stock_location_suppliers",
    9: "stock.stock_location_customers",
    12: "stock.stock_location_stock",
}
# 6.1 virtual locations that 19 has without an xmlid: the first 19 location of that usage
STANDARD_USAGES = {5: "inventory", 7: "production"}  # Inventory loss → Inventory adjustment; Production
# 6.1 usage «assets» is not internal: its quantities are not stock, like a 19 inventory location
VIRTUAL_USAGE = {"inventory": "inventory", "assets": "inventory", "production": "production", "procurement": "inventory"}
INTERNAL_61 = {11, 12, 14, 15, 16, 17, 18}
TYPES = {"out": "outgoing", "in": "incoming", "internal": "internal"}
# 6.1 move state → 19 move state; assigned has no reservation in 19, so it is «waiting» (confirmed)
MOVE_STATES = {"done": "done", "cancel": "cancel", "draft": "draft", "confirmed": "confirmed", "assigned": "confirmed"}
# 6.1 stock_journal (causale) → l10n_it_delivery_note transport reason; the others are created with the 6.1 name
REASONS = {
    1: "l10n_it_delivery_note.transport_reason_VEN",  # Shipping Orders / Spedizione Ordini → Vendita
    4: "l10n_it_delivery_note.transport_reason_VIS",  # C/Vision / C/Visione → Merce in approvazione
    12: "l10n_it_delivery_note.transport_reason_RES",  # Return / Reso
}
METHODS = {
    "SENDER": "l10n_it_delivery_note.transport_method_MIT",
    "RECIPIENT": "l10n_it_delivery_note.transport_method_DES",
    "VECTOR": "l10n_it_delivery_note.transport_method_COR",
}
CONDITIONS = {
    "FREEPORT": "l10n_it_delivery_note.transport_condition_PF",
    "CARRIAGE": "l10n_it_delivery_note.transport_condition_PA",
    "CHARGED ON INVOICE": "l10n_it_delivery_note.transport_condition_PAF",
}
APPEARANCES = {
    "CARTONI": "l10n_it_delivery_note.goods_appearance_CAR",
    "PALLETS": "l10n_it_delivery_note.goods_appearance_BAN",
    "SFUSI": "l10n_it_delivery_note.goods_appearance_SFU",
    "CARTONI-PALLETS": "l10n_it_delivery_note.goods_appearance_CBA",
}
INVOICE_STATUS = {"invoiced": "invoiced", "2binvoiced": "to invoice", "none": "no"}
# 6.1 customer invoice origin «OUT/30678:2026/0731/V V.2, OUT/30679:2026/0731/V V.2»: the pickings it was made from
ORIGIN_PICKING = re.compile(r"\bOUT/\d+")


def _clean(value):
    value = (value or "").strip() if isinstance(value, str) else value
    return value or False


class PickingStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.year = etl.options.get("year")
        self.commit = etl.options.get("commit")
        self.report_dir = etl.options.get("report_dir")

    # ================================================================ run
    def run(self):
        # why: receiving the 6.1 receipts recomputes qty_received, and 19 posts «Received quantity updated» in the chatter
        # of the purchase order for every line (1.262 notes on 2015 alone). The history is not news: the ETL process
        # silences that note while it runs; the module code is not touched.
        PurchaseLine = type(self.env["purchase.order.line"])
        original = PurchaseLine._track_qty_received
        PurchaseLine._track_qty_received = lambda line, new_qty: None
        try:
            self._run()
        finally:
            PurchaseLine._track_qty_received = original

    def _run(self):
        self._references()
        if self.year:
            where, params = "WHERE extract(year FROM coalesce(p.date, p.create_date)) = %s", (self.year,)
        else:
            where, params = "", None
        pickings = self.etl.rows(f"SELECT p.* FROM stock_picking p {where} ORDER BY coalesce(p.date, p.create_date), p.id", params)
        done = self.etl.id_map("stock_picking")
        todo = [p for p in pickings if p["id"] not in done]
        _logger.info("pickings %s: %s pickings, %s to import", self.year or "all", len(pickings), len(todo))
        if todo:
            moves = defaultdict(list)
            for move in self.etl.rows("SELECT * FROM stock_move WHERE picking_id = ANY(%s) ORDER BY picking_id, id", ([p["id"] for p in todo],)):
                moves[move["picking_id"]].append(move)
            for start in range(0, len(todo), BATCH):
                chunk = todo[start:start + BATCH]
                self._create(chunk, moves)
                if self.commit:
                    self.env.cr.commit()  # resumable batch by batch
                _logger.info("pickings %s: %s/%s", self.year or "all", start + len(chunk), len(todo))
        self._loose_moves()
        if not self.year:
            self._fix_cross_category()
            self._fix_kit_prices(self.env["stock.delivery.note"].search([]))
        if not self.year:
            self._backorders()
            self._invoice_from_ddt()
        self._rebuild_quants()
        if not self.year:
            self._verify()

    # ===================================================== reference data
    def _references(self):
        env = self.env
        self.company = env.company
        self.warehouse = env["stock.warehouse"].search([("company_id", "=", self.company.id)], limit=1)
        self._locations()
        types = env["stock.picking.type"].with_context(active_test=False)
        self.types = {
            "incoming": self.warehouse.in_type_id,
            "outgoing": self.warehouse.out_type_id,
            "internal": self.warehouse.int_type_id,
        }
        if not self.types["internal"].active:
            # why: 2.377 internal transfers (stock ↔ «01 Conto Visione», repairs) need the internal operation type
            self.types["internal"].active = True
        # why: the 6.1 internal locations (conto visione, deposito, riparazione) must be visible to the users
        group_user = env.ref("base.group_user")
        multi = env.ref("stock.group_stock_multi_locations")
        if multi not in group_user.implied_ids:
            group_user.write({"implied_ids": [(4, multi.id)]})
        self.reasons = self._bind_named("stock_journal", "stock.picking.transport.reason", REASONS, translated=True)
        self.methods = self._bind_named("stock_picking_transportation_condition", "stock.picking.transport.method", METHODS, by_name=True)
        self.conditions = self._bind_named("stock_picking_carriage_condition", "stock.picking.transport.condition", CONDITIONS, by_name=True)
        self.appearances = self._bind_named("stock_picking_goods_description", "stock.picking.goods.appearance", APPEARANCES, by_name=True)
        self.carriers = {r["id"]: self.etl.new_id("res_partner", r["partner_id"]) for r in self.etl.rows("SELECT id, partner_id FROM delivery_carrier")}
        # the DDT types have no xmlid: the one of each operation code, without prices (6.1 visible_price is never set)
        Type = env["stock.delivery.note.type"]
        self.dn_types = {code: Type.search([("code", "=", code), ("print_prices", "=", False), ("company_id", "=", self.company.id)], order="id", limit=1)
                         for code in ("incoming", "outgoing", "internal")}
        users = self.etl.id_map("res_users")
        self.users = users
        self.lot_product, self.lot_by_name = {}, {}
        env.cr.execute("SELECT id, name, product_id FROM stock_lot")
        for lot_id, name, product_id in env.cr.fetchall():
            self.lot_product[lot_id] = product_id
            self.lot_by_name[(name, product_id)] = lot_id
        self.lot61_name = {r["id"]: (r["name"] or "").strip() for r in self.etl.rows("SELECT id, name FROM stock_production_lot")}
        # 6.1 UoM categories: a move in a UoM of another category than the product's (litres on a piece) is not converted
        self.uom_category = {r["id"]: r["category_id"] for r in self.etl.rows("SELECT id, category_id FROM product_uom")}
        self.product_uom61 = {r["id"]: r["uom_id"] for r in self.etl.rows(
            "SELECT p.id, t.uom_id FROM product_product p JOIN product_template t ON t.id = p.product_tmpl_id")}
        self.inventory_of = {r["move_id"]: r["name"] for r in self.etl.rows(
            "SELECT r.move_id, i.name FROM stock_inventory_move_rel r JOIN stock_inventory i ON i.id = r.inventory_id")}
        self._products = {}

    def _locations(self):
        """6.1 location → 19 location, bound as ``stock_location_<id>``; the missing ones are created."""
        env = self.env
        Location = env["stock.location"].with_context(active_test=False)
        rows = self.etl.rows(
            """SELECT l.*, (SELECT count(*) FROM stock_move m WHERE m.location_id = l.id OR m.location_dest_id = l.id) AS moves
               FROM stock_location l ORDER BY l.id""")
        done = self.etl.id_map("stock_location")
        pairs, new = [], []
        for row in rows:
            if row["id"] in done:
                continue
            if row["id"] in STANDARD_LOCATIONS:
                pairs.append((row["id"], env.ref(STANDARD_LOCATIONS[row["id"]]).id))
                continue
            if row["id"] in STANDARD_USAGES:
                pairs.append((row["id"], Location.search([("usage", "=", STANDARD_USAGES[row["id"]])], order="id", limit=1).id))
                continue
            if not row["moves"]:
                continue  # views and never used locations (Asset, clien, STOCK, SCA, scra): nothing to carry
            if row["usage"] == "internal":
                vals = {"name": row["name"], "usage": "internal", "location_id": self.warehouse.view_location_id.id,
                        "company_id": self.company.id}
            else:
                vals = {"name": row["name"], "usage": VIRTUAL_USAGE.get(row["usage"], "inventory"), "location_id": False,
                        "company_id": self.company.id}
                if row["usage"] == "assets":
                    self.etl.issue("location_virtual", "stock_location", row["id"], row["name"],
                                   "uso 6.1 «assets» (non interno): in 19 ubicazione virtuale, le sue quantità non sono giacenza")
            existing = Location.search([("name", "=", vals["name"]), ("usage", "=", vals["usage"]), ("location_id", "=", vals["location_id"])], limit=1)
            if existing:
                pairs.append((row["id"], existing.id))
            else:
                new.append((row["id"], vals))
        self.etl.bind("stock_location", "stock.location", pairs)
        self.etl.create_batch("stock_location", "stock.location", new, context=QUIET)
        self.locations = self.etl.id_map("stock_location")

    def _bind_named(self, table, model, xmlids, by_name=False, translated=False):
        """6.1 small table → 19 record: the standard one by xmlid, else one created with the 6.1 name (it_IT from 6.1)."""
        env = self.env
        rows = self.etl.rows(f"SELECT id, name FROM {table} ORDER BY id")  # table names are constants
        italian = {}
        if translated:
            for r in self.etl.rows("SELECT res_id, value FROM ir_translation WHERE name = %s AND lang = 'it_IT' AND coalesce(value, '') <> ''",
                                   (f"{table.replace('_', '.', 1)},name",)):
                italian[r["res_id"]] = r["value"]
        done = self.etl.id_map(table)
        Model = env[model].with_context(active_test=False, **QUIET)
        pairs, created = [], []
        for row in rows:
            if row["id"] in done:
                continue
            key = row["name"] if by_name else row["id"]
            if key in xmlids:
                pairs.append((row["id"], env.ref(xmlids[key]).id))
                continue
            name = (row["name"] or "").strip()
            existing = Model.search([("name", "=", italian.get(row["id"], name))], limit=1)
            if existing:
                pairs.append((row["id"], existing.id))
                continue
            record = Model.with_context(lang="en_US").create({"name": name})
            if row["id"] in italian:
                record.with_context(lang="it_IT").name = italian[row["id"]]
            created.append((row["id"], record.id))
        self.etl.bind(table, model, pairs + created)
        self.etl.stamp(table, model, created)
        return self.etl.id_map(table)

    # ============================================================= helpers
    def _product(self, product_id):
        if product_id not in self._products:
            self._products[product_id] = self.env["product.product"].with_context(active_test=False).browse(product_id)
        return self._products[product_id]

    def _partner(self, picking):
        for table, key in (("res_partner_address", "address_delivery_id"), ("res_partner_address", "address_id"), ("res_partner", "partner_id")):
            found = self.etl.new_id(table, picking[key])
            if found:
                return found
        return False

    def _lot(self, move, product):
        """19 lot of a 6.1 move line: the migrated lot, or the same lot name on the move's product."""
        old = move["prodlot_id"]
        if not old:
            return False
        if product.tracking == "none":
            # why: serial numbers of machines sold as consumables (not stock in 19) still tell which machine went to
            # which customer; the lot stays on the move line, it makes no quant because the product is not storable
            self.etl.issue("lot_on_untracked", "stock_move", move["id"], product.default_code or product.name,
                           f"lotto 6.1 «{self.lot61_name.get(old)}» su un prodotto non tracciato in 19: lotto tenuto sulla riga del movimento")
        lot = self.etl.new_id("stock_production_lot", old)
        if lot and self.lot_product.get(lot) == product.id:
            return lot
        name = self.lot61_name.get(old) or str(old)
        found = self.lot_by_name.get((name, product.id))
        if not found:
            # why: in 6.1 the move's lot belongs to another product (the lot was typed on the wrong article); 19 binds a lot
            # to one product, so the same lot name is created on the moved product: deduced from the move, nothing invented
            found = self.env["stock.lot"].with_context(**QUIET).create({"name": name, "product_id": product.id}).id
            self.lot_by_name[(name, product.id)] = found
            self.lot_product[found] = product.id
        self.etl.issue("lot_product_mismatch", "stock_move", move["id"], name,
                       f"lotto 6.1 di un altro prodotto: usato il lotto «{name}» di {product.default_code or product.name}")
        return found

    def _execute_values(self, sql, values, template=None):
        if values:
            psycopg2.extras.execute_values(self.env.cr._obj, sql, values, template=template, page_size=1000)

    # ============================================================= create
    def _picking_vals(self, picking, moves):
        label = picking["name"]
        code = TYPES[picking["type"]]
        ptype = self.types[code]
        first = next((m for m in moves if self.locations.get(m["location_id"]) and self.locations.get(m["location_dest_id"])), None)
        if first:
            src, dst = self.locations[first["location_id"]], self.locations[first["location_dest_id"]]
        else:
            src, dst = ptype.default_location_src_id.id, ptype.default_location_dest_id.id
        date = picking["date"] or picking["create_date"]
        if not picking["date"]:
            self.etl.issue("picking_date_missing", "stock_picking", picking["id"], label, f"data vuota in 6.1: usata la data di creazione {date:%d/%m/%Y}")
        elif not 2010 <= picking["date"].year <= 2027:
            self.etl.issue("picking_date_odd", "stock_picking", picking["id"], label, f"data 6.1 {picking['date']:%d/%m/%Y}: portata com'è")
        partner = self._partner(picking)
        if not partner and (picking["address_id"] or picking["partner_id"] or picking["address_delivery_id"]):
            self.etl.issue("partner_unmapped", "stock_picking", picking["id"], label, "indirizzo/partner 6.1 non migrato")
        reason = self.reasons.get(picking["stock_journal_id"], False)
        if not _clean(picking["ddt_number"]) and (picking["number_of_packages"] or picking["carrier_id"] or picking["weight"]):
            self.etl.issue("shipping_data_without_ddt", "stock_picking", picking["id"], label,
                           f"colli {picking['number_of_packages'] or 0}, vettore {picking['carrier_id'] or '-'}, peso {picking['weight'] or 0}: "
                           "senza numero DDT in 6.1, in 19 il DDT non c'è e questi dati non hanno dove stare")
        return {
            "name": _clean(label) or f"6.1/{picking['id']}",
            "picking_type_id": ptype.id,
            "location_id": src,
            "location_dest_id": dst,
            "partner_id": partner,
            "origin": _clean(picking["origin"]),
            "note": plaintext2html(picking["note"]) if _clean(picking["note"]) else False,
            "scheduled_date": picking["min_date"] or date,
            "move_type": picking["move_type"] if picking["move_type"] in ("direct", "one") else "direct",
            "company_id": self.company.id,
            "user_id": False,
            "cig": _clean(picking["cig"]),
            "cup": _clean(picking["cup"]),
            "operation_reason_id": reason,
            "dn_supplier_number": _clean(picking["ddt_in_reference"]),
            "dn_supplier_date": picking["ddt_in_date"],
            "carrier_tracking_ref": _clean(picking["carrier_tracking_ref"]),
        }

    def _move_vals(self, move, picking_record, ptype_id):
        product_id = self.etl.new_id("product_variant", move["product_id"])
        if not product_id:
            self.etl.issue("move_product_unmapped", "stock_move", move["id"], move["name"], "prodotto 6.1 non migrato: movimento saltato")
            return None
        src, dst = self.locations.get(move["location_id"]), self.locations.get(move["location_dest_id"])
        if not (src and dst):
            self.etl.issue("move_location_unmapped", "stock_move", move["id"], move["name"],
                           f"ubicazione 6.1 {move['location_id']}→{move['location_dest_id']} non migrata: movimento saltato")
            return None
        product = self._product(product_id)
        uom = self.etl.new_id("product_uom", move["product_uom"]) or product.uom_id.id
        if self._cross_category(move):
            uom = product.uom_id.id
        vals = {
            "product_id": product_id,
            "product_uom": uom,
            "product_uom_qty": float(move["product_qty"] or 0),
            "location_id": src,
            "location_dest_id": dst,
            "picking_id": picking_record.id if picking_record else False,
            "picking_type_id": ptype_id,
            "company_id": self.company.id,
            "date": move["date"] if move["state"] == "done" else (move["date_expected"] or move["date"]),
            "origin": _clean(move["origin"]) or (picking_record.origin if picking_record else False),
            "price_unit": float(move["price_unit"] or 0),
            "procure_method": "make_to_stock",
        }
        name = (move["name"] or "").strip()
        if name and name not in (product.display_name, product.name):
            vals["description_picking_manual"] = name
        if move["sale_line_id"]:
            line = self.etl.new_id("sale_order_line", move["sale_line_id"])
            if line:
                vals["sale_line_id"] = line
            else:
                self.etl.issue("sale_line_unmapped", "stock_move", move["id"], name, f"riga d'ordine 6.1 {move['sale_line_id']} non migrata")
        if move["purchase_line_id"]:
            line = self.etl.new_id("purchase_order_line", move["purchase_line_id"])
            if line:
                vals["purchase_line_id"] = line
            else:
                self.etl.issue("purchase_line_unmapped", "stock_move", move["id"], name, f"riga d'acquisto 6.1 {move['purchase_line_id']} non migrata")
        if move["location_id"] == 5 or move["location_dest_id"] == 5:
            vals["is_inventory"] = True
        if not picking_record:
            vals["origin"] = vals["origin"] or self.inventory_of.get(move["id"]) or False
            if move["id"] in self.inventory_of:
                vals["inventory_name"] = self.inventory_of[move["id"]]
        return vals

    def _create(self, chunk, moves):
        items = [(p["id"], self._picking_vals(p, moves.get(p["id"], []))) for p in chunk]
        self.etl.create_batch("stock_picking", "stock.picking", items, context=QUIET)
        done = self.etl.id_map("stock_picking")
        by_old = {old: self.env["stock.picking"].browse(done[old]) for old, _vals in items if old in done}
        created = {}
        move_items = []
        for picking in chunk:
            record = by_old.get(picking["id"])
            if not record:
                continue
            created[picking["id"]] = (picking, record)
            for move in moves.get(picking["id"], []):
                vals = self._move_vals(move, record, record.picking_type_id.id)
                if vals:
                    move_items.append((move["id"], vals))
        move_records = self.etl.create_batch("stock_move", "stock.move", move_items, context=QUIET)
        move_of = dict(zip([old for old, _vals in move_items], move_records))
        source = {m["id"]: m for picking in chunk for m in moves.get(picking["id"], [])}
        self._finalize_moves(move_of, source, {p["id"]: p for p in chunk})
        self._finalize_pickings(created)
        self._delivery_notes(created, move_of)
        self._value(move_records)
        self._restamp(created, move_of)

    def _loose_moves(self):
        """Done moves without a picking: 6.1 inventories, scraps and stock corrections, as single done moves."""
        where = "AND extract(year FROM m.date) = %s" if self.year else ""
        rows = self.etl.rows(
            f"SELECT m.* FROM stock_move m WHERE m.picking_id IS NULL AND m.state = 'done' {where} ORDER BY m.date, m.id",
            (self.year,) if self.year else None)
        done = self.etl.id_map("stock_move")
        rows = [r for r in rows if r["id"] not in done]
        if not self.year:
            skipped = self.etl.rows("SELECT state, count(*) AS n FROM stock_move WHERE picking_id IS NULL AND state <> 'done' GROUP BY state")
            for row in skipped:
                self.etl.issue("loose_move_not_done", "stock_move", f"state={row['state']}", row["state"],
                               f"{row['n']} movimenti 6.1 senza picking e non eseguiti (residui di approvvigionamento/inventari aperti): non portati")
        for start in range(0, len(rows), BATCH * 5):
            chunk = rows[start:start + BATCH * 5]
            items = [(m["id"], vals) for m in chunk if (vals := self._move_vals(m, None, False))]
            records = self.etl.create_batch("stock_move", "stock.move", items, context=QUIET)
            move_of = dict(zip([old for old, _vals in items], records))
            self._finalize_moves(move_of, {m["id"]: m for m in chunk}, {})
            self._value(records)
            self.env.flush_all()
            self.etl.stamp("stock_move", "stock.move", [(old, rec.id) for old, rec in move_of.items()])
            if self.commit:
                self.env.cr.commit()
            _logger.info("loose moves %s: %s/%s", self.year or "all", start + len(chunk), len(rows))

    # ===================================================== final states
    def _finalize_moves(self, move_of, source, pickings61):
        """Write the 6.1 state of the moves in SQL and one done move line per done move.

        why: ``_action_done`` would date everything today, reserve and move quants one move at a time and send the
        picking mails; the quants are rebuilt from the move lines at the end of the run (``_rebuild_quants``).
        """
        self.env.flush_all()
        move_values, line_values = [], []
        for old, record in move_of.items():
            move = source[old]
            state = MOVE_STATES.get(move["state"], "draft")
            picking = pickings61.get(move["picking_id"])
            if picking and picking["state"] == "done" and state not in ("done", "cancel"):
                # why: a move left open inside a 6.1 done picking never moved goods; in 19 a done picking has no open moves
                self.etl.issue("move_open_in_done_picking", "stock_move", old, move["name"], f"stato 6.1 «{move['state']}» in un picking evaso: annullato")
                state = "cancel"
            elif move["state"] == "assigned":
                self.etl.issue("move_assigned_unreserved", "stock_move", old, move["name"], "disponibile in 6.1: in 19 in attesa, senza prenotazione")
            qty = float(move["product_qty"] or 0)
            move_values.append((record.id, state, qty if state == "done" else 0.0, state == "done"))
            if state != "done":
                continue
            product = record.product_id
            lot = self._lot(move, product)
            try:
                # why: round=False keeps the 6.1 3-decimal quantities (0,996) that the 2-decimal UoM rounding would make 1
                qty_product = record.product_uom._compute_quantity(qty, product.uom_id, round=False)
            except Exception as error:  # noqa: BLE001 - why: an impossible 6.1 conversion is reported, not fatal
                self.etl.issue("uom_conversion", "stock_move", old, move["name"], f"{record.product_uom.name} → {product.uom_id.name}: {error}")
                qty_product = qty
            creator = self.users.get(move["create_uid"], self.env.uid)
            line_values.append((
                record.picking_id.id or None, record.id, self.company.id, product.id, record.product_uom.id, lot or None,
                record.location_id.id, record.location_dest_id.id, "done", qty, qty_product, True, False, record.date,
                creator, creator, move["create_date"] or record.date, move["write_date"] or move["create_date"] or record.date,
            ))
        self._execute_values(
            "UPDATE stock_move AS m SET state = v.state, quantity = v.qty, picked = v.picked "
            "FROM (VALUES %s) AS v(id, state, qty, picked) WHERE m.id = v.id",
            move_values, template="(%s, %s, %s::numeric, %s)")
        self._execute_values(
            """INSERT INTO stock_move_line (picking_id, move_id, company_id, product_id, product_uom_id, lot_id, location_id,
                   location_dest_id, state, quantity, quantity_product_uom, picked, is_entire_pack, date, create_uid, write_uid,
                   create_date, write_date) VALUES %s""",
            line_values)
        records = self.env["stock.move"].browse([v[0] for v in move_values])
        self.env.invalidate_all()
        # why: the SQL above bypasses the ORM; modified() recomputes what depends on the moves (picking state,
        # sale qty_delivered, purchase qty_received, delivery / receipt status) exactly as a write would
        records.with_context(**QUIET).modified(["state", "quantity", "picked", "move_line_ids"])
        self.env.flush_all()

    def _finalize_pickings(self, created):
        """6.1 dates on the pickings, the 6.1 state where 19 has no move to compute it from, the sale order link."""
        values, states, sales = [], [], []
        for old, (picking, record) in created.items():
            date = picking["date"] or picking["create_date"]
            values.append((record.id, picking["min_date"] or date, (picking["date_done"] or date) if picking["state"] == "done" else None))
            if not record.move_ids:
                state = {"done": "done", "cancel": "cancel", "draft": "draft"}.get(picking["state"], "confirmed")
                states.append((record.id, state))
            elif record.state != {"assigned": "confirmed"}.get(picking["state"], picking["state"]) and not (
                    picking["state"] in ("confirmed", "assigned") and record.state in ("confirmed", "assigned", "waiting")):
                self.etl.issue("picking_state_differs", "stock_picking", old, picking["name"], f"6.1 «{picking['state']}», 19 «{record.state}»")
            if picking["sale_id"] and not record.sale_id:
                sale = self.etl.new_id("sale_order", picking["sale_id"])
                if sale:
                    # why: 647 6.1 pickings point at their order only from the header (no move linked to an order line);
                    # 19 computes sale_id from the moves, so the 6.1 link is written as it is
                    sales.append((record.id, sale))
        self.env.flush_all()
        self._execute_values(
            "UPDATE stock_picking AS p SET scheduled_date = v.sched, date_done = v.done "
            "FROM (VALUES %s) AS v(id, sched, done) WHERE p.id = v.id",
            values, template="(%s, %s::timestamp, %s::timestamp)")
        self._execute_values("UPDATE stock_picking AS p SET state = v.state FROM (VALUES %s) AS v(id, state) WHERE p.id = v.id", states)
        self._execute_values("UPDATE stock_picking AS p SET sale_id = v.sale FROM (VALUES %s) AS v(id, sale) WHERE p.id = v.id", sales)
        self.env.invalidate_all()

    def _value(self, moves):
        """Move value as ``_action_done`` sets it; periodic valuation, so no journal entry (``_create_account_move`` not called)."""
        valued = moves.filtered(lambda m: m.state == "done" and m.product_id.is_storable and (m.is_in or m.is_out))
        if valued:
            valued.with_context(**QUIET)._set_value()
            self.env.flush_all()

    # ===================================================== delivery notes
    def _delivery_notes(self, created, move_of):
        """One stock.delivery.note per 6.1 DDT number (same number, date, type and recipient share one)."""
        DeliveryNote = self.env["stock.delivery.note"].with_context(**QUIET)
        groups = defaultdict(list)
        for old, (picking, record) in created.items():
            number = _clean(picking["ddt_number"])
            if not number:
                continue
            key = (number, picking["ddt_date"], record.picking_type_id.code, record.partner_id.id, picking["state"] == "cancel")
            groups[key].append((picking, record))
        notes = []
        for (number, ddt_date, code, _partner, cancelled), members in groups.items():
            pickings = self.env["stock.picking"].browse([record.id for _p, record in members])
            first, record = members[0]
            existing = DeliveryNote.with_context(active_test=False).search([("name", "=", number), ("company_id", "=", self.company.id)], limit=1)
            if existing and existing.date == ddt_date and existing.type_id == self.dn_types[code] and existing.partner_shipping_id == record.partner_id \
                    and existing.state != "cancel" and not cancelled:
                pickings.write({"delivery_note_id": existing.id})  # the same DDT, split by the batch boundary
                continue
            name = number
            if existing or DeliveryNote.with_context(active_test=False).search_count([("name", "=", number)]):
                name = f"{number} [{first['name']}]"
                self.etl.issue("ddt_number_duplicate", "stock_picking", first["id"], number,
                               f"numero DDT già usato da un altro DDT 6.1 (spesso un picking annullato e rifatto): diventa «{name}»")
            date = ddt_date or (first["date_done"] or first["date"] or first["create_date"]).date()
            if not ddt_date:
                self.etl.issue("ddt_date_missing", "stock_picking", first["id"], number, f"data DDT vuota in 6.1: usata {date:%d/%m/%Y}")
            company_partner = self.company.partner_id
            partner = record.partner_id
            commercial = record.sale_id.partner_id or partner.commercial_partner_id
            if code == "incoming":
                sender, recipient, shipping = (partner or company_partner), company_partner, company_partner
            else:
                sender, recipient, shipping = company_partner, (commercial or company_partner), (partner or company_partner)
            vals = {
                "name": name,
                "date": date,
                "type_id": self.dn_types[code].id,
                "company_id": self.company.id,
                "partner_sender_id": sender.id,
                "partner_id": recipient.id,
                "partner_shipping_id": shipping.id,
                "partner_ref": _clean(first["ddt_in_reference"]) if code == "incoming" else False,
                "carrier_id": self.carriers.get(first["carrier_id"], False),
                "packages": sum(p["number_of_packages"] or 0 for p, _r in members),
                "gross_weight": sum(float(p["weight"] or 0) for p, _r in members),
                "net_weight": sum(float(p["weight_net"] or 0) for p, _r in members),
                "transport_condition_id": self.conditions.get(first["carriage_condition_id"], False),
                "goods_appearance_id": self.appearances.get(first["goods_description_id"], False),
                "transport_reason_id": self.reasons.get(first["stock_journal_id"], False),
                "transport_method_id": self.methods.get(first["transportation_condition_id"], False),
                "picking_ids": [(6, 0, pickings.ids)],
            }
            notes.append((members, cancelled, DeliveryNote.create(vals)))
        self.env.flush_all()
        self._fix_kit_prices(self.env["stock.delivery.note"].browse([note.id for _m, _c, note in notes]))
        self._note_states(notes)

    def _note_states(self, notes):
        """6.1 state of the DDT, the invoice status of its lines and the invoices it was billed with.

        why: written in SQL like the move states: ``action_confirm`` would draw a new number from the 19 sequence.
        The invoices are deduced: the 19 invoices of the order lines of the DDT moves, plus the 6.1 invoice that
        points at the picking.
        """
        state_values, line_values, invoice_links = [], [], []
        picking_invoices = defaultdict(set)
        olds = [picking["id"] for members, _c, _n in notes for picking, _r in members]
        if olds:
            for row in self.etl.rows("SELECT id, picking_id FROM account_invoice WHERE picking_id = ANY(%s)", (olds,)):
                invoice = self.etl.new_id("account_invoice", row["id"])
                if invoice:
                    picking_invoices[row["picking_id"]].add(invoice)
        for members, cancelled, note in notes:
            status = {INVOICE_STATUS.get(p["invoice_state"], "no") for p, _r in members}
            invoiced = status == {"invoiced"}
            if cancelled:
                state = "cancel"
            elif all(p["state"] == "done" for p, _r in members):
                state = "invoiced" if invoiced else "confirm"
            else:
                state = "draft"
            line_status = "invoiced" if invoiced else ("to invoice" if "to invoice" in status else ("invoiced" if "invoiced" in status else "no"))
            state_values.append((note.id, state, line_status if note.line_ids.filtered("sale_line_id") else "no"))
            for line in note.line_ids.filtered("sale_line_id"):
                line_values.append((line.id, line_status))
            invoices = set()
            if "invoiced" in status:
                invoices |= set(note.line_ids.sale_line_id.invoice_lines.move_id.filtered(
                    lambda m: m.move_type in ("out_invoice", "out_refund")).ids)
            for picking, _r in members:
                invoices |= picking_invoices.get(picking["id"], set())
            invoice_links += [(note.id, invoice) for invoice in invoices]
        self._execute_values(
            "UPDATE stock_delivery_note AS n SET state = v.state, invoice_status = v.status FROM (VALUES %s) AS v(id, state, status) WHERE n.id = v.id",
            state_values)
        self._execute_values(
            "UPDATE stock_delivery_note_line AS l SET invoice_status = v.status FROM (VALUES %s) AS v(id, status) WHERE l.id = v.id", line_values)
        self._execute_values(
            "INSERT INTO stock_delivery_note_account_invoice_rel (delivery_note_id, invoice_id) VALUES %s ON CONFLICT DO NOTHING", invoice_links)
        # 6.1 audit dates of the first picking on the DDT and its lines
        audit = [(note.id, members[0][0]["create_date"], self.users.get(members[0][0]["create_uid"], self.env.uid),
                  members[0][0]["write_date"] or members[0][0]["create_date"], self.users.get(members[0][0]["write_uid"] or members[0][0]["create_uid"], self.env.uid))
                 for members, _c, note in notes if members[0][0]["create_date"]]
        for table, column in (("stock_delivery_note", "id"), ("stock_delivery_note_line", "delivery_note_id")):
            self._execute_values(
                f"UPDATE {table} AS t SET create_date = v.cd, create_uid = v.cu, write_date = v.wd, write_uid = v.wu "  # constant table names
                f"FROM (VALUES %s) AS v(id, cd, cu, wd, wu) WHERE t.{column} = v.id",
                audit, template="(%s, %s::timestamp, %s, %s::timestamp, %s)")
        self.env.invalidate_all()

    # ============================================================ restamp
    def _restamp(self, created, move_of):
        """Recomputes and the DDT link rewrote write_date: the 6.1 audit dates go back on every touched record."""
        self.env.flush_all()
        self.etl.stamp("stock_picking", "stock.picking", [(old, record.id) for old, (_p, record) in created.items()])
        self.etl.stamp("stock_move", "stock.move", [(old, record.id) for old, record in move_of.items()])
        moves = self.env["stock.move"].browse([record.id for record in move_of.values()])
        for table, model, records in (
            ("sale_order_line", "sale.order.line", moves.sale_line_id),
            ("sale_order", "sale.order", moves.sale_line_id.order_id | self.env["stock.picking"].browse(
                [record.id for _p, record in created.values()]).sale_id),
            ("purchase_order_line", "purchase.order.line", moves.purchase_line_id),
            ("purchase_order", "purchase.order", moves.purchase_line_id.order_id),
        ):
            if records:
                reverse = self._reverse(table)
                self.etl.stamp(table, model, [(reverse[r], r) for r in records.ids if r in reverse])

    def _reverse(self, table):
        cache = self.__dict__.setdefault("_reverse_maps", {})
        if table not in cache:
            cache[table] = {new: old for old, new in self.etl.id_map(table).items()}
        return cache[table]

    # =========================================================== finishing
    def _cross_category(self, move):
        """6.1 move in a UoM of another category than the product's: 6.1 counts the quantity as it is."""
        product_uom = self.product_uom61.get(move["product_id"])
        if product_uom and move["product_uom"] != product_uom \
                and self.uom_category.get(move["product_uom"]) != self.uom_category.get(product_uom):
            self.etl.issue("uom_category_mismatch", "stock_move", move["id"], move["name"],
                           f"UdM 6.1 {move['product_uom']} di un'altra categoria rispetto al prodotto: quantità {move['product_qty']} "
                           "portata nell'UdM del prodotto, come la conta la giacenza 6.1 (19 convertirebbe, es. 10 litri → 10.000 pezzi)")
            return True
        return False

    def _fix_cross_category(self):
        """Moves already migrated in a UoM of another category (first runs of 01/12/2026): product UoM, quantity as it is."""
        rows = self.etl.rows(
            """SELECT m.id, m.name, m.product_id, m.product_uom, m.product_qty FROM stock_move m
               JOIN product_product p ON p.id = m.product_id JOIN product_template t ON t.id = p.product_tmpl_id
               JOIN product_uom u ON u.id = m.product_uom JOIN product_uom pu ON pu.id = t.uom_id
               WHERE u.category_id <> pu.category_id""")
        values = []
        for row in rows:
            new = self.etl.new_id("stock_move", row["id"])
            if not new:
                continue
            move = self.env["stock.move"].browse(new)
            if move.product_uom == move.product_id.uom_id:
                continue
            self._cross_category(row)
            values.append((new, move.product_id.uom_id.id))
        self.env.flush_all()
        # lines of the first runs rounded to the UoM precision: same UoM, the 6.1 quantity as it is
        self.env.cr.execute("""UPDATE stock_move_line l SET quantity_product_uom = l.quantity
                               FROM product_product p JOIN product_template t ON t.id = p.product_tmpl_id
                               WHERE p.id = l.product_id AND l.product_uom_id = t.uom_id AND l.quantity_product_uom <> l.quantity""")
        _logger.info("pickings: %s move lines back to the unrounded 6.1 quantity", self.env.cr.rowcount)
        if not values:
            return
        self._execute_values(
            "UPDATE stock_move AS m SET product_uom = v.uom, product_qty = m.product_uom_qty FROM (VALUES %s) AS v(id, uom) WHERE m.id = v.id", values)
        self._execute_values(
            "UPDATE stock_move_line AS l SET product_uom_id = v.uom, quantity_product_uom = l.quantity FROM (VALUES %s) AS v(id, uom) WHERE l.move_id = v.id",
            values)
        moves = self.env["stock.move"].browse([v[0] for v in values])
        self.env.invalidate_all()
        moves.with_context(**QUIET).modified(["product_uom", "quantity", "move_line_ids"])
        self.env.flush_all()
        self.etl.stamp("stock_move", "stock.move", [(self._reverse("stock_move")[m], m) for m in moves.ids])
        _logger.info("pickings: %s moves moved to the product UoM (6.1 UoM of another category)", len(values))

    def _fix_kit_prices(self, notes):
        """DDT lines of kit components: price 0, the kit price stays on the order line.

        why: l10n_it_delivery_note prices every DDT line with the price of the order line of its move; the components of
        a 6.1 kit (phantom BoM) all point at the kit line, so each component would carry the whole kit price (DDT 401/2015:
        14,5 million instead of 146.435). Only the component lines are touched.
        """
        lines = notes.line_ids.filtered(lambda line: line.sale_line_id and line.product_id != line.sale_line_id.product_id and line.price_unit)
        if lines:
            cr = self.env.cr
            self.env.flush_all()
            cr.execute("SELECT id, write_date, write_uid FROM stock_delivery_note WHERE id = ANY(%s)", (lines.delivery_note_id.ids,))
            audit_notes = cr.fetchall()
            cr.execute("SELECT id, write_date, write_uid FROM stock_delivery_note_line WHERE id = ANY(%s)", (lines.ids,))
            audit_lines = cr.fetchall()
            lines.with_context(**QUIET).write({"price_unit": 0.0})
            self.env.flush_all()
            # the price fix is not a 6.1 change: the 6.1 audit dates stay
            for table, audit in (("stock_delivery_note", audit_notes), ("stock_delivery_note_line", audit_lines)):
                self._execute_values(f"UPDATE {table} AS t SET write_date = v.wd, write_uid = v.wu FROM (VALUES %s) AS v(id, wd, wu) WHERE t.id = v.id",  # constant
                                     audit, template="(%s, %s::timestamp, %s)")
            self.env.invalidate_all()
            _logger.info("pickings: %s DDT lines of kit components set to price 0", len(lines))

    def _backorders(self):
        rows = self.etl.rows("SELECT id, backorder_id FROM stock_picking WHERE backorder_id IS NOT NULL")
        values = [(self.etl.new_id("stock_picking", r["id"]), self.etl.new_id("stock_picking", r["backorder_id"])) for r in rows]
        values = [v for v in values if v[0] and v[1]]
        self.env.flush_all()
        self._execute_values("UPDATE stock_picking AS p SET backorder_id = v.bo FROM (VALUES %s) AS v(id, bo) WHERE p.id = v.id", values)
        _logger.info("pickings: %s backorder links", len(values))

    # =========================================== invoicing from the DDT
    def _invoice_from_ddt(self):
        """Customers are invoiced from the DDT, as in 6.1: invoice ↔ DDT links, DDT invoice status, setup.

        6.1 (01/12/2026 dump): the «Vendite» shop orders are ``order_policy = picking`` (8.143 pickings invoiced from
        the picking, 5 still «2binvoiced»), the «Assistenza» ones ``manual`` (invoiced from the order). The invoice
        made from pickings names them in ``origin``; ``account_invoice.picking_id`` is never filled.
        """
        self._ddt_invoicing_setup()
        self._ddt_invoice_links()
        self._ddt_invoice_states()

    def _ddt_invoicing_setup(self):
        env = self.env
        # why: l10n_it_delivery_note depends on l10n_it_stock_ddt (it cannot be uninstalled), which draws a second,
        # hidden DDT number on every validated delivery from the operation type sequence: without the sequence it
        # draws none, and the only DDT number is the one of the delivery note
        types = env["stock.picking.type"].with_context(active_test=False).search([("l10n_it_ddt_sequence_id", "!=", False)])
        sequences = types.l10n_it_ddt_sequence_id
        if types:
            types.write({"l10n_it_ddt_sequence_id": False})
            sequences.filtered("active").action_archive()
            _logger.info("pickings: l10n_it_stock_ddt sequence removed from %s operation types", len(types))
        # why: «Create invoice» on a DDT refuses products invoiced on ordered quantities; goods are invoiced on the
        # delivered ones (6.1 order_policy «picking»). Written in SQL: the sale lines do not depend on the product
        # policy (sale_order_line._compute_qty_to_invoice), so the imported history does not change
        env.cr.execute("UPDATE product_template SET invoice_policy = 'delivery' WHERE type = 'consu' AND invoice_policy IS DISTINCT FROM 'delivery'")
        _logger.info("pickings: %s goods set to invoice on delivered quantities", env.cr.rowcount)
        env["product.template"].invalidate_model(["invoice_policy"])
        env["ir.default"].set("product.template", "invoice_policy", "delivery")

    def _ddt_invoice_links(self):
        """DDT ↔ customer invoice from the 6.1 origin; the links the origin contradicts are removed."""
        cr = self.env.cr
        self.env.flush_all()
        picking61 = {r["name"]: r["id"] for r in self.etl.rows("SELECT id, name FROM stock_picking WHERE type = 'out'")}
        cr.execute("SELECT id, delivery_note_id FROM stock_picking WHERE delivery_note_id IS NOT NULL")
        note_of = dict(cr.fetchall())
        cr.execute("SELECT id, state FROM stock_delivery_note")
        note_state = dict(cr.fetchall())
        named = {}
        for row in self.etl.rows("SELECT id, origin FROM account_invoice WHERE type IN ('out_invoice', 'out_refund') AND origin ~ 'OUT/'"):
            invoice = self.etl.new_id("account_invoice", row["id"])
            if not invoice:
                continue
            notes = set()
            for name in ORIGIN_PICKING.findall(row["origin"]):
                note = note_of.get(self.etl.new_id("stock_picking", picking61.get(name)))
                if not note:
                    self.etl.issue("ddt_invoice_origin_unknown", "account_invoice", row["id"], name,
                                   f"origine «{row['origin']}»: il picking non ha un DDT in 19")
                elif note_state[note] == "cancel":
                    self.etl.issue("ddt_invoice_cancelled", "account_invoice", row["id"], name,
                                   "la fattura nomina un picking annullato in 6.1: DDT annullato, non collegato")
                else:
                    notes.add(note)
            named[invoice] = notes
        cr.execute("SELECT delivery_note_id, invoice_id FROM stock_delivery_note_account_invoice_rel")
        existing = set(cr.fetchall())
        wrong = [(note, invoice) for note, invoice in existing if invoice in named and note not in named[invoice]]
        missing = [(note, invoice) for invoice, notes in named.items() for note in notes if (note, invoice) not in existing]
        if wrong:
            # why: the links deduced from the order lines join every invoice of a multi-delivery order to every DDT
            cr.execute("DELETE FROM stock_delivery_note_account_invoice_rel WHERE (delivery_note_id, invoice_id) IN %s", (tuple(wrong),))
        self._execute_values("INSERT INTO stock_delivery_note_account_invoice_rel (delivery_note_id, invoice_id) VALUES %s ON CONFLICT DO NOTHING", missing)
        _logger.info("pickings: DDT ↔ invoice links from the 6.1 origin: %s added, %s removed", len(missing), len(wrong))

    def _ddt_invoice_states(self):
        """Invoice status of the outgoing DDT as in 6.1: to invoice, invoiced, nothing to invoice.

        A DDT is «to invoice» when one of its pickings is «2binvoiced» in 6.1, «invoiced» when all are invoiced or an
        invoice names it; the state follows (confirm / invoiced), drafts and cancelled DDT stay as they are.
        """
        cr = self.env.cr
        self.env.flush_all()
        invoice_state61 = {r["id"]: r["invoice_state"] for r in self.etl.rows("SELECT id, invoice_state FROM stock_picking WHERE type = 'out'")}
        reverse = self._reverse("stock_picking")
        cr.execute("""SELECT n.id, n.state, array_agg(p.id), bool_and(p.state = 'done'),
                             EXISTS (SELECT 1 FROM stock_delivery_note_account_invoice_rel r JOIN account_move m ON m.id = r.invoice_id
                                     WHERE r.delivery_note_id = n.id AND m.state != 'cancel')
                      FROM stock_delivery_note n JOIN stock_delivery_note_type t ON t.id = n.type_id
                      JOIN stock_picking p ON p.delivery_note_id = n.id
                      WHERE t.code = 'outgoing' AND n.state != 'cancel' GROUP BY n.id""")
        values = []
        for note, state, pickings, done, linked in cr.fetchall():
            status61 = {invoice_state61.get(reverse.get(picking)) for picking in pickings}
            if "2binvoiced" in status61:
                status = "to invoice"
            elif status61 == {"invoiced"} or linked:
                status = "invoiced"
            else:
                status = "no"
            if not done:
                new_state = "draft"
            else:
                new_state = "invoiced" if status == "invoiced" else "confirm"
            values.append((note, new_state, status))
        self._execute_values(
            "UPDATE stock_delivery_note AS n SET state = v.state, invoice_status = v.status FROM (VALUES %s) AS v(id, state, status) "
            "WHERE n.id = v.id AND (n.state, n.invoice_status) IS DISTINCT FROM (v.state, v.status)", values)
        # the lines follow the DDT: a line without an order line is never «to invoice» (nothing to invoice it from)
        self._execute_values(
            "UPDATE stock_delivery_note_line AS l SET invoice_status = CASE WHEN v.status = 'to invoice' AND l.sale_line_id IS NULL THEN 'no' ELSE v.status END "
            "FROM (VALUES %s) AS v(id, state, status) WHERE l.delivery_note_id = v.id", values)
        # a cancelled DDT has nothing to invoice, whatever its picking said in 6.1
        cr.execute("""UPDATE stock_delivery_note_line l SET invoice_status = 'no' FROM stock_delivery_note n
                      WHERE n.id = l.delivery_note_id AND n.state = 'cancel' AND l.invoice_status != 'no'""")
        cr.execute("UPDATE stock_delivery_note SET invoice_status = 'no' WHERE state = 'cancel' AND invoice_status != 'no'")
        self.env.invalidate_all()
        # the order lines of the DDT to invoice are proposed again (fornitureospedaliere_base, stock_delivery_note.py)
        to_invoice = [note for note, _s, status in values if status == "to invoice"]
        lines = self.env["stock.delivery.note"].browse(to_invoice).line_ids.sale_line_id
        if lines:
            self.env.add_to_compute(lines._fields["invoice_status"], lines)
            self.env.flush_all()
            self.env.add_to_compute(lines.order_id._fields["invoice_status"], lines.order_id)
            self.env.flush_all()
        _logger.info("pickings: outgoing DDT invoice status %s", dict(Counter((s, st) for _n, s, st in values)))

    def _rebuild_quants(self):
        """Quants = sum of the done move lines by product, internal location and lot.

        why: the moves are written done in SQL (see ``_finalize_moves``), so 19 did not move the quants; rebuilding
        them from every done move line keeps quants and history consistent, whoever wrote the lines.
        """
        self.env.flush_all()
        cr = self.env.cr
        cr.execute("LOCK TABLE stock_quant IN EXCLUSIVE MODE")
        cr.execute("""DELETE FROM stock_quant q USING stock_location l
                      WHERE l.id = q.location_id AND l.usage IN ('internal', 'transit')""")
        cr.execute("""
            WITH flows AS (
                SELECT ml.product_id, ml.location_dest_id AS location_id, ml.lot_id, ml.quantity_product_uom AS qty, ml.date
                  FROM stock_move_line ml WHERE ml.state = 'done'
                UNION ALL
                SELECT ml.product_id, ml.location_id, ml.lot_id, -ml.quantity_product_uom, NULL
                  FROM stock_move_line ml WHERE ml.state = 'done'
            )
            INSERT INTO stock_quant (product_id, company_id, location_id, lot_id, quantity, reserved_quantity, in_date,
                                     inventory_quantity_set, create_uid, write_uid, create_date, write_date)
            SELECT f.product_id, l.company_id, f.location_id, f.lot_id, sum(f.qty), 0, coalesce(min(f.date), now() at time zone 'UTC'),
                   false, %s, %s, now() at time zone 'UTC', now() at time zone 'UTC'
              FROM flows f
              JOIN stock_location l ON l.id = f.location_id AND l.usage IN ('internal', 'transit')
              JOIN product_product p ON p.id = f.product_id
              JOIN product_template t ON t.id = p.product_tmpl_id AND t.is_storable
             GROUP BY f.product_id, l.company_id, f.location_id, f.lot_id
            HAVING round(sum(f.qty), 6) <> 0""", (self.env.uid, self.env.uid))
        self.env.invalidate_all()
        cr.execute("SELECT count(*), coalesce(sum(quantity), 0) FROM stock_quant")
        count, total = cr.fetchone()
        _logger.info("pickings: quants rebuilt, %s quants, total quantity %s", count, total)

    # ============================================================== verify
    def _verify(self):
        """6.1 stock (sum of the done moves) vs 19 quants, by product, location and lot; states and DDT totals."""
        os.makedirs(self.report_dir, exist_ok=True)
        self._verify_states()
        self._verify_stock()
        self._verify_ddt()

    def _write(self, name, header, rows):
        with open(os.path.join(self.report_dir, name), "w", newline="") as fh:
            writer = csv.writer(fh, delimiter="\t")
            writer.writerow(header)
            writer.writerows(rows)

    def _verify_states(self):
        old = Counter((r["type"], r["state"]) for r in self.etl.rows("SELECT type, state FROM stock_picking"))
        cr = self.env.cr
        cr.execute("""SELECT d.name, p.state FROM stock_picking p
                      JOIN ir_model_data d ON d.res_id = p.id AND d.module = 'fo61' AND d.model = 'stock.picking'""")
        by_id = {int(name.rsplit("_", 1)[1]): state for name, state in cr.fetchall()}
        types = {r["id"]: r["type"] for r in self.etl.rows("SELECT id, type FROM stock_picking")}
        new = Counter()
        cross = Counter()
        for old_id, state in by_id.items():
            new[(types.get(old_id), state)] += 1
        for r in self.etl.rows("SELECT id, type, state FROM stock_picking"):
            cross[(r["type"], r["state"], by_id.get(r["id"], "-"))] += 1
        rows = [("state 6.1 → 19", t, s61, s19, n) for (t, s61, s19), n in sorted(cross.items())]
        rows += [("total 6.1", t, s, "", n) for (t, s), n in sorted(old.items())]
        rows += [("total 19", t, "", s, n) for (t, s), n in sorted(new.items())]
        cr.execute("SELECT state, count(*) FROM stock_move GROUP BY 1")
        rows += [("moves 19", "", "", s, n) for s, n in cr.fetchall()]
        rows += [("moves 6.1", "", r["state"], "", r["n"]) for r in self.etl.rows("SELECT state, count(*) AS n FROM stock_move GROUP BY 1")]
        cr.execute("SELECT state, count(*) FROM stock_delivery_note GROUP BY 1")
        rows += [("ddt 19", "", "", s, n) for s, n in cr.fetchall()]
        self._write("pickings_verify_states.tsv", ["section", "type", "state_61", "state_19", "count"], rows)

    def _verify_stock(self):
        cr = self.env.cr
        expected = defaultdict(float)
        expected_61 = defaultdict(float)
        loc_name = {r["id"]: r["name"] for r in self.etl.rows("SELECT id, name FROM stock_location")}
        moves = self.etl.rows(
            """SELECT id, product_id, prodlot_id, location_id, location_dest_id, product_qty, product_uom
               FROM stock_move WHERE state = 'done' AND (location_id = ANY(%s) OR location_dest_id = ANY(%s))""",
            (list(INTERNAL_61), list(INTERNAL_61)))
        cr.execute("SELECT d.name, ml.lot_id FROM stock_move_line ml JOIN ir_model_data d ON d.res_id = ml.move_id "
                   "AND d.module = 'fo61' AND d.model = 'stock.move'")
        lot_of_move = {int(name.rsplit("_", 1)[1]): lot for name, lot in cr.fetchall()}
        migrated = self.etl.id_map("stock_move")
        skipped = defaultdict(float)
        for m in moves:
            qty61 = float(m["product_qty"] or 0)
            uom61 = m["product_uom"]
            for loc, sign in ((m["location_dest_id"], 1), (m["location_id"], -1)):
                if loc not in INTERNAL_61:
                    continue
                expected_61[(m["product_id"], loc, m["prodlot_id"], uom61)] += sign * qty61
                product = self.etl.new_id("product_variant", m["product_id"])
                key = (product, self.locations.get(loc), lot_of_move.get(m["id"]) if m["id"] in migrated else None)
                if m["id"] not in migrated:
                    skipped[key] += sign * qty61
                    continue
                expected[key] += sign * qty61
        cr.execute("SELECT product_id, location_id, lot_id, sum(quantity) FROM stock_quant GROUP BY 1, 2, 3")
        actual = {(p, loc, lot): float(q) for p, loc, lot, q in cr.fetchall()}
        cr.execute("""SELECT p.id, p.default_code, t.is_storable, t.tracking FROM product_product p
                      JOIN product_template t ON t.id = p.product_tmpl_id""")
        products = {pid: (code, storable, tracking) for pid, code, storable, tracking in cr.fetchall()}
        cr.execute("SELECT id, complete_name FROM stock_location")
        locations = dict(cr.fetchall())
        cr.execute("SELECT id, name FROM stock_lot")
        lots = dict(cr.fetchall())
        # 19 move quantities are in the move UoM; quants in the product UoM: compare on the 19 move lines
        cr.execute("""SELECT ml.product_id, ml.location_dest_id, ml.lot_id, sum(ml.quantity_product_uom), sum(ml.quantity)
                      FROM stock_move_line ml WHERE ml.state = 'done' GROUP BY 1, 2, 3""")
        inflow = {(p, loc, lot): (float(a), float(b)) for p, loc, lot, a, b in cr.fetchall()}
        cr.execute("""SELECT ml.product_id, ml.location_id, ml.lot_id, sum(ml.quantity_product_uom), sum(ml.quantity)
                      FROM stock_move_line ml WHERE ml.state = 'done' GROUP BY 1, 2, 3""")
        outflow = {(p, loc, lot): (float(a), float(b)) for p, loc, lot, a, b in cr.fetchall()}
        rows, categories = [], Counter()
        for key in sorted(set(expected) | set(actual) | set(skipped), key=lambda k: tuple(x or 0 for x in k)):
            product, loc, lot = key
            if loc not in {self.locations.get(i) for i in INTERNAL_61}:
                continue
            qty61 = round(expected.get(key, 0.0) + skipped.get(key, 0.0), 4)
            qty19 = round(actual.get(key, 0.0), 4)
            if abs(qty61 - qty19) < 0.0005:
                continue
            code, storable, tracking = products.get(product, ("?", None, None))
            moved_uom = inflow.get(key, (0, 0))[0] - outflow.get(key, (0, 0))[0]
            moved_move_uom = inflow.get(key, (0, 0))[1] - outflow.get(key, (0, 0))[1]
            if product is None:
                category = "product_not_migrated"
            elif skipped.get(key):
                category = "moves_not_migrated"
            elif not storable:
                category = "not_storable_in_19"
            elif abs(moved_move_uom - qty61) < 0.0005 and abs(moved_uom - qty19) < 0.0005:
                category = "uom_conversion"
            else:
                category = "other"
            categories[category] += 1
            rows.append((category, code, locations.get(loc, loc), lots.get(lot, "") if lot else "", qty61, qty19, round(qty19 - qty61, 4)))
        self._write("pickings_verify.tsv", ["category", "product", "location", "lot", "qty_61", "qty_19", "diff"], rows)
        total61 = round(sum(v for k, v in expected_61.items()), 3)
        cr.execute("SELECT coalesce(sum(quantity), 0) FROM stock_quant")
        _logger.info("pickings verify: stock 6.1 (internal, move UoM) %s vs quants 19 %s; differences %s",
                     total61, cr.fetchone()[0], dict(categories))
        for category, count in categories.items():
            self.etl.issue("stock_differs", "stock_quant", category, category, f"{count} combinazioni prodotto/ubicazione/lotto: vedi pickings_verify.tsv")
        _logger.debug("locations 6.1: %s", loc_name)

    def _verify_ddt(self):
        """Value of the goods on each DDT: 6.1 done moves × order line price vs the 19 DDT untaxed total.

        The 6.1 picking ``amount_total`` is the untaxed total of the whole sale order (equal on 17.488 of 17.488
        pickings), not the value of the DDT: it is shown for reference only. The 6.1 value is computed like 19 does it:
        moved quantity × order line price × (1 - discount), kit components (product ≠ order line product) at 0.
        """
        cr = self.env.cr
        cr.execute("""SELECT n.id, n.name, n.state, n.untaxed_amount_total, array_agg(DISTINCT d.name),
                             bool_or(l.sale_line_id IS NOT NULL AND l.product_id <> sl.product_id),
                             bool_or(l.id IS NOT NULL AND l.sale_line_id IS NULL), count(l.id),
                             bool_or(l.sale_line_id IS NOT NULL AND l.product_qty <> 1 AND l.price_unit <> 0
                                     AND NOT EXISTS (SELECT 1 FROM account_tax_stock_delivery_note_line_rel r JOIN account_tax t ON t.id = r.account_tax_id
                                                     WHERE r.stock_delivery_note_line_id = l.id AND t.active))
                      FROM stock_delivery_note n JOIN stock_picking p ON p.delivery_note_id = n.id
                      JOIN ir_model_data d ON d.res_id = p.id AND d.module = 'fo61' AND d.model = 'stock.picking'
                      LEFT JOIN stock_delivery_note_line l ON l.delivery_note_id = n.id
                      LEFT JOIN sale_order_line sl ON sl.id = l.sale_line_id
                      GROUP BY n.id""")
        notes = cr.fetchall()
        amounts = {r["id"]: float(r["value"] or 0) for r in self.etl.rows(
            """SELECT m.picking_id AS id,
                      sum(CASE WHEN m.product_id = sl.product_id
                               THEN round(m.product_qty * sl.price_unit * (1 - coalesce(sl.discount, 0) / 100), 2) ELSE 0 END) AS value
               FROM stock_move m JOIN stock_picking p ON p.id = m.picking_id
               JOIN sale_order_line sl ON sl.id = m.sale_line_id
               WHERE coalesce(p.ddt_number, '') <> '' AND m.state = 'done'
               GROUP BY m.picking_id""")}
        rows, categories = [], Counter()
        for _note_id, name, state, total19, xmlids, has_kit, has_unpriced, nlines, untaxed_line in notes:
            total61 = round(sum(amounts.get(int(x.rsplit("_", 1)[1]), 0.0) for x in xmlids), 2)
            total19 = round(float(total19 or 0), 2)
            diff = round(total19 - total61, 2)
            if abs(diff) < 0.005:
                categories["same"] += 1
                continue
            if state == "cancel":
                category = "cancelled"  # a cancelled DDT has no lines in 19
            elif not nlines:
                category = "no_lines"
            elif untaxed_line:
                # l10n_it_delivery_note: a line without taxes is worth its unit price, not price × quantity
                # (stock_delivery_note_line._compute_amount, origin/19.0 of 01/12/2026); archived taxes (the 6.1
                # replicas «(6.1)» of the old invoices) count as no tax because the many2many hides them
                category = "oca_line_without_tax"
            elif has_kit:
                category = "kit_components"
            elif has_unpriced and total19 == 0:
                category = "moves_without_order_line"
            elif abs(diff) <= 0.05:
                category = "rounding"
            else:
                category = "other"
            categories[category] += 1
            rows.append((category, name, state, total61, total19, diff))
        rows.sort(key=lambda r: (r[0], -abs(r[5])))
        self._write("pickings_ddt_verify.tsv", ["category", "ddt", "state_19", "untaxed_61", "untaxed_19", "diff"], rows)
        _logger.info("pickings verify: %s DDT, by category %s", len(notes), dict(categories))
        for category, count in categories.items():
            if category != "same":
                self.etl.issue("ddt_total_differs", "stock_delivery_note", category, category, f"{count} DDT: vedi pickings_ddt_verify.tsv")
