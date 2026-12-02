{
    "name": "SC Forniture Ospedaliere - Prints",
    "summary": "Invoice, orders, delivery notes and repair reports laid out like the OpenERP 6.1 ODT templates",
    "version": "19.0.1.0.1",
    "category": "Hidden",
    "author": "EsseTech by DueEsseTi Srl",
    "website": "https://www.dueesseti.it",
    "license": "LGPL-3",
    "depends": ["fornitureospedaliere_base", "l10n_it_delivery_note", "sale_management", "sale_pdf_quote_builder", "purchase", "account"],
    "data": [
        "report/odt_layout.xml",
        "report/invoice/invoice_report.xml",
        "report/sale_order/sale_order_report.xml",
        "report/purchase_order/purchase_order_report.xml",
        "report/delivery_note/delivery_note_report.xml",
        "report/repair/repair_report.xml",
    ],
    "installable": True,
}
