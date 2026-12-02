"""Step «repairs»: 6.1 repair orders → repair.order (core), technical reports → fsm.order (scelta A, Carlo 01/12).

6.1 shape (measured on the 01/12/2026 dump):
- repair_order 17.475, 2014-11 → 2026-12: done 16.902, draft 401, 2binvoiced 94, analyzing 39, cancel 16,
  wait_outgo 7, under_repair 7, confirmed 5, ready 4. All «on site». 17.474 with a machine; customer_id differs from
  the machine owner on 6.751 repairs and the site (partner_address_id) from the machine site on 1.534: the repair
  keeps its own customer and site, the ward comes from the machine only when the site is the same.
- custom fields with values: numero_ordine 7.282, data_ordine 6.997, cig 2.632, codice_commessa_convenzione 2.363,
  cup 0 (not migrated), contatto 836, payment_issue 2.339, note_riparazione 424, internal_notes 43,
  tipo_contratto_id 123, contract_id 190 (step «contracts»). manufacturer_pname/pref are copies of the product
  name/code taken at creation (2.604 differ after later renames): not migrated, the product is there.
- rapporto_tecnico 22.812: done 22.241, draft 571; 21 without repair. user_done_id (executor) is never filled,
  signature 0. Hours: customer 60.899, lab 8.404, travel 22.470; km on 270.
- righe_rapporto_tecnico 19.458 (17.767 with a done stock move of the «auto» DDT picking, 1.691 without a move,
  mostly 2016); prodotti_rigenerati 2.561 (2.555 with a move of the internal picking, 507 of them cancelled).
- repair_type_category 13 (intervention types, 2 levels), repair_delay_category 9 (7.529 links on 7.496 repairs).
- repair_sale_order (quotation) 17.075 on 17.075 repairs: 371 imported as orders by the sales step
  (repair_sale_order_<id>), the other 16.704 (13.704 cancelled, 3.341 draft... minus the imported) only as a note.

19 shape:
- repair.order: state mapped (STATE_MAP), the exact 6.1 state in legacy_state; equipment, service location, fault,
  customer order data and contact in fornitureospedaliere_base fields; sale_order_id = the «Consuntivo»
  (temp_sale_order_<id> of the sales step); quotation_id = the imported quotation; delay reasons → repair.tags;
  intervention types → fsm.tag. State written on create: no confirm/done action runs, so no stock move.
- fsm.order (one per report, repair_id): stage New/Completed, technician → fsm.person of the user, main
  intervention type → fsm.order.type (internal type «fsm», never «repair»: fieldservice_repair would create a
  repair order per visit), all types → fsm tags; hours, km, texts in fornitureospedaliere_base fields.
- materials: the stock moves and the DDT picking of the pickings step get fsm_order_id (SQL); the 6.1 lists are kept
  as read-only tables on the visit (lines without a stock move are only there).

Run per year of the repair (``--year 2016``); without --year: what is left (reports without repair), then the
verification → repairs_verify.tsv.
"""

import csv
import logging
import os
from collections import Counter, defaultdict
from datetime import datetime, time

import psycopg2.extras
import pytz
from markupsafe import Markup, escape

from odoo import Command
from odoo.tools import plaintext2html

from .common import QUIET

_logger = logging.getLogger("fo_etl")

BATCH = 200
TZ = pytz.timezone("Europe/Rome")

# why: 19 has 5 states; «2binvoiced» is a repaired machine waiting for the invoice, which in 19 lives on the
# sale order (Consuntivo), so the repair is done; «wait_outgo» still has to leave the workshop
STATE_MAP = {
    "draft": "draft",
    "confirmed": "confirmed",
    "analyzing": "confirmed",
    "ready": "confirmed",
    "under_repair": "under_repair",
    "wait_outgo": "under_repair",
    "2binvoiced": "done",
    "done": "done",
    "cancel": "cancel",
}
SO_STATE_LABELS = {"draft": "bozza", "cancel": "annullato", "done": "chiuso", "invoice_except": "eccezione fattura",
                   "manual": "da fatturare", "progress": "in corso", "send_to_customer": "da inviare",
                   "wait_customer_validation": "in attesa del cliente"}


def _clean(value):
    value = (value or "").strip()
    return value or False


def _text_html(value):
    value = _clean(value)
    return plaintext2html(value) if value else False


def _local_midnight(day):
    """6.1 stores a day; 19 a UTC datetime: the start of that day in Rome, so every screen shows the same day."""
    if not day:
        return False
    return TZ.localize(datetime.combine(day, time())).astimezone(pytz.utc).replace(tzinfo=None)


def _qty(value):
    return f"{value:g}".replace(".", ",") if value is not None else ""


def _money(value):
    return f"{float(value or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


class RepairStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.year = etl.options.get("year")
        self.commit = etl.options.get("commit")

    # ================================================================== run
    def run(self):
        before = self._side_counts()
        self._reference_data()
        where = "WHERE extract(year FROM r.order_date) = %s" if self.year else ""
        repairs = self.etl.rows(
            f"""SELECT r.*, m.address_id AS machine_site, m.presidio_id AS machine_ward
                FROM repair_order r LEFT JOIN repair_machine m ON m.id = r.machine_id {where} ORDER BY r.order_date, r.id""",
            (self.year,) if self.year else None,
        )
        done = self.etl.id_map("repair_order")
        todo = [r for r in repairs if r["id"] not in done]
        _logger.info("repairs %s: %s repairs, %s to import", self.year or "all", len(repairs), len(todo))
        for start in range(0, len(todo), BATCH):
            chunk = todo[start:start + BATCH]
            self._load_chunk(chunk)
            self._visits([r["id"] for r in chunk])
            if self.commit:
                self.env.cr.commit()  # one batch at a time: a re-run resumes after the last committed batch
            _logger.info("repairs %s: %s/%s", self.year or "all", start + len(chunk), len(todo))
        if not self.year:
            self._fill_missing_locations()
            # visits left behind: reports without repair, or whose repair was imported before its visits
            self._visits(None)
            if self.commit:
                self.env.cr.commit()
            self._verify()
        after = self._side_counts()
        _logger.info("repairs side effects (before → after): %s", {k: (before[k], after[k]) for k in before})

    def _side_counts(self):
        self.env.flush_all()
        cr = self.env.cr
        out = {}
        for table in ("stock_move", "stock_picking", "account_move", "sale_order", "purchase_order", "mail_mail",
                      "stock_reference", "repair_order", "fsm_order", "mail_message", "account_analytic_line"):
            cr.execute(f"SELECT count(*) FROM {table}")  # table names are constants
            out[table] = cr.fetchone()[0]
        return out

    # ======================================================= reference data
    def _reference_data(self):
        # why: the intervention types are fsm tags, shown on the order only to the «Manage Tags» group
        tag_group = self.env.ref("fieldservice.group_fsm_tag")
        user_group = self.env.ref("base.group_user")
        if tag_group not in user_group.implied_ids:
            user_group.write({"implied_ids": [Command.link(tag_group.id)]})
            _logger.info("repairs: «Manage Tags» of Field Service enabled for internal users")
        cats = self.etl.rows("SELECT id, name, code, parent_id, active FROM repair_type_category ORDER BY parent_id NULLS FIRST, id")
        for parents_first in (True, False):
            items = [(c["id"], {"name": c["name"].strip(" ."), "parent_id": self.etl.new_id("repair_type_category", c["parent_id"])})
                     for c in cats if (c["parent_id"] is None) == parents_first]
            self.etl.create_batch("repair_type_category", "fsm.tag", items, context=QUIET)
        # main intervention type of a report (class zero = a top category) → fsm.order.type
        classes = self.etl.id_map("repair_type_class")
        new = [c for c in cats if c["parent_id"] is None and c["id"] not in classes]
        if new:
            types = self.env["fsm.order.type"].with_context(**QUIET).create([{"name": c["name"].strip(" ."), "internal_type": "fsm"} for c in new])
            self.etl.bind("repair_type_class", "fsm.order.type", [(c["id"], t.id) for c, t in zip(new, types)])
        delays = self.etl.rows("SELECT id, name FROM repair_delay_category ORDER BY id")
        existing = {t.name: t.id for t in self.env["repair.tags"].search([])}
        mapped = self.etl.id_map("repair_delay_category")
        reuse = [(d["id"], existing[d["name"].strip()]) for d in delays if d["id"] not in mapped and d["name"].strip() in existing]
        self.etl.bind("repair_delay_category", "repair.tags", reuse)
        self.etl.create_batch("repair_delay_category", "repair.tags", [(d["id"], {"name": d["name"].strip()}) for d in delays], context=QUIET)
        # technicians: one fsm.person per 6.1 user who wrote a report or was assigned a repair
        users = self.etl.rows("SELECT DISTINCT user_id FROM rapporto_tecnico WHERE user_id IS NOT NULL UNION SELECT DISTINCT user_id FROM repair_order WHERE user_id IS NOT NULL")
        persons = self.etl.id_map("res_users_person")
        pairs, todo = [], []
        Person = self.env["fsm.person"].with_context(active_test=False)
        for u in users:
            if u["user_id"] in persons:
                continue
            user = self.env["res.users"].browse(self.etl.new_id("res_users", u["user_id"])).exists()
            if not user:
                self.etl.issue("technician_unmapped", "res_users", u["user_id"], "", "utente 6.1 non migrato: rapporti senza tecnico")
                continue
            person = Person.search([("partner_id", "=", user.partner_id.id)], limit=1)
            if person:
                pairs.append((u["user_id"], person.id))
            else:
                todo.append((u["user_id"], user))
        if todo:
            created = Person.with_context(**QUIET).create([{"partner_id": user.partner_id.id} for _uid, user in todo])
            pairs += [(uid, p.id) for (uid, _user), p in zip(todo, created)]
        self.etl.bind("res_users_person", "fsm.person", pairs)

    # ============================================================== repairs
    def _load_chunk(self, chunk):
        ids = [r["id"] for r in chunk]
        lots = self.etl.id_map("stock_production_lot")
        equipments = self.etl.id_map("repair_machine")
        eq_recs = {e.id: e for e in self.env["fsm.equipment"].browse([equipments[r["machine_id"]] for r in chunk if r["machine_id"] in equipments])}
        types_of = defaultdict(list)
        for row in self.etl.rows("SELECT repair_order_id, repair_type_category_id FROM repair_order_repair_type_category_rel WHERE repair_order_id = ANY(%s)", (ids,)):
            types_of[row["repair_order_id"]].append(row["repair_type_category_id"])
        delays_of = defaultdict(list)
        for row in self.etl.rows("SELECT repair_order_id, repair_delay_category_id FROM repair_delay_category_repair_order_rel WHERE repair_order_id = ANY(%s)", (ids,)):
            delays_of[row["repair_order_id"]].append(row["repair_delay_category_id"])
        quotation_ids = [r["so_id"] for r in chunk if r["so_id"]]
        quotations = {q["id"]: q for q in self.etl.rows(
            """SELECT rs.id, so.id AS so_id, so.name, so.state, so.date_order, so.amount_untaxed, so.amount_total, so.create_date
               FROM repair_sale_order rs JOIN sale_order so ON so.id = rs.sale_order_id WHERE rs.id = ANY(%s)""", (quotation_ids,))} if quotation_ids else {}
        Lot = self.env["stock.lot"]
        items, notes = [], {}
        for r in chunk:
            label = r["name"]
            equipment = eq_recs.get(equipments.get(r["machine_id"]))
            if r["machine_id"] and not equipment:
                self.etl.issue("machine_unmapped", "repair_order", r["id"], label, f"macchina 6.1 {r['machine_id']} non migrata")
            location = self._location(r, equipment)
            if not location:
                self.etl.issue("location_missing", "repair_order", r["id"], label, "né presidio né macchina: riparazione senza luogo")
            product = self.etl.new_id("product_variant", r["product_id"])
            if not product:
                self.etl.issue("product_unmapped", "repair_order", r["id"], label, f"prodotto 6.1 {r['product_id']}")
            lot = lots.get(r["serial"]) if r["serial"] else False
            if not lot and equipment and equipment.lot_id and equipment.lot_id.product_id.id == product:
                lot = equipment.lot_id.id
            if lot and Lot.browse(lot).product_id.id != product:
                self.etl.issue("lot_other_product", "repair_order", r["id"], label, f"lotto {Lot.browse(lot).name} di un altro prodotto: non collegato")
                lot = False
            partner = self.etl.new_id("res_partner", r["customer_id"])
            if not partner:
                self.etl.issue("partner_unmapped", "repair_order", r["id"], label, f"cliente 6.1 {r['customer_id']}")
            sale_order = self.etl.new_id("temp_sale_order", r["temp_so_id"]) or self.etl.new_id("sale_order", r["temp_sale_id"])
            if (r["temp_so_id"] or r["temp_sale_id"]) and not sale_order:
                self.etl.issue("consuntivo_unmapped", "repair_order", r["id"], label, f"consuntivo 6.1 temp {r['temp_so_id']} / ordine {r['temp_sale_id']} non migrato")
            quotation = self.etl.new_id("repair_sale_order", r["so_id"])
            q = quotations.get(r["so_id"])
            if q and not quotation:
                notes[r["id"]] = (Markup("<p>Preventivo di riparazione in OpenERP 6.1 (non importato come ordine): %s</p>") % (
                    f"{q['name']} del {q['date_order']:%d/%m/%Y}, stato «{SO_STATE_LABELS.get(q['state'], q['state'])}», "
                    f"imponibile {_money(q['amount_untaxed'])} €, totale {_money(q['amount_total'])} €"), q["create_date"])
            if r["state"] not in STATE_MAP:
                self.etl.issue("state_unmapped", "repair_order", r["id"], label, r["state"])
            intervention = [self.etl.new_id("repair_type_category", c) for c in types_of.get(r["id"], [])]
            delays = [self.etl.new_id("repair_delay_category", c) for c in delays_of.get(r["id"], [])]
            items.append((r["id"], {
                "name": r["name"],
                "state": STATE_MAP.get(r["state"], "draft"),
                "legacy_state": r["state"],
                "partner_id": partner,
                "user_id": self.etl.new_id("res_users", r["user_id"]),
                "product_id": product,
                "product_qty": 1.0,
                "lot_id": lot,
                "schedule_date": _local_midnight(r["order_date"]) or r["create_date"],
                "under_warranty": bool(r["under_warranty"]),
                "internal_notes": _text_html(r["internal_notes"]),
                "fault_description": _clean(r["description"]),
                "repair_note": _clean(r["note_riparazione"]),
                "customer_ref": _clean(r["customer_ref"]),
                "customer_ref_date": r["customer_ref_date"],
                "electronic_order_number": _clean(r["numero_ordine"]),
                "electronic_order_date": r["data_ordine"],
                "cig": _clean(r["cig"]),
                "convention_code": _clean(r["codice_commessa_convenzione"]),
                "contact_name": _clean(r["contatto"]),
                "contact_phone": _clean(r["contact_number"]) or _clean(r["phone"]) or _clean(r["cell_phone"]),
                "contact_email": _clean(r["email"]),
                "repair_end_date": r["date_end"],
                "delay_days": r["delta_date"] or 0,
                "payment_issue": r["payment_issue"] or False,
                "legacy_invoice_method": r["invoice_method"] or False,
                "intervention_tag_ids": [Command.set([t for t in intervention if t])],
                "tag_ids": [Command.set([t for t in delays if t])],
                "agreement_id": self.etl.new_id("repair_contract", r["contract_id"]),
                "agreement_type_id": self.etl.new_id("repair_type_contract", r["tipo_contratto_id"]),
                "sale_order_id": sale_order,
                "quotation_id": quotation,
                "equipment_id": equipment.id if equipment else False,
                "fsm_location_id": location,
            }))
        records = self.etl.create_batch("repair_order", "repair.order", items, context=QUIET)
        if notes:
            new = self.etl.id_map("repair_order")
            bodies = {new[old]: body for old, (body, _d) in notes.items() if old in new}
            dates = {new[old]: d for old, (_b, d) in notes.items() if old in new}
            messages = self.env["repair.order"].browse(list(bodies)).with_context(**QUIET)._message_log_batch(bodies=bodies, message_type="comment")
            self._values("UPDATE mail_message AS m SET date = v.d FROM (VALUES %s) AS v(id, d) WHERE m.id = v.id",
                         [(m.id, dates[m.res_id]) for m in messages if dates.get(m.res_id)])
        return records

    def _location(self, r, equipment):
        """Site of the repair; its ward when the machine stood in that same site (machine moved later: 1.534 repairs)."""
        site = self.etl.new_id("fsm_site", r["partner_address_id"])
        ward = self.etl.new_id("res_partner_address_reparto", r["machine_ward"])
        if ward and (not r["partner_address_id"] or r["machine_site"] == r["partner_address_id"]):
            return ward
        if site:
            return site
        if equipment and equipment.location_id:
            return equipment.location_id.id
        return self._customer_location(r)

    def _customer_location(self, r):
        """Machine without site (24/1053): the customer's only site, when it has exactly one; deduced, never invented."""
        partner = self.etl.new_id("res_partner", r["customer_id"])
        sites = self.env["fsm.location"].search([("owner_id", "=", partner), ("parent_id", "=", False)]) if partner else []
        if len(sites) == 1:
            self.etl.issue("location_deduced", "repair_order", r["id"], r["name"], f"né presidio né macchina con luogo: unico presidio del cliente «{sites.display_name}»")
            return sites.id
        return False

    def _fill_missing_locations(self):
        repairs = self.etl.id_map("repair_order")
        empty = self.env["repair.order"].search([("id", "in", list(repairs.values())), ("fsm_location_id", "=", False)])
        if not empty:
            return
        back = {v: k for k, v in repairs.items()}
        rows = {r["id"]: r for r in self.etl.rows("SELECT id, name, customer_id FROM repair_order WHERE id = ANY(%s)", ([back[x] for x in empty.ids],))}
        for repair in empty:
            location = self._customer_location(rows[back[repair.id]])
            if location:
                repair.with_context(**QUIET).write({"fsm_location_id": location})
                self.etl.stamp("repair_order", "repair.order", [(back[repair.id], repair.id)])  # the write moved write_date

    # =============================================================== visits
    def _visits(self, repair_ids):
        """Reports of these 6.1 repairs (None: every report not imported yet)."""
        if repair_ids is None:
            rows = self.etl.rows("SELECT * FROM rapporto_tecnico ORDER BY date, id")
        else:
            rows = self.etl.rows("SELECT * FROM rapporto_tecnico WHERE repair_order_id = ANY(%s) ORDER BY date, id", (repair_ids,))
        done = self.etl.id_map("rapporto_tecnico")
        rows = [r for r in rows if r["id"] not in done]
        if not rows:
            return
        for start in range(0, len(rows), BATCH):
            self._visit_chunk(rows[start:start + BATCH])
            if repair_ids is None and self.commit:
                self.env.cr.commit()

    def _visit_chunk(self, rows):
        ids = [r["id"] for r in rows]
        repairs = self.etl.id_map("repair_order")
        rep_recs = {x.id: x for x in self.env["repair.order"].browse([repairs[r["repair_order_id"]] for r in rows if r["repair_order_id"] in repairs])}
        tags_of = defaultdict(list)
        for row in self.etl.rows("SELECT rapporto_tecnico_id, repair_type_category_id FROM rapporto_tecnico_repair_type_category_rel WHERE rapporto_tecnico_id = ANY(%s)", (ids,)):
            tags_of[row["rapporto_tecnico_id"]].append(row["repair_type_category_id"])
        used = defaultdict(list)
        for row in self.etl.rows(
            """SELECT l.*, pp.default_code, pt.name AS product_name, lot.name AS lot_name, sp.name AS picking_name, m.state AS move_state
               FROM righe_rapporto_tecnico l JOIN product_product pp ON pp.id = l.product_id JOIN product_template pt ON pt.id = pp.product_tmpl_id
               LEFT JOIN stock_production_lot lot ON lot.id = l.prodlot_id LEFT JOIN stock_move m ON m.id = l.move_id
               LEFT JOIN stock_picking sp ON sp.id = m.picking_id
               WHERE l.rapporto_tecnico_id = ANY(%s) ORDER BY l.id""", (ids,)):
            used[row["rapporto_tecnico_id"]].append(row)
        regen = defaultdict(list)
        for row in self.etl.rows(
            """SELECT l.*, pp.default_code, pt.name AS product_name, lot.name AS lot_name, sp.name AS picking_name, m.state AS move_state
               FROM prodotti_rigenerati_rapporto_tecnico l JOIN product_product pp ON pp.id = l.product_id JOIN product_template pt ON pt.id = pp.product_tmpl_id
               LEFT JOIN stock_production_lot lot ON lot.id = l.prodlot_id LEFT JOIN stock_move m ON m.id = l.move_id
               LEFT JOIN stock_picking sp ON sp.id = m.picking_id
               WHERE l.rapporto_tecnico_id = ANY(%s) ORDER BY l.id""", (ids,)):
            regen[row["rapporto_tecnico_id"]].append(row)
        new_stage = self.env.ref("fieldservice.fsm_stage_new").id
        done_stage = self.env.ref("fieldservice.fsm_stage_completed").id
        items, links = [], []
        for r in rows:
            label = r["name"]
            repair = rep_recs.get(repairs.get(r["repair_order_id"]))
            if not repair:
                if r["repair_order_id"]:
                    self.etl.issue("visit_repair_unmapped", "rapporto_tecnico", r["id"], label, f"riparazione 6.1 {r['repair_order_id']} non migrata")
                else:
                    self.etl.issue("visit_without_repair", "rapporto_tecnico", r["id"], label, f"rapporto senza riparazione in 6.1 (stato {r['state']}): non importato")
                continue
            location = repair.fsm_location_id.id or repair.equipment_id.location_id.id
            if not location:
                self.etl.issue("visit_location_missing", "rapporto_tecnico", r["id"], label, "riparazione senza luogo: rapporto non importato")
                continue
            person = self.etl.new_id("res_users_person", r["user_id"])
            if r["date"] and not 2010 <= r["date"].year <= 2027:
                self.etl.issue("visit_date_odd", "rapporto_tecnico", r["id"], label, f"data {r['date']} riportata com'è")
            if not r["date"]:
                self.etl.issue("visit_date_missing", "rapporto_tecnico", r["id"], label, f"senza data in 6.1 (stato {r['state']}): data visita vuota")
            start = _local_midnight(r["date"])
            description = Markup("")
            if repair.fault_description:
                description += plaintext2html(repair.fault_description)
            if _clean(r["note"]):
                description += Markup("<p><b>Note interne:</b></p>") + plaintext2html(r["note"].strip())
            tags = [self.etl.new_id("repair_type_category", c) for c in tags_of.get(r["id"], [])]
            items.append((r["id"], {
                "name": r["name"],
                "repair_id": repair.id,
                "location_id": location,
                "equipment_ids": [Command.set(repair.equipment_id.ids)],
                "person_id": person,
                "type": self.etl.new_id("repair_type_class", r["tipo_intervento_class_zero_id"]),
                "tag_ids": [Command.set([t for t in tags if t])],
                "stage_id": done_stage if r["state"] == "done" else new_stage,
                "visit_date": r["date"],
                "request_early": start or r["create_date"],
                "scheduled_date_start": start,
                "date_start": start,
                "customer_hours": r["ore_cliente"] or 0.0,
                "lab_hours": r["ore_laboratorio"] or 0.0,
                "travel_hours": r["ore_viaggio"] or 0.0,
                "distance_km": r["distance"] or 0.0,
                "travel_duration": r["duration"] or 0.0,
                "travel_zone": _clean(r["trasferta"]),
                "fault_search": _clean(r["ricerca_guasto"]),
                "fault_found": _clean(r["guasto_riscontrato"]),
                "functional_check": _clean(r["verifica_funzionale"]),
                "resolution": _text_html(r["lavoro_eseguito"]),
                "description": description or False,
                "is_partial": bool(r["parziale"]),
                "is_completed": bool(r["completato"]),
                "regeneration_value": float(r["rigeneration_value"] or 0),
                "regeneration_picking_id": self.etl.new_id("stock_picking", r["rigenerati_picking_id"]),
                "used_products_html": self._table(used.get(r["id"]), False),
                "regenerated_products_html": self._table(regen.get(r["id"]), True),
                "agreement_id": repair.agreement_id.id,
                "sale_id": repair.sale_order_id.id,
                "company_id": repair.company_id.id,
            }))
            if r["rigenerati_picking_id"] and not self.etl.new_id("stock_picking", r["rigenerati_picking_id"]):
                self.etl.issue("regeneration_picking_unmapped", "rapporto_tecnico", r["id"], label, f"picking 6.1 {r['rigenerati_picking_id']}")
            links.append(r)
        self.etl.create_batch("rapporto_tecnico", "fsm.order", items, context=QUIET)
        self._link_stock(links, used, regen)

    def _table(self, lines, regenerated):
        """The 6.1 list as it was, read-only: product, description, quantity, lot, the stock document."""
        if not lines:
            return False
        head = ["Prodotto", "Descrizione", "Quantità", "Lotto/Matricola", "Movimento"]
        if regenerated:
            head += ["Costo", "Subtotale"]
        rows = []
        for line in lines:
            product = f"[{line['default_code']}] {line['product_name']}" if line["default_code"] else line["product_name"]
            move = f"{line['picking_name'] or ''} ({line['move_state']})" if line["move_state"] else "nessun movimento"
            cells = [product, line["name"] or "", _qty(line["product_qty"]), line["lot_name"] or "", move]
            if regenerated:
                cells += [_money(line["standard_price"]), _money(line["subtotal"])]
            rows.append(Markup("<tr>%s</tr>") % Markup("").join(Markup("<td>%s</td>") % escape(c) for c in cells))
        header = Markup("").join(Markup("<th>%s</th>") % h for h in head)
        return Markup('<table class="table table-sm o_table"><thead><tr>%s</tr></thead><tbody>%s</tbody></table>') % (header, Markup("").join(rows))

    def _link_stock(self, rows, used, regen):
        """The DDT picking («auto», one per report) and the moves already migrated by the pickings step get the visit.

        SQL on purpose: a write on done pickings/moves goes through stock rules and tracking; nothing else changes.
        """
        visits = self.etl.id_map("rapporto_tecnico")
        pickings = self.etl.id_map("stock_picking")
        moves = self.etl.id_map("stock_move")
        pick_pairs, move_pairs = [], []
        for r in rows:
            visit = visits.get(r["id"])
            if not visit:
                continue
            if r["picking_id"]:
                if r["picking_id"] in pickings:
                    pick_pairs.append((pickings[r["picking_id"]], visit))
                else:
                    self.etl.issue("picking_unmapped", "rapporto_tecnico", r["id"], r["name"], f"DDT 6.1 {r['picking_id']} non migrato")
            for kind, lines in (("righe_rapporto_tecnico", used.get(r["id"], [])), ("prodotti_rigenerati_rapporto_tecnico", regen.get(r["id"], []))):
                for line in lines:
                    if not line["move_id"]:
                        continue
                    if line["move_id"] in moves:
                        move_pairs.append((moves[line["move_id"]], visit))
                    else:
                        self.etl.issue("material_move_unmapped", kind, line["id"], line["name"] or "", f"movimento 6.1 {line['move_id']} ({line['move_state']}) non migrato")
        self.env.flush_all()
        if pick_pairs:
            self._values("UPDATE stock_picking AS t SET fsm_order_id = v.f FROM (VALUES %s) AS v(id, f) WHERE t.id = v.id", pick_pairs)
        if move_pairs:
            self._values("UPDATE stock_move AS t SET fsm_order_id = v.f FROM (VALUES %s) AS v(id, f) WHERE t.id = v.id", move_pairs)
        self.env.invalidate_all()

    def _values(self, sql, values):
        if values:
            psycopg2.extras.execute_values(self.env.cr._obj, sql, values)

    # =============================================================== verify
    def _verify(self):
        """Counts by state, hours and the link to the Consuntivo, 6.1 vs 19 → repairs_verify.tsv."""
        self.env.flush_all()
        cr = self.env.cr
        repairs = self.etl.id_map("repair_order")
        visits = self.etl.id_map("rapporto_tecnico")
        src = {r["id"]: r for r in self.etl.rows(
            """SELECT r.id, r.name, r.state, so.amount_untaxed AS cons_untaxed, so.amount_total AS cons_total
               FROM repair_order r LEFT JOIN temp_sale_order t ON t.id = r.temp_so_id LEFT JOIN sale_order so ON so.id = coalesce(t.sale_order_id, r.temp_sale_id)""")}
        cr.execute("""SELECT r.id, r.state, r.legacy_state, so.amount_untaxed, so.amount_total, r.sale_order_id
                      FROM repair_order r LEFT JOIN sale_order so ON so.id = r.sale_order_id WHERE r.id = ANY(%s)""", (list(repairs.values()),))
        dst = {row[0]: row for row in cr.fetchall()}
        counts, diffs = Counter(), []
        for old, s in src.items():
            new = repairs.get(old)
            d = dst.get(new) if new else None
            counts[("repair", s["state"], d[1] if d else "(non migrata)")] += 1
            if not d:
                continue
            cu, ct = float(s["cons_untaxed"] or 0), float(s["cons_total"] or 0)
            du, dt = float(d[3] or 0), float(d[4] or 0)
            if (s["cons_total"] is not None) != bool(d[5]) or abs(du - cu) >= 0.01 or abs(dt - ct) >= 0.01:
                diffs.append(["repair", old, s["name"], s["state"], d[1], f"{cu:.2f}", f"{du:.2f}", f"{du - cu:+.2f}", f"{ct:.2f}", f"{dt:.2f}", f"{dt - ct:+.2f}"])
        vsrc = {r["id"]: r for r in self.etl.rows(
            "SELECT id, name, state, ore_cliente, ore_laboratorio, ore_viaggio, distance, rigeneration_value FROM rapporto_tecnico")}
        cr.execute("""SELECT o.id, s.name->>'en_US', o.customer_hours, o.lab_hours, o.travel_hours, o.distance_km, o.regeneration_value
                      FROM fsm_order o JOIN fsm_stage s ON s.id = o.stage_id WHERE o.id = ANY(%s)""", (list(visits.values()),))
        vdst = {row[0]: row for row in cr.fetchall()}
        sums = defaultdict(lambda: [0.0, 0.0])
        for old, s in vsrc.items():
            d = vdst.get(visits.get(old))
            counts[("visit", s["state"], d[1] if d else "(non migrato)")] += 1
            if not d:
                continue
            pairs = (("ore cliente", s["ore_cliente"], d[2]), ("ore laboratorio", s["ore_laboratorio"], d[3]), ("ore viaggio", s["ore_viaggio"], d[4]),
                     ("km", s["distance"], d[5]), ("valore rigenerazione", s["rigeneration_value"], d[6]))
            for key, a, b in pairs:
                sums[key][0] += float(a or 0)
                sums[key][1] += float(b or 0)
                if abs(float(a or 0) - float(b or 0)) >= 0.01:
                    diffs.append(["visit", old, s["name"], s["state"], d[1], key, f"{float(a or 0):.2f}", f"{float(b or 0):.2f}", f"{float(b or 0) - float(a or 0):+.2f}", "", ""])
        cr.execute("SELECT count(*), count(DISTINCT fsm_order_id) FROM stock_picking WHERE fsm_order_id IS NOT NULL")
        pick = cr.fetchone()
        cr.execute("SELECT count(*) FROM stock_move WHERE fsm_order_id IS NOT NULL")
        nmoves = cr.fetchone()[0]
        name = "repairs_verify.tsv" if self.commit else "repairs_verify_dryrun.tsv"
        report_dir = self.etl.options.get("report_dir")
        os.makedirs(report_dir, exist_ok=True)
        with open(os.path.join(report_dir, name), "w", newline="") as fh:
            w = csv.writer(fh, delimiter="\t")
            w.writerow(["# conteggi", "documento", "stato 6.1", "stato 19", "quanti"])
            for (kind, s61, s19), n in sorted(counts.items()):
                w.writerow(["count", kind, s61, s19, n])
            w.writerow([])
            w.writerow(["# totali", "misura", "6.1", "19"])
            for key, (a, b) in sums.items():
                w.writerow(["sum", key, f"{a:.2f}", f"{b:.2f}"])
            w.writerow(["sum", "DDT ricambi legati a un intervento", "", pick[0]])
            w.writerow(["sum", "movimenti di magazzino legati a un intervento", "", nmoves])
            w.writerow([])
            w.writerow(["# differenze: riparazione = consuntivo legato (imponibile/totale 6.1 vs 19); intervento = misura 6.1 vs 19"])
            w.writerow(["documento", "id 6.1", "numero", "stato 6.1", "stato 19", "imponibile 6.1 / misura", "imponibile 19 / 6.1", "diff / 19", "totale 6.1 / diff", "totale 19", "diff"])
            w.writerows(diffs)
        _logger.info("repairs verify: %s repairs, %s visits, %s differences → %s", len(repairs), len(visits), len(diffs), name)
