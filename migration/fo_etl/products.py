"""Step «products»: units of measure, categories, brands, products, supplier prices, lots.

6.1 shape (measured on the 01/12/2026 dump):
- product_template and product_product are 1:1 (20.439): no variants;
- 18.435 stockable, 1.876 consumable, 128 services;
- product_supplierinfo.product_id points to the TEMPLATE (6.1 convention); prices live in
  pricelist_partnerinfo (price breaks), 9.097 supplier rows have no price break;
- stock_production_lot 17.413 on 3.342 products; 135 (name, product) pairs are duplicated.

Taxes and accounting properties of products are set by the accounting step (tax map).
"""

from .common import QUIET

# 6.1 product_uom.id → 19 xmlid; None = create a unit with the 6.1 name (no 19 equivalent)
UOM_MAP = {
    1: "uom.product_uom_unit",  # PCE
    2: "uom.product_uom_dozen",
    3: "uom.product_uom_kgm",
    4: "uom.product_uom_gram",
    5: "uom.product_uom_hour",  # Hour
    6: "uom.product_uom_day",
    7: "uom.product_uom_ton",
    8: "uom.product_uom_meter",
    9: "uom.product_uom_km",
    10: "uom.product_uom_cm",
    11: "uom.product_uom_litre",
    12: None,  # N.  (a reference unit of its own in 6.1)
    13: "uom.product_uom_milliliter",  # ML. volume, factor 0.001 of the litre
    14: None,  # CF  (box, a reference unit of its own in 6.1)
    15: "uom.product_uom_hour",  # ORE
    18: None,  # ML  (linear metre: in 6.1 the metre itself, category Length, factor 1)
}

# 6.1 units created in 19 but convertible like in 6.1: 6.1 id → (19 reference xmlid, factor)
# why: «ML» was a second reference of the Length category in 6.1, so ML ↔ m converted 1:1; a standalone 19 unit
# turns every ML ↔ m conversion into 0 (31 products, 120 moves). Decision recommended in mappa §7.2, travaso 02/12.
UOM_RELATIVE = {18: ("uom.product_uom_meter", 1.0)}

PRODUCT_TYPES = {"product": ("consu", True), "consu": ("consu", False), "service": ("service", False)}


def _clean(value):
    value = (value or "").strip()
    return value or False


class ProductStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env

    def run(self):
        self.uoms()
        self.categories()
        self.brands()
        self.products()
        self.supplier_prices()
        self.lots()

    def uoms(self):
        pairs, items = [], []
        for uom in self.etl.rows("SELECT id, name FROM product_uom ORDER BY id"):
            xmlid = UOM_MAP.get(uom["id"], False)
            if xmlid:
                pairs.append((uom["id"], self.env.ref(xmlid).id))
                continue
            existing = self.env["uom.uom"].search([("name", "=", uom["name"])], limit=1)
            if existing:
                pairs.append((uom["id"], existing.id))
            else:
                vals = {"name": uom["name"]}
                if uom["id"] in UOM_RELATIVE:
                    reference, factor = UOM_RELATIVE[uom["id"]]
                    vals.update(relative_uom_id=self.env.ref(reference).id, relative_factor=factor)
                items.append((uom["id"], vals))
        done = self.etl.id_map("product_uom")
        self.etl.bind("product_uom", "uom.uom", [p for p in pairs if p[0] not in done])
        self.etl.create_batch("product_uom", "uom.uom", items)

    def categories(self):
        # parent_left order guarantees a parent is created before its children
        for cat in self.etl.rows("SELECT id, name, parent_id FROM product_category ORDER BY parent_left, id"):
            if self.etl.new_id("product_category", cat["id"]):
                continue
            self.etl.create_batch("product_category", "product.category", [(cat["id"], {
                "name": cat["name"],
                "parent_id": self.etl.new_id("product_category", cat["parent_id"]),
            })])

    def brands(self):
        items = [
            (b["id"], {
                "name": b["name"],
                "description": b["description"] or False,
                "partner_id": self.etl.new_id("res_partner", b["partner_id"]),
                "logo": b["logo"] and bytes(b["logo"]).decode() or False,
            })
            for b in self.etl.rows("SELECT * FROM product_brand ORDER BY id")
        ]
        self.etl.create_batch("product_brand", "product.brand", items)

    def products(self):
        attributes = {}
        for attr in self.etl.rows("SELECT product_id, name, value FROM product_manufacturer_attribute ORDER BY product_id, id"):
            attributes.setdefault(attr["product_id"], []).append(f"{attr['name']}: {attr['value'] or ''}".strip())
        tracked = {r["product_id"] for r in self.etl.rows("SELECT DISTINCT product_id FROM stock_production_lot")}
        rows = self.etl.rows(
            """SELECT p.id AS pid, p.default_code, p.ean13, p.active, p.product_image, p.manufacturer,
                      p.manufacturer_pname, p.manufacturer_pref, t.*
               FROM product_product p JOIN product_template t ON t.id = p.product_tmpl_id
               ORDER BY p.id"""
        )
        items = []
        for row in rows:
            ptype, storable = PRODUCT_TYPES[row["type"]]
            description = row["description"] or ""
            if attributes.get(row["pid"]):
                description = "\n".join(filter(None, [description, *attributes[row["pid"]]]))
            vals = {
                "name": row["name"],
                "default_code": _clean(row["default_code"]),
                "barcode": _clean(row["ean13"]),
                "type": ptype,
                "is_storable": storable,
                # why: a product with lots in 6.1 must be tracked in 19 or its lots cannot be moved;
                # «lot» and not «serial» because historical moves carry quantities > 1 on one lot
                "tracking": "lot" if storable and row["pid"] in tracked else "none",
                "categ_id": self.etl.new_id("product_category", row["categ_id"]) or self.env.ref("product.product_category_goods").id,
                "uom_id": self.etl.new_id("product_uom", row["uom_id"]),
                "list_price": row["list_price"] or 0.0,
                "standard_price": row["standard_price"] or 0.0,
                "sale_ok": row["sale_ok"],
                "purchase_ok": row["purchase_ok"],
                "description": description or False,
                "description_sale": row["description_sale"] or False,
                "description_purchase": row["description_purchase"] or False,
                "weight": row["weight"] or 0.0,
                "volume": row["volume"] or 0.0,
                "active": row["active"],
                "product_brand_id": self.etl.new_id("product_brand", row["product_brand_id"]),
                "manufacturer_id": self.etl.new_id("res_partner", row["manufacturer"]),
                "manufacturer_pname": _clean(row["manufacturer_pname"]),
                "manufacturer_pref": _clean(row["manufacturer_pref"]),
            }
            if row["product_image"]:
                vals["image_1920"] = bytes(row["product_image"]).decode()
            if storable and row["pid"] in tracked and row["type"] != "product":
                self.etl.issue("lot_on_untracked", "product_product", row["pid"], row["name"], "lotti su un prodotto non stoccabile")
            items.append((row["id"], vals))
        self.etl.create_batch("product_template", "product.template", items, context=QUIET)
        # 1:1 in 6.1: the 6.1 product.product maps to the single variant of its template
        done = self.etl.id_map("product_variant")
        templates = self.env["product.template"].with_context(active_test=False).browse(
            [self.etl.new_id("product_template", row["id"]) for row in rows]
        )
        variant_of = {t.id: t.with_context(active_test=False).product_variant_ids[:1].id for t in templates}
        variant_pairs = [
            (row["pid"], variant_of[self.etl.new_id("product_template", row["id"])])
            for row in rows if row["pid"] not in done
        ]
        self.etl.bind("product_variant", "product.product", variant_pairs)
        self.etl.stamp("product_variant", "product.product", variant_pairs)

    def supplier_prices(self):
        rows = self.etl.rows(
            """SELECT s.id, s.name AS partner, s.product_id AS tmpl, s.sequence, s.delay, s.min_qty, s.product_code,
                      s.product_name, b.id AS break_id, b.min_quantity, b.price
               FROM product_supplierinfo s LEFT JOIN pricelist_partnerinfo b ON b.suppinfo_id = s.id
               ORDER BY s.id, b.min_quantity"""
        )
        items = []
        for row in rows:
            partner = self.etl.new_id("res_partner", row["partner"])
            tmpl = self.etl.new_id("product_template", row["tmpl"])
            if not (partner and tmpl):
                self.etl.issue("supplierinfo_orphan", "product_supplierinfo", row["id"], row["product_name"] or "", "fornitore o prodotto non migrato")
                continue
            key = row["break_id"] and row["break_id"] + 10_000_000 or row["id"]  # one 19 line per price break
            items.append((key, {
                "partner_id": partner,
                "product_tmpl_id": tmpl,
                "sequence": row["sequence"] or 1,
                "delay": row["delay"] or 1,
                "min_qty": row["min_quantity"] if row["break_id"] else (row["min_qty"] or 0.0),
                "price": row["price"] or 0.0,
                "product_code": _clean(row["product_code"]),
                "product_name": _clean(row["product_name"]),
            }))
        self.etl.create_batch("product_supplierinfo", "product.supplierinfo", items, context=QUIET)

    def lots(self):
        rows = self.etl.rows("SELECT id, name, product_id, ref, date FROM stock_production_lot ORDER BY id")
        seen, items, dup_pairs = {}, [], []
        for lot in rows:
            product = self.etl.new_id("product_variant", lot["product_id"])
            if not product:
                self.etl.issue("lot_orphan", "stock_production_lot", lot["id"], lot["name"], "prodotto non migrato")
                continue
            key = (lot["name"].strip(), product)
            if key in seen:
                # why: 19 forbids two lots with the same name on one product; same name + same product is the same serial
                dup_pairs.append((lot["id"], seen[key]))
                self.etl.issue("lot_duplicate", "stock_production_lot", lot["id"], lot["name"], f"unito al lotto 6.1 id {seen[key]}")
                continue
            seen[key] = lot["id"]
            items.append((lot["id"], {"name": key[0], "product_id": product, "ref": _clean(lot["ref"])}))
        self.etl.create_batch("stock_production_lot", "stock.lot", items, context=QUIET)
        done = self.etl.id_map("stock_production_lot")
        self.etl.bind("stock_production_lot", "stock.lot", [(dup, done[first]) for dup, first in dup_pairs if dup not in done])
