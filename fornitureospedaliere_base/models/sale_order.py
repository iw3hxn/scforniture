# Fields and behaviour carried over from OpenERP 6.1 (sale_order); filled by the migration of that area.
# Misurati sul dump 6.1 del 01/12/2026, sui 28.976 ordini importati (11.596 vendite, 17.009 consuntivi delle
# riparazioni, 371 preventivi di riparazione attivi): stato custom di sale_order_confirm su 513, archiviati 563,
# codice commessa convenzione 2.281, referente 1.618; su 93.480 righe: sconto multiplo «50+10+5» 62.034,
# opzione di preventivo 2.027, riga omaggio 7.085, fornitore preferito 40.598, costo 47.468.

from odoo import api, fields, models

LEGACY_STATES = [
    ("draft", "Quotation"),
    ("wait_technical_validation", "Technical Validation"),
    ("wait_manager_validation", "Manager Validation"),
    ("send_to_customer", "Send To Customer"),
    ("wait_customer_validation", "Customer Validation"),
    ("wait_supervisor_validation", "Supervisor Validation"),
    ("manual", "To Invoice"),
    ("progress", "In Progress"),
    ("shipping_except", "Shipping Exception"),
    ("invoice_except", "Invoice Exception"),
    ("done", "Done"),
    ("cancel", "Cancelled"),
]
QUOTE_OPTIONS = [("0", "Base"), ("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")]


class SaleOrder(models.Model):
    _inherit = "sale.order"

    legacy_state = fields.Selection(
        LEGACY_STATES,
        string="OpenERP 6.1 Status",
        readonly=True,
        copy=False,
        help="Status of the order in OpenERP 6.1, before the migration.",
    )
    is_legacy_archived = fields.Boolean(
        string="Archived in OpenERP 6.1",
        readonly=True,
        copy=False,
    )
    convention_code = fields.Char(
        string="Agreement Job Code",
        help="Job code of the public agreement (convenzione) the order belongs to.",
    )
    contact_partner_id = fields.Many2one(
        "res.partner",
        string="Contact Person",
        help="Person of the customer the order was agreed with.",
    )
    delivery_days = fields.Integer(
        string="Delivery Days",
        help="Days from confirmation to delivery promised on the quotation.",
    )
    # date_confirm del 6.1 (diversa da date_order su 19.197 ordini): la stampano fattura e DDT nel riferimento
    # «Rif. Ns. Conferma Ordine … del …». In 19 date_order resta la data del documento.
    confirmation_date = fields.Date(
        readonly=True,
        copy=False,
        help="Date the order was confirmed in OpenERP 6.1. Printed in the order references of invoices.",
    )
    # «Ns. referente» del 6.1 (section_id, un team per persona con il telefono nella nota): su 44.475 ordini 6.1.
    # Non è team_id, che qui porta il canale (Vendite / Me.Pa. / Assistenza).
    referent_team_id = fields.Many2one(
        "crm.team",
        string="Our Contact",
        help="Our person in charge of the order, printed on the quotation with the note of the team.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        # 6.1 sale_order_version: a new order of a shop with its own sequence took the number from it (shop
        # Assistenza «26/0184/A», 1.331 orders 2015-2026); the others keep the standard «2026/0909/V»
        new = self.env._("New")
        default_team = self.env.context.get("default_team_id")
        for vals in vals_list:
            if vals.get("name", new) != new:
                continue
            # why: a salesman reads the team but the sequence is read here only to draw the number
            sequence = self.env["crm.team"].browse(vals.get("team_id") or default_team).sudo().order_sequence_id
            if not sequence:
                continue
            seq_date = None
            if vals.get("date_order"):
                seq_date = fields.Datetime.context_timestamp(self, fields.Datetime.to_datetime(vals["date_order"]))
            vals["name"] = sequence.with_company(vals.get("company_id")).next_by_id(sequence_date=seq_date)
        return super().create(vals_list)


class CrmTeam(models.Model):
    _inherit = "crm.team"

    note = fields.Text(
        string="Notes",
        help="Printed next to the name when the team is the contact person of an order (e.g. a phone number).",
    )
    order_sequence_id = fields.Many2one(
        "ir.sequence",
        string="Quotation Sequence",
        help="Numbers the new quotations of this team instead of the standard sales order sequence.",
    )


class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    multiple_discount = fields.Char(
        string="Multiple Discount",
        help="Chained discounts as quoted to the customer, e.g. 50+10+5; the line discount is their result.",
    )
    quote_option = fields.Selection(
        QUOTE_OPTIONS,
        string="Quotation Option",
        help="Alternative of the quotation the line belongs to; Base is the main offer.",
    )
    is_free = fields.Boolean(
        string="No Charge",
        help="Line delivered without charge to the customer.",
    )
    preferred_supplier_id = fields.Many2one(
        "res.partner",
        string="Preferred Supplier",
    )
    legacy_cost_price = fields.Float(
        string="Unit Cost (6.1)",
        digits="Product Price",
        help="Unit cost of the product recorded on the line in OpenERP 6.1.",
    )

    @api.depends("order_id.legacy_state")
    def _compute_invoice_status(self):
        super()._compute_invoice_status()
        # why: an order closed («done») in OpenERP 6.1 is finished; 6.629 repair final orders were closed without an
        # invoice (warranty, contracts) and must not be proposed again among the orders to invoice
        for line in self.filtered(lambda sol: sol.invoice_status == "to invoice" and sol.order_id.legacy_state == "done"):
            line.invoice_status = "invoiced" if line.qty_invoiced else "no"
