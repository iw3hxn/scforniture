"""Step «sales_extra»: what the sales step leaves for three modules added on 02/12/2026 (moduli_61_19.md A1, A2, D7).

Modules: OCA ``sale_order_revision`` (A1), Odoo ``sale_margin`` (A2), OCA ``sale_mrp_bom`` (D7). Run after the
repairs and contracts steps (the repair quotations must have their repair) and before the attachments step (files
of an old version then go to the old version itself, not to the one that replaced it).

A1 — versions (6.1 ``sale_order_version``), measured on the 01/12/2026 dump: every version points straight at the
first one (``sale_version_id`` → version 0, never a chain). 17.861 groups: 1.146 sale quotations with their «V.2»,
«V.3»… (up to V.8) and 16.715 repair quotations with their «Consuntivo» (version 2). 18.088 versions, 17.860 of them
active; the 228 inactive ones are intermediate versions (V.2 when V.3 exists). The sales step imports every order
that is not a version 0, plus the 37 versions 0 that an invoice or a delivery points at; the others are only a
chatter note on the newest version. Here:
- the versions 0 not imported yet become 19 orders (bound ``sale_order_<id>`` and, for a repair quotation,
  ``repair_sale_order_<id>``, through the sales step itself), archived;
- in each group the current revision is the newest active version; every other member gets ``current_revision_id``
  on it and is archived, as the OCA module does on «New revision». An archived revision without invoices or
  deliveries takes the state «cancelled» (OCA behaviour, and it keeps them out of the sales analysis); the 6.1 state
  stays in ``legacy_state``;
- ``unrevisioned_name`` = name of the version 0, ``revision_number`` = the 6.1 version number (0, 2, 3…), so the
  next «New revision» of «2026/0561/V V.3» is «2026/0561/V-04»;
- the repair gets its quotation (``quotation_id``) and the notes written by the sales and repairs steps stop
  saying «non importato come ordine».

A2 — cost of an order line: 6.1 ``sale_margin`` computed the cost of a line as ``purchase_price × qty`` and, when
``purchase_price`` was 0 (45.164 lines), ``product.standard_price × qty`` at the time of the computation; the
result is stored in ``total_purchase_price``. The 19 ``purchase_price`` of a migrated line is the 6.1 one, or the
stored 6.1 cost divided by the quantity when it was 0: the 19 margin is then the 6.1 one. No total is recomputed:
only ``margin`` and ``margin_percent`` of the lines and orders depend on ``purchase_price``.

D7 — 6.1 ``sale_bom``: a line could carry its own kit (``sale_order_line_mrp_bom``, 7.139 components on 1.318
lines), copied from the product kit and then editable per line. OCA ``sale_mrp_bom`` keeps one BoM per line
(``bom_id``). A line whose components are those of an active BoM of its product points at it; otherwise the same set
of components is one archived kit of the product (code «OpenERP 6.1 <order>»), shared by the lines that have it:
archived, so it is never the default kit of the product, and still shown on the line.
"""

import logging
from collections import Counter, defaultdict

import psycopg2.extras
from odoo import Command

from .common import QUIET
from .sales import BATCH, SaleStep

_logger = logging.getLogger("fo_etl")

OLD_SALE_NOTE = "Versioni precedenti in OpenERP 6.1 (non importate come ordini):"
NEW_SALE_NOTE = "Versioni precedenti in OpenERP 6.1 (ora revisioni archiviate dell'ordine, pulsante «Revisioni precedenti»):"
OLD_REPAIR_NOTE = "Preventivo di riparazione in OpenERP 6.1 (non importato come ordine):"
NEW_REPAIR_NOTE = "Preventivo di riparazione in OpenERP 6.1 (ora revisione archiviata del consuntivo):"
BOM_CODE = "OpenERP 6.1 %s"
# 6.1 unit costs from 10 million up are placeholders (99.999.999 and its multiples, 3.928 lines, 6.1 margin
# −1.581.912.848.989 €): they enter as 0, «cost unknown», and are reported
PLACEHOLDER_COST = 10_000_000


def _execute_values(cr, sql, values, template=None):
    if values:
        psycopg2.extras.execute_values(cr._obj, sql, values, template=template, page_size=1000)


class SaleRevisionStep:
    """A1: 6.1 versions → OCA sale_order_revision."""

    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.cr = etl.env.cr
        self.commit = etl.options.get("commit")
        self.stats = Counter()

    def run(self):
        groups = self._groups()
        self._import_roots(groups)
        self._link(groups)
        self._repairs()
        self._notes()
        self._checkpoint()
        _logger.info("sales_extra revisions: %s", dict(self.stats))

    def _checkpoint(self):
        self.env.flush_all()
        if self.commit:
            self.cr.commit()

    # ------------------------------------------------------------ source
    def _groups(self):
        """{root 6.1 id: [members]} with name, version, active of each member."""
        groups = defaultdict(list)
        for row in self.etl.rows(
            "SELECT id, name, version, active, sale_version_id FROM sale_order WHERE sale_version_id IS NOT NULL ORDER BY sale_version_id, version, id"
        ):
            groups[row["sale_version_id"]].append(row)
        self.stats["groups_61"] = len(groups)
        self.stats["versions_61"] = sum(len(m) for m in groups.values())
        return groups

    def _import_roots(self, groups):
        """Versions 0 not imported by the sales step → 19 orders, through the sales step itself."""
        done = self.etl.id_map("sale_order")
        todo = [root for root in groups if root not in done]
        self.stats["roots_already_imported"] = len(groups) - len(todo)
        if not todo:
            return
        orders = self.etl.rows(
            """SELECT so.*, t.id AS temp_id, r.id AS quote_id,
                      CASE WHEN t.id IS NOT NULL THEN 'temp' WHEN r.id IS NOT NULL THEN 'repair' ELSE 'sale' END AS kind,
                      true AS is_prev
               FROM sale_order so
               LEFT JOIN temp_sale_order t ON t.sale_order_id = so.id
               LEFT JOIN repair_sale_order r ON r.sale_order_id = so.id
               WHERE so.id = ANY(%s) ORDER BY so.date_order, so.id""",
            (todo,),
        )
        # a version 0 takes the name the revision module would give it: free it if another 19 order holds it
        names = {o["id"]: o["name"] for o in orders}
        self.cr.execute(
            "SELECT unrevisioned_name FROM sale_order WHERE revision_number = 0 AND unrevisioned_name = ANY(%s)",
            (list(set(names.values())),),
        )
        taken = {r[0] for r in self.cr.fetchall()}
        sales = SaleStep(self.etl)
        sales._references()
        ids = [o["id"] for o in orders if o["name"] not in taken]
        for o in orders:
            if o["name"] in taken:
                self.etl.issue("revision_name_taken", "sale_order", o["id"], o["name"],
                               "un altro ordine 19 ha già questo numero: versione 0 non importata")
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
        chunk_rows = [o for o in orders if o["id"] in set(ids)]
        before = len(self.etl.id_map("sale_order"))
        for start in range(0, len(chunk_rows), BATCH):
            sales._create(chunk_rows[start:start + BATCH], lines, line_taxes)
            self._checkpoint()
            _logger.info("sales_extra revisions: versions 0 %s/%s", start + BATCH, len(chunk_rows))
        self.stats["roots_imported_now"] = len(self.etl.id_map("sale_order")) - before

    # ------------------------------------------------------------ links
    def _link(self, groups):
        mapping = self.etl.id_map("sale_order")
        orders = self.env["sale.order"].with_context(active_test=False)
        revision_rows, old_rows = [], []
        for root, members in groups.items():
            active = [m for m in members if m["active"]] or members
            current = max(active, key=lambda m: (m["version"] or 0, m["id"]))
            current_id = mapping.get(current["id"])
            root_id = mapping.get(root)
            if not current_id or not root_id:
                self.etl.issue("revision_group_incomplete", "sale_order", root, current["name"],
                               f"ordine attuale {current['id']} o versione 0 {root} non migrati: versioni non collegate")
                continue
            versions = Counter(m["version"] or 0 for m in members)
            if any(n > 1 for n in versions.values()) or 0 in versions:
                self.etl.issue("revision_number_duplicate", "sale_order", root, current["name"],
                               f"numeri di versione ripetuti in 6.1 {dict(versions)}: numerati in ordine di id")
                numbers = {m["id"]: i + 2 for i, m in enumerate(sorted(members, key=lambda m: m["id"]))}
            else:
                numbers = {m["id"]: m["version"] for m in members}
            root_name = orders.browse(root_id).name
            revision_rows.append((root_id, root_name, 0))
            for m in members:
                new = mapping.get(m["id"])
                if not new:
                    self.etl.issue("revision_member_missing", "sale_order", m["id"], m["name"], "versione 6.1 non migrata")
                    continue
                revision_rows.append((new, root_name, numbers[m["id"]]))
                if m["id"] != current["id"]:
                    old_rows.append((new, current_id))
            old_rows.append((root_id, current_id))
        self.env.flush_all()
        # why SQL: write() on a confirmed or locked order goes through the sale checks and recomputes; these are
        # three plain fields with no dependent stored value. Two passes avoid a transient clash on the unique index.
        _execute_values(self.cr, "UPDATE sale_order AS s SET unrevisioned_name = s.name || ' #' || s.id FROM (VALUES %s) AS v(id) WHERE s.id = v.id",
                        [(r[0],) for r in revision_rows])
        _execute_values(self.cr, "UPDATE sale_order AS s SET unrevisioned_name = v.n, revision_number = v.r FROM (VALUES %s) AS v(id, n, r) WHERE s.id = v.id",
                        revision_rows)
        _execute_values(self.cr, "UPDATE sale_order AS s SET current_revision_id = v.c, active = false FROM (VALUES %s) AS v(id, c) WHERE s.id = v.id",
                        old_rows)
        self.stats["orders_with_revision_number"] = len(revision_rows)
        self.stats["old_revisions_archived"] = len(old_rows)
        # archived revisions without documents: cancelled, as the module does; with an invoice or a delivery the
        # state stays (it is the state of the documents)
        self.cr.execute(
            """SELECT s.id FROM sale_order s WHERE s.id = ANY(%s) AND s.state <> 'cancel'
               AND NOT EXISTS (SELECT 1 FROM sale_order_line l JOIN sale_order_line_invoice_rel r ON r.order_line_id = l.id WHERE l.order_id = s.id)
               AND NOT EXISTS (SELECT 1 FROM stock_picking p WHERE p.sale_id = s.id)""",
            ([r[0] for r in old_rows],),
        )
        to_cancel = [r[0] for r in self.cr.fetchall()]
        if to_cancel:
            self.cr.execute("UPDATE sale_order SET state = 'cancel', locked = false WHERE id = ANY(%s)", (to_cancel,))
            records = orders.browse(to_cancel)
            records.invalidate_recordset(["state", "locked"])
            records.modified(["state", "locked"])
        self.stats["old_revisions_cancelled"] = len(to_cancel)
        self.cr.execute("SELECT count(*) FROM sale_order WHERE id = ANY(%s) AND state <> 'cancel'", ([r[0] for r in old_rows],))
        self.stats["old_revisions_kept_state_with_documents"] = self.cr.fetchone()[0]
        orders.invalidate_model(["unrevisioned_name", "revision_number", "current_revision_id", "active"])
        self.env.flush_all()

    # ------------------------------------------------------------ repairs
    def _repairs(self):
        """The repair points at its quotation, now that the quotation is an order."""
        rows = self.etl.rows("SELECT id, so_id FROM repair_order WHERE so_id IS NOT NULL")
        values = []
        for r in rows:
            repair = self.etl.new_id("repair_order", r["id"])
            quotation = self.etl.new_id("repair_sale_order", r["so_id"])
            if repair and quotation:
                values.append((repair, quotation))
        self.env.flush_all()
        self.cr.execute("SELECT id FROM repair_order WHERE quotation_id IS NOT NULL")
        before = {r[0] for r in self.cr.fetchall()}
        _execute_values(self.cr, "UPDATE repair_order AS o SET quotation_id = v.q FROM (VALUES %s) AS v(id, q) WHERE o.id = v.id AND o.quotation_id IS DISTINCT FROM v.q",
                        values)
        self.env["repair.order"].invalidate_model(["quotation_id"])
        self.stats["repairs_with_quotation"] = len(values)
        self.stats["repairs_quotation_linked_now"] = len({v[0] for v in values} - before)

    # ------------------------------------------------------------ notes
    def _notes(self):
        """The notes of the sales and repairs steps said the old version was not imported: now it is."""
        self.env.flush_all()
        # sale note: only on orders of a linked group (its version 0 is then an order)
        self.cr.execute(
            """UPDATE mail_message m SET body = replace(m.body, %s, %s)
               WHERE m.model = 'sale.order' AND m.body LIKE %s
                 AND EXISTS (SELECT 1 FROM sale_order s WHERE s.id = m.res_id
                             AND (s.current_revision_id IS NOT NULL OR EXISTS (SELECT 1 FROM sale_order o WHERE o.current_revision_id = s.id)))""",
            (OLD_SALE_NOTE, NEW_SALE_NOTE, f"%{OLD_SALE_NOTE}%"),
        )
        self.stats["sale_notes_rewritten"] = self.cr.rowcount
        self.cr.execute(
            """UPDATE mail_message m SET body = replace(m.body, %s, %s)
               WHERE m.model = 'repair.order' AND m.body LIKE %s
                 AND EXISTS (SELECT 1 FROM repair_order r WHERE r.id = m.res_id AND r.quotation_id IS NOT NULL)""",
            (OLD_REPAIR_NOTE, NEW_REPAIR_NOTE, f"%{OLD_REPAIR_NOTE}%"),
        )
        self.stats["repair_notes_rewritten"] = self.cr.rowcount
        self.env["mail.message"].invalidate_model(["body"])


class SaleMarginStep:
    """A2: 6.1 line cost → sale_margin purchase_price, margins as in 6.1."""

    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.cr = etl.env.cr
        self.commit = etl.options.get("commit")
        self.stats = Counter()

    def run(self):
        mapping = self.etl.id_map("sale_order_line")
        rows = self.etl.rows(
            "SELECT id, order_id, purchase_price, total_purchase_price, product_uom_qty, margin FROM sale_order_line WHERE id = ANY(%s)",
            (list(mapping),),
        )
        costs, margins61, placeholders = {}, {}, set()
        for r in rows:
            price = float(r["purchase_price"] or 0)
            qty = float(r["product_uom_qty"] or 0)
            if not price and qty and r["total_purchase_price"]:
                price = float(r["total_purchase_price"]) / qty
                self.stats["cost_from_61_standard_price"] += 1
            if price >= PLACEHOLDER_COST:
                self.etl.issue("placeholder_cost", "sale_order_line", r["id"], "",
                               f"costo unitario 6.1 {price:.2f} (segnaposto): costo 0 in 19, margine 6.1 {float(r['margin'] or 0):.2f}")
                self.stats["placeholder_cost_lines"] += 1
                placeholders.add(mapping[r["id"]])
                price = 0.0
            costs[mapping[r["id"]]] = price
            margins61[mapping[r["id"]]] = (r["id"], float(r["margin"] or 0))
        self.env.flush_all()
        self.cr.execute(
            "SELECT id, purchase_price FROM sale_order_line WHERE id = ANY(%s) AND display_type IS NULL", (list(costs),))
        todo = [(i, costs[i]) for i, p in self.cr.fetchall() if abs(float(p or 0) - costs[i]) > 1e-6]
        _execute_values(self.cr, "UPDATE sale_order_line AS l SET purchase_price = v.p FROM (VALUES %s) AS v(id, p) WHERE l.id = v.id",
                        todo, template="(%s, %s::numeric)")
        self.stats["lines_61"] = len(rows)
        self.stats["lines_cost_written"] = len(todo)
        Line = self.env["sale.order.line"]
        ids = [t[0] for t in todo]
        for start in range(0, len(ids), 5000):
            lines = Line.browse(ids[start:start + 5000])
            lines.invalidate_recordset(["purchase_price"])
            lines.modified(["purchase_price"])
            self.env.flush_all()
            self.env.invalidate_all()
            if self.commit:
                self.cr.commit()
        self._compare({k: v for k, v in margins61.items() if k not in placeholders}, placeholders)
        _logger.info("sales_extra margin: %s", dict(self.stats))

    def _compare(self, margins61, placeholders):
        self.cr.execute("SELECT id, margin FROM sale_order_line WHERE id = ANY(%s) AND display_type IS NULL", (list(margins61),))
        diff = 0
        for line_id, margin in self.cr.fetchall():
            old_id, m61 = margins61[line_id]
            if abs(float(margin or 0) - m61) >= 0.01:
                diff += 1
                self.etl.issue("line_margin_differs", "sale_order_line", old_id, "",
                               f"margine 19−6.1 = {float(margin or 0) - m61:+.2f}")
        self.stats["line_margin_differs"] = diff
        orders = self.etl.id_map("sale_order")
        # 6.1 order margin without the placeholder lines (their 19 cost is 0 on purpose)
        m61 = {r["id"]: float(r["margin"] or 0) for r in self.etl.rows(
            """SELECT o.id, o.margin - coalesce((SELECT sum(l.margin) FROM sale_order_line l WHERE l.order_id = o.id
                    AND coalesce(nullif(l.purchase_price, 0), l.total_purchase_price / nullif(l.product_uom_qty, 0)) >= %s), 0) AS margin
               FROM sale_order o WHERE o.id = ANY(%s)""", (PLACEHOLDER_COST, list(orders),))}
        self.env.cr.execute("SELECT order_id, sum(margin) FROM sale_order_line WHERE id = ANY(%s) GROUP BY 1", (list(placeholders),))
        placeholder_margin = dict(self.env.cr.fetchall())
        self.cr.execute("SELECT id, margin FROM sale_order WHERE id = ANY(%s)", (list(orders.values()),))
        m19 = {k: float(v or 0) - float(placeholder_margin.get(k) or 0) for k, v in self.cr.fetchall()}
        self.stats["orders_61_margin"] = round(sum(m61.values()), 2)
        self.stats["orders_19_margin"] = round(sum(float(m19.get(n) or 0) for n in orders.values()), 2)
        order_diff = 0
        for old, new in orders.items():
            d = float(m19.get(new) or 0) - m61.get(old, 0)
            if abs(d) >= 0.01:
                order_diff += 1
                self.etl.issue("order_margin_differs", "sale_order", old, "", f"margine 19−6.1 = {d:+.2f}")
        self.stats["order_margin_differs"] = order_diff


class SaleLineBomStep:
    """D7: 6.1 per-line kit (sale_bom) → OCA sale_mrp_bom bom_id."""

    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.cr = etl.env.cr
        self.commit = etl.options.get("commit")
        self.stats = Counter()

    def run(self):
        self._group()
        comps = defaultdict(list)
        for r in self.etl.rows("SELECT * FROM sale_order_line_mrp_bom WHERE order_id IS NOT NULL ORDER BY order_id, sequence, id"):
            comps[r["order_id"]].append(r)
        self.stats["components_61"] = sum(len(c) for c in comps.values())
        self.stats["lines_61"] = len(comps)
        Line = self.env["sale.order.line"].with_context(active_test=False)
        Bom = self.env["mrp.bom"].with_context(active_test=False)
        known = self._known_variants()
        products61 = self.etl.id_map("product_variant")
        writes = []
        for old_line, rows in comps.items():
            new_line = self.etl.new_id("sale_order_line", old_line)
            if not new_line:
                self.etl.issue("bom_line_unmapped", "sale_order_line", old_line, "", "riga d'ordine 6.1 non migrata: distinta di riga non importata")
                continue
            line = Line.browse(new_line)
            if line.bom_id:
                self.stats["lines_already_linked"] += 1
                continue
            product = line.product_id
            label = line.order_id.name
            if not product or line.display_type:
                self.etl.issue("bom_line_without_product", "sale_order_line", old_line, label, "riga senza prodotto in 19: distinta non importata")
                continue
            components = defaultdict(float)
            for r in rows:
                comp = products61.get(r["product_id"])
                if not comp:
                    self.etl.issue("bom_component_unmapped", "sale_order_line_mrp_bom", r["id"], label, f"componente 6.1 {r['product_id']} non migrato")
                    continue
                if comp == product.id:
                    self.etl.issue("bom_component_is_product", "sale_order_line_mrp_bom", r["id"], label, "il componente è il prodotto stesso: saltato")
                    continue
                uom = self.etl.line_uom(r["product_uom"], r["product_id"], comp)
                components[(comp, uom)] += float(r["product_uom_qty"] or 0)
            if not components:
                self.etl.issue("bom_empty", "sale_order_line", old_line, label, "nessun componente migrabile")
                continue
            key = (product.id, tuple(sorted((c, u, round(q, 4)) for (c, u), q in components.items())))
            bom = self._matching_bom(product, key) or known.get(key)
            if bom:
                self.stats["lines_on_existing_bom" if bom.active else "lines_on_shared_variant"] += 1
            else:
                bom = Bom.with_context(**QUIET).create({
                    "product_tmpl_id": product.product_tmpl_id.id,
                    "product_id": product.id,
                    "product_qty": 1.0,
                    "product_uom_id": product.uom_id.id,
                    "type": "phantom",
                    "code": BOM_CODE % label,
                    "sequence": 1000,
                    "active": False,
                    "bom_line_ids": [Command.create({"product_id": c, "product_uom_id": u, "product_qty": q}) for c, u, q in key[1]],
                })
                self.etl.bind("sale_order_line_bom", "mrp.bom", [(old_line, bom.id)])
                known[key] = bom
                self.stats["variant_boms_created"] += 1
                self.stats["lines_on_new_variant"] += 1
            writes.append((new_line, bom.id))
        self.env.flush_all()
        # why SQL: write() on a confirmed line would run the sale/stock write hooks; bom_id only matters for the next
        # procurement and the product/BoM match is checked above
        _execute_values(self.cr, "UPDATE sale_order_line AS l SET bom_id = v.b FROM (VALUES %s) AS v(id, b) WHERE l.id = v.id", writes)
        Line.invalidate_model(["bom_id"])
        self.stats["lines_linked"] = len(writes)
        self.env.flush_all()
        if self.commit:
            self.cr.commit()
        _logger.info("sales_extra line boms: %s", dict(self.stats))

    def _group(self):
        """In 6.1 every salesman saw and edited the kit of a line: the OCA field is behind its own group, given to them."""
        salesman = self.env.ref("sales_team.group_sale_salesman")
        group = self.env.ref("sale_mrp_bom.sale_mrp_bom_group")
        if group not in salesman.implied_ids:
            salesman.write({"implied_ids": [Command.link(group.id)]})
            self.stats["group_given_to_salesmen"] = 1
        # Carlo, 02/12/2026: as in 6.1 the salesman makes and changes the kit of a line, without the MRP manager group
        Access = self.env["ir.model.access"]
        for model, unlink in (("mrp.bom", False), ("mrp.bom.line", True)):
            model_rec = self.env["ir.model"]._get(model)
            if not Access.search_count([("model_id", "=", model_rec.id), ("group_id", "=", salesman.id), ("perm_create", "=", True)]):
                Access.create({"name": f"{model} salesman (fo61)", "model_id": model_rec.id, "group_id": salesman.id,
                               "perm_read": True, "perm_write": True, "perm_create": True, "perm_unlink": unlink})
                self.stats["kit_rights_given_to_salesmen"] += 1

    def _bom_key(self, bom):
        factor = bom.product_qty or 1.0
        return (bom.product_id.id or None, tuple(sorted((bl.product_id.id, bl.product_uom_id.id, round(bl.product_qty / factor, 4)) for bl in bom.bom_line_ids)))

    def _matching_bom(self, product, key):
        if not hasattr(self, "_active_boms"):
            self._active_boms = defaultdict(list)
            for bom in self.env["mrp.bom"].search([("active", "=", True)]):
                self._active_boms[bom.product_tmpl_id.id].append(bom)
        for bom in self._active_boms.get(product.product_tmpl_id.id, []):
            if bom.product_id and bom.product_id != product:
                continue
            if self._bom_key(bom)[1] == key[1]:
                return bom
        return None

    def _known_variants(self):
        """Archived kits made by an earlier run, by their components."""
        known = {}
        ids = list(set(self.etl.id_map("sale_order_line_bom").values()))
        for bom in self.env["mrp.bom"].with_context(active_test=False).browse(ids).exists():
            key = self._bom_key(bom)
            known[(bom.product_id.id, key[1])] = bom
        return known


class SalesExtraStep:
    """The three, in their order: the margin and the kits also cover the lines of the old versions imported by A1."""

    def __init__(self, etl):
        self.etl = etl

    def run(self):
        SaleRevisionStep(self.etl).run()
        SaleMarginStep(self.etl).run()
        SaleLineBomStep(self.etl).run()


class SaleInvoiceStatusStep:
    """Last sales step of the travaso: the invoice status of every order and line computed again on the final data.

    The document steps link invoices, deliveries, revisions and 6.1 states partly in SQL, and the stored invoice status
    is not always marked to recompute: on the fifth trial 2.939 orders kept a status the code no longer gives (1.609
    closed «done» orders shown «to invoice»), on the fourth 105. Run after «complete», «access» and «flows».
    """

    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env

    def run(self):
        cr = self.env.cr
        cr.execute("SELECT id, invoice_status FROM sale_order")
        before = dict(cr.fetchall())
        lines = self.env["sale.order.line"].with_context(active_test=False).search([])
        orders = self.env["sale.order"].with_context(active_test=False).browse(list(before))
        self.env.add_to_compute(lines._fields["qty_to_invoice"], lines)
        self.env.add_to_compute(lines._fields["invoice_status"], lines)
        self.env.flush_all()
        self.env.add_to_compute(orders._fields["invoice_status"], orders)
        self.env.flush_all()
        cr.execute("SELECT id, invoice_status FROM sale_order")
        changed = Counter(f"{before[i]} → {status}" for i, status in cr.fetchall() if before.get(i) != status)
        _logger.info("sales_status: %s lines, %s orders recomputed; changed %s", len(lines), len(orders), dict(changed))
