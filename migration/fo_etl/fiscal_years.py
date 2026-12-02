"""Step «fiscal_years»: the 6.1 fiscal years and periods as 19 fiscal years and date ranges.

6.1 shape (measured on the 01/12/2026 dump): 14 account_fiscalyear (2013 «iniziale» … 2026, all calendar years),
170 account_period, of which 25 special (opening/closing) and 145 ordinary months.

19 records
- account.fiscal.year (OCA account_fiscal_year) per 6.1 year: fo61 xmlid account_fiscalyear_<id>. It is what
  OCA account_fiscal_year_closing and the reports read for «the fiscal year of a date».
- date.range of type «Fiscal Year» per 6.1 year: fo61 xmlid account_fiscalyear_range_<id>. The annual VAT
  prospect (step «vat_settlements») hangs on it.
- date.range of type «Month» per ordinary 6.1 period: fo61 xmlid account_period_<id>. The VAT settlements, the
  VAT registries and the central journal select their periods among these. Special periods are not ranges: 19
  has no opening period, the opening entries are dated like in 6.1.
"""

import logging

from .common import QUIET

_logger = logging.getLogger("fo_etl")

# date.range.type created here: fo61 xmlid → (English name, Italian name)
RANGE_TYPES = {
    "date_range_type_fiscal_year": ("Fiscal Year", "Anno fiscale"),
    "date_range_type_month": ("Month", "Mese"),
}


class FiscalYearStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.company = self.env.company

    def run(self):
        types = self.range_types()
        years = self.etl.rows("SELECT * FROM account_fiscalyear ORDER BY date_start")
        self.etl.create_batch("account_fiscalyear", "account.fiscal.year", [
            (y["id"], {"name": y["name"], "date_from": y["date_start"], "date_to": y["date_stop"], "company_id": self.company.id})
            for y in years
        ], context=QUIET)
        self._ranges("account_fiscalyear_range", "account_fiscalyear", types["date_range_type_fiscal_year"], [
            (y["id"], y["name"], y["date_start"], y["date_stop"]) for y in years
        ])
        periods = self.etl.rows("SELECT * FROM account_period WHERE NOT special ORDER BY date_start")
        self._ranges("account_period", "account_period", types["date_range_type_month"], [
            (p["id"], p["name"], p["date_start"], p["date_stop"]) for p in periods
        ])

    def range_types(self):
        """The two date range types, with their Italian name."""
        result = {}
        Type = self.env["date.range.type"].with_context(**QUIET)
        for key, (name_en, name_it) in RANGE_TYPES.items():
            found = self.env.ref(f"fo61.{key}", raise_if_not_found=False)
            if not found:
                found = Type.create({"name": name_en, "company_id": self.company.id, "allow_overlap": False})
                self.env.flush_all()
                # why: with en_US inactive the ORM writes the Italian name into en_US too; set both keys directly
                self.env.cr.execute("UPDATE date_range_type SET name = jsonb_build_object('en_US', %s, 'it_IT', %s) WHERE id = %s",
                                    (name_en, name_it, found.id))
                found.invalidate_recordset(["name"])
                self.env["ir.model.data"].create({"module": "fo61", "name": key, "model": "date.range.type", "res_id": found.id, "noupdate": True})
            result[key] = found.id
        return result

    def _ranges(self, key, source_table, type_id, rows):
        """date.range per 6.1 row; key is the fo61 binding family, source_table the 6.1 table of the audit dates."""
        done = self.etl.id_map(key)
        todo = [r for r in rows if r[0] not in done]
        if not todo:
            return
        ranges = self.env["date.range"].with_context(**QUIET).create([
            {"name": name, "date_start": start, "date_end": end, "type_id": type_id, "company_id": self.company.id}
            for _old, name, start, end in todo
        ])
        pairs = [(r[0], rec.id) for r, rec in zip(todo, ranges)]
        self.etl.bind(key, "date.range", pairs)
        self.etl.stamp(source_table, "date.range", pairs)
        _logger.info("%s → date.range: %s created", key, len(ranges))
