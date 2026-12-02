# Fields carried over from OpenERP 6.1 (res_partner, res_partner_address); filled by the migration (step «complete»).
# Misurati sul dump 6.1 del 01/12/2026: codice cliente su 1.125 partner, codice fornitore su 1.740 (187 con tutti
# e due), fax su 867 indirizzi, codice univoco ufficio su 85, codice IPA su 29, banca aziendale su 1.040, banca
# Ri.Ba. del cliente (ABI/CAB) su 177, referente commerciale su 647.

from odoo import fields, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    customer_code = fields.Char(
        string="Customer Code",
        copy=False,
        index="btree_not_null",
        help="Code of the customer printed on quotations, delivery notes and invoices (e.g. C634).",
    )
    supplier_code = fields.Char(
        string="Vendor Code",
        copy=False,
        index="btree_not_null",
        help="Code of the vendor printed on purchase orders (e.g. F175).",
    )
    fax = fields.Char()
    unique_office_code = fields.Char(
        string="Unique Office Code",
        help="Code of the public administration office (Codice Univoco Ufficio) printed on the documents.",
    )
    ipa_code = fields.Char(
        string="IPA Code",
        help="Code of the public administration in the IPA index.",
    )
    company_bank_id = fields.Many2one(
        "res.partner.bank",
        string="Company Bank Account",
        help="Bank account printed on the documents of this partner when the payment is not a RiBa.",
    )
    riba_bank_id = fields.Many2one(
        "res.bank",
        string="RiBa Bank",
        help="Bank of the customer (ABI and CAB) where the RiBa are collected.",
    )
    referent_team_id = fields.Many2one(
        "crm.team",
        string="Our Contact",
        help="Our person in charge of this partner, proposed on its orders.",
    )


class ResPartnerBank(models.Model):
    _inherit = "res.partner.bank"

    # bank_name del 6.1, testo libero del conto (es. «BANCA DI CREDITO COOPERATIVO PIC»): preventivo e ordine lo
    # stampano accanto all'IBAN, mentre la fattura stampa il nome della banca (res.bank).
    print_bank_name = fields.Char(
        string="Bank Name on Quotations",
        help="Bank name printed next to the IBAN on quotations and orders. Empty: the name of the bank.",
    )
