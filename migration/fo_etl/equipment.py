"""Step «equipment»: hospital sites (presidi), wards (reparti) and the medical devices under service.

6.1 shape (measured on the 01/12/2026 dump):
- repair_machine 8.114: address_id = site (presidio, a res_partner_address), presidio_id = ward
  (res_partner_address_reparto, 7.773 filled; 132 wards belong to another address than the machine's site);
- res_partner_address_reparto 2.744 on 803 addresses;
- telaio (manufacturer serial) on 7.770 machines, only 2.627 match an existing lot of the same product.

19 shape:
- site → fsm.location with its own partner (child of the hospital): reusing the 6.1 address partner would turn
  invoice/delivery addresses into type «fsm_location» (fieldservice forces it on create);
- ward → fsm.location child of the site;
- machine → fsm.equipment; telaio, inventory number and code in the fornitureospedaliere_base fields,
  lot_id only when the 6.1 lot exists.
"""

from .common import QUIET

ADDRESS_FIELDS = ["street", "street2", "zip", "city", "state_id", "country_id"]


def _clean(value):
    value = (value or "").strip()
    return value or False


class EquipmentStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env

    def run(self):
        self.sites()
        self.wards()
        self.machines()

    def _address_copy(self, partner):
        return {f: partner[f].id if hasattr(partner[f], "id") else partner[f] for f in ADDRESS_FIELDS}

    def sites(self):
        rows = self.etl.rows(
            """SELECT a.id, a.name, a.partner_id, p.name AS partner_name
               FROM res_partner_address a JOIN res_partner p ON p.id = a.partner_id
               WHERE a.id IN (SELECT address_id FROM repair_machine
                              UNION SELECT address_id FROM res_partner_address_reparto
                              UNION SELECT partner_address_id FROM repair_order)
               ORDER BY a.id"""
        )
        partners = self.env["res.partner"]
        items = []
        for row in rows:
            address = partners.browse(self.etl.new_id("res_partner_address", row["id"]))
            owner = self.etl.new_id("res_partner", row["partner_id"])
            if not (address and owner):
                self.etl.issue("site_orphan", "res_partner_address", row["id"], row["name"] or "", "indirizzo o cliente non migrato")
                continue
            vals = {
                "name": _clean(row["name"]) or address.name or row["partner_name"],
                "owner_id": owner,
                "phone": address.phone,
                "email": address.email,
            }
            vals.update(self._address_copy(address))
            items.append((row["id"], vals))
        self.etl.create_batch("fsm_site", "fsm.location", items, context=dict(QUIET, no_vat_validation=True))

    def wards(self):
        rows = self.etl.rows("SELECT id, name, address_id FROM res_partner_address_reparto ORDER BY id")
        # 18 wards lost their address in 6.1: their site is deduced from the machines placed there, when unique
        machine_sites = {
            r["presidio_id"]: r["sites"]
            for r in self.etl.rows("SELECT presidio_id, array_agg(DISTINCT address_id) AS sites FROM repair_machine WHERE presidio_id IS NOT NULL GROUP BY 1")
        }
        locations = self.env["fsm.location"]
        items = []
        for row in rows:
            site = locations.browse(self.etl.new_id("fsm_site", row["address_id"]))
            if not site and len(machine_sites.get(row["id"]) or []) == 1:
                site = locations.browse(self.etl.new_id("fsm_site", machine_sites[row["id"]][0]))
                if site:
                    self.etl.issue("ward_site_deduced", "res_partner_address_reparto", row["id"], row["name"], f"presidio dedotto dalle macchine: {site.name}")
            if not site:
                self.etl.issue("ward_orphan", "res_partner_address_reparto", row["id"], row["name"], "presidio non migrato")
                continue
            vals = {"name": row["name"].strip(), "parent_id": site.id, "owner_id": site.owner_id.id}
            vals.update(self._address_copy(site))
            items.append((row["id"], vals))
        self.etl.create_batch("res_partner_address_reparto", "fsm.location", items, context=dict(QUIET, no_vat_validation=True))

    def machines(self):
        lots = {}
        for lot in self.env["stock.lot"].search_read([], ["name", "product_id"]):
            lots[(lot["name"], lot["product_id"][0])] = lot["id"]
        rows = self.etl.rows("SELECT * FROM repair_machine ORDER BY id")
        items, used_names = [], set()
        for row in rows:
            product = self.etl.new_id("product_variant", row["product_id"])
            location = self.etl.new_id("res_partner_address_reparto", row["presidio_id"]) or self.etl.new_id("fsm_site", row["address_id"])
            serial = _clean(row["telaio"])
            if row["presidio_id"] and row["address_id"]:
                ward_site = self.env["fsm.location"].browse(location).parent_id.id
                if ward_site and ward_site != self.etl.new_id("fsm_site", row["address_id"]):
                    self.etl.issue("ward_other_site", "repair_machine", row["id"], row["name"], "il reparto appartiene a un altro presidio: tenuto il reparto")
            notes = "\n".join(filter(None, [
                _clean(row["description"]),
                row["date_start"] and f"Inserita il {row['date_start']:%d/%m/%Y}",
            ]))
            # why: fsm.equipment names are unique in OCA, the 6.1 name is the model description (6.710 repeated)
            tag = f"Matr. {serial}" if serial else (f"Inv. {row['inventario'].strip()}" if _clean(row["inventario"]) else f"#{row['id']}")
            name = f"{row['name'].strip()} - {tag}"
            if name.upper() in used_names:
                name = f"{name} #{row['id']}"
            used_names.add(name.upper())
            items.append((row["id"], {
                "name": name,
                "product_id": product,
                "lot_id": lots.get((serial, product), False) if serial else False,
                "serial_number": serial,
                "inventory_code": _clean(row["inventario"]),
                "internal_code": _clean(row["plate"]),
                "model": _clean(row["model"]),
                "test_date": row["data_collaudo"],
                "warranty_end_date": row["data_fine_garanzia"],
                "supplier_id": self.etl.new_id("res_partner", row["supplier_id"]),
                "owned_by_id": self.etl.new_id("res_partner", row["customer_id"]),
                "location_id": location,
                "current_location_id": location,
                "notes": notes or False,
            }))
            if not location:
                self.etl.issue("machine_no_site", "repair_machine", row["id"], row["name"], "macchina senza presidio")
        self.etl.create_batch("repair_machine", "fsm.equipment", items, context=QUIET)
