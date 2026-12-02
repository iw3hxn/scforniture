"""Step «partners»: company, users, partners, addresses and contacts.

6.1 shape (measured on the 01/12/2026 dump):
- res_partner 2.679, each with exactly one ``default`` address → the address is merged into the partner;
- res_partner_address 4.225: the 1.555 non-default ones become child partners (invoice/delivery/other);
- res_partner_address_contact 1.295 → child contacts of the company;
- provinces live in the 6.1 table res_province (code) → res.country.state of Italy.

Private e-mail and mobile of contacts (127 rows) are NOT migrated: personal data, decision pending.
"""

import re

from stdnum import vatin
from stdnum.it import codicefiscale, iva

from .common import QUIET

ADDRESS_TYPES = {"invoice": "invoice", "delivery": "delivery", "other": "other", "contact": "contact", "default": "other"}


def _clean(value):
    value = (value or "").strip()
    return value or False


def _fix_fiscalcode(etl, partner, value):
    """A numeric codice fiscale that lost its leading zeros (spreadsheet import: «2088920448.0»).

    The fix is kept only when the padded number passes the official checksum: deduced, not invented.
    """
    digits = value.removesuffix(".0")
    if digits.isdigit() and len(digits) < 11 and iva.is_valid(digits.zfill(11)):
        etl.issue("fiscalcode_fixed", "res_partner", partner["id"], partner["name"], f"codice fiscale «{value}» → «{digits.zfill(11)}» (zeri iniziali persi, checksum valido)")
        return digits.zfill(11)
    return value


class PartnerStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        it = self.env.ref("base.it")
        self.italy = it
        self.countries = {c.code: c.id for c in self.env["res.country"].search([])}
        states = {s.code: s.id for s in self.env["res.country.state"].search([("country_id", "=", it.id)])}
        self.provinces = {
            row["id"]: states.get(row["code"])
            for row in etl.rows("SELECT id, code FROM res_province")
        }
        self.src_countries = {row["id"]: row["code"] for row in etl.rows("SELECT id, code FROM res_country")}

    # -------------------------------------------------------------- helpers
    def _address_vals(self, addr):
        country_code = self.src_countries.get(addr["country_id"])
        country_id = self.countries.get((country_code or "").upper()) or self.italy.id
        vals = {
            "street": _clean(addr["street"]),
            "street2": _clean(addr["street2"]),
            "zip": _clean(addr["zip"]),
            "city": _clean(addr["city"]),
            "country_id": country_id,
            "phone": _clean(addr["phone"]),
            "email": _clean(addr["email"]),
            "l10n_it_pec_email": _clean(addr["pec"]),
        }
        if country_id == self.italy.id and addr["province"]:
            vals["state_id"] = self.provinces.get(addr["province"]) or False
        if _clean(addr["mobile"]):
            vals["phone"] = vals["phone"] or _clean(addr["mobile"])
        return vals

    def _pa_index(self, table, old_id, label, *candidates):
        for value in candidates:
            value = (value or "").strip().upper()
            if not value:
                continue
            if 6 <= len(value) <= 7:
                return value
            self.etl.issue("pa_index_length", table, old_id, label, f"codice destinatario «{value}» scartato: {len(value)} caratteri")
        return False

    def _vat(self, partner, country_code):
        vat = re.sub(r"[\s.\-]", "", partner["vat"] or "").upper()
        if not vat:
            return False
        if vat.isdigit() and (country_code or "IT") == "IT":
            vat = "IT" + vat
        if not vatin.is_valid(vat):
            self.etl.issue("vat_invalid", "res_partner", partner["id"], partner["name"], f"partita IVA «{vat}» non valida: importata così com'è")
        return vat

    # ---------------------------------------------------------------- steps
    def run(self):
        self.company()
        self.users()
        self.partners()
        self.addresses()
        self.contacts()

    def company(self):
        company = self.env.company
        src = self.etl.rows(
            """SELECT c.name, p.vat, p.fiscalcode, p.rea_code, a.*
               FROM res_company c JOIN res_partner p ON p.id = c.partner_id
               LEFT JOIN res_partner_address a ON a.partner_id = p.id AND a.type = 'default'
               WHERE c.id = 1"""
        )[0]
        vals = self._address_vals(src)
        vals.update({"name": src["name"], "vat": "IT" + src["vat"].removeprefix("IT"), "l10n_it_codice_fiscale": src["fiscalcode"]})
        company.write({k: v for k, v in vals.items() if k in company._fields})
        company.partner_id.write({"l10n_it_codice_fiscale": src["fiscalcode"]})
        if company.chart_template != "it":
            # why: the generic chart was loaded at install because the company had no country yet
            self.env["account.chart.template"].try_loading("it", company=company, install_demo=False, force_create=False)

    def users(self):
        internal = self.env.ref("base.group_user")
        items = []
        for user in self.etl.rows("SELECT id, login, name, active, user_email, email FROM res_users WHERE id <> 1 ORDER BY id"):
            existing = self.env["res.users"].with_context(active_test=False).search([("login", "=", user["login"])], limit=1)
            if existing:
                self.etl.bind("res_users", "res.users", [(user["id"], existing.id)])
                continue
            items.append((user["id"], {
                "name": user["name"],
                "login": user["login"],
                "email": _clean(user["user_email"]) or _clean(user["email"]),
                "active": user["active"],
                "group_ids": [(6, 0, internal.ids)],
            }))
        self.etl.create_batch("res_users", "res.users", items, context=QUIET)
        if 1 not in self.etl.id_map("res_users"):
            self.etl.bind("res_users", "res.users", [(1, self.env.ref("base.user_admin").id)])

    def partners(self):
        rows = self.etl.rows(
            """SELECT p.*, a.id AS addr_id, a.street, a.street2, a.zip, a.city, a.country_id, a.phone, a.mobile,
                      a.email, a.pec, a.province
               FROM res_partner p
               LEFT JOIN res_partner_address a ON a.partner_id = p.id AND a.type = 'default'
               ORDER BY p.id"""
        )
        items = []
        for p in rows:
            vals = self._address_vals(p) if p["addr_id"] else {"country_id": self.italy.id}
            country_code = self.env["res.country"].browse(vals["country_id"]).code
            vals.update({
                "name": p["name"].strip(),
                "is_company": not p["individual"],
                "ref": _clean(p["ref"]),
                "vat": self._vat(p, country_code),
                "website": _clean(p["website"]),
                "comment": p["comment"] or False,
                "active": p["active"],
                "lang": "it_IT",
                "customer_rank": 1 if p["customer"] else 0,
                "supplier_rank": 1 if p["supplier"] else 0,
                "user_id": self.etl.new_id("res_users", p["user_id"]),
                "l10n_it_pa_index": self._pa_index("res_partner", p["id"], p["name"], p["unique_office_code"], p["codice_destinatario"]),
                "l10n_it_pec_email": _clean(p["pec_destinatario"]) or vals.get("l10n_it_pec_email"),
            })
            fiscalcode = _fix_fiscalcode(self.etl, p, (p["fiscalcode"] or "").strip().upper())
            if fiscalcode and not (codicefiscale.is_valid(fiscalcode) or iva.is_valid(fiscalcode)):
                # why: 19 refuses an invalid codice fiscale; the value is kept in the notes, not lost
                self.etl.issue("fiscalcode_invalid", "res_partner", p["id"], p["name"], f"codice fiscale «{fiscalcode}» non valido: spostato nelle note")
                vals["comment"] = "\n".join(filter(None, [vals["comment"] or "", f"Codice fiscale in OpenERP 6.1 (non valido): {fiscalcode}"]))
                fiscalcode = ""
            vals["l10n_it_codice_fiscale"] = fiscalcode or False
            items.append((p["id"], vals))
        ctx = dict(QUIET, no_vat_validation=True)
        self.etl.create_batch("res_partner", "res.partner", items, context=ctx)
        # default addresses point to the company partner (used by every 6.1 document)
        pairs = [(p["addr_id"], self.etl.new_id("res_partner", p["id"])) for p in rows if p["addr_id"]]
        done = self.etl.id_map("res_partner_address")
        self.etl.bind("res_partner_address", "res.partner", [pair for pair in pairs if pair[0] not in done])

    def addresses(self):
        rows = self.etl.rows("SELECT * FROM res_partner_address WHERE type IS DISTINCT FROM 'default' ORDER BY id")
        items = []
        for addr in rows:
            parent = self.etl.new_id("res_partner", addr["partner_id"])
            if not parent:
                self.etl.issue("orphan_address", "res_partner_address", addr["id"], addr["name"], "indirizzo senza partner")
                continue
            vals = self._address_vals(addr)
            vals.update({
                "parent_id": parent,
                "type": ADDRESS_TYPES.get(addr["type"] or "other", "other"),
                "name": _clean(addr["name"]) or False,
                "function": _clean(addr["function"]),
                "active": addr["active"],
                "lang": "it_IT",
                "l10n_it_pa_index": self._pa_index("res_partner_address", addr["id"], addr["name"], addr["unique_office_code"], addr["ipa_code"]),
            })
            if vals["type"] == "contact" and not vals["name"]:
                # why: 19 requires a name on contacts; a nameless 6.1 address is an address, not a person
                vals["type"] = "other"
            items.append((addr["id"], vals))
        self.etl.create_batch("res_partner_address", "res.partner", items, context=dict(QUIET, no_vat_validation=True))

    def contacts(self):
        rows = self.etl.rows(
            """SELECT c.*, a.partner_id AS company_partner_id
               FROM res_partner_address_contact c LEFT JOIN res_partner_address a ON a.id = c.address_id
               ORDER BY c.id"""
        )
        items = []
        for contact in rows:
            parent = self.etl.new_id("res_partner", contact["company_partner_id"])
            name = _clean(contact["name"]) or " ".join(filter(None, [_clean(contact["first_name"]), _clean(contact["last_name"])]))
            if not name:
                self.etl.issue("contact_no_name", "res_partner_address_contact", contact["id"], "", "contatto senza nome: saltato")
                continue
            items.append((contact["id"], {
                "parent_id": parent or False,
                "type": "contact",
                "name": name,
                "function": _clean(contact["function"]),
                # why: res.partner has no mobile field in 19, the business mobile is the fallback phone
                "phone": _clean(contact["fisso"]) or _clean(contact["mobile"]),
                "email": _clean(contact["email"]),
                "comment": contact["comment"] or False,
                "website": _clean(contact["website"]),
                "active": contact["active"] if contact["active"] is not None else True,
                "lang": "it_IT",
            }))
        self.etl.create_batch("res_partner_address_contact", "res.partner", items, context=dict(QUIET, no_vat_validation=True))
