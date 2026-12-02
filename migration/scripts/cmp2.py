import psycopg2
Q = {
 "inv": "select d.name, m.amount_untaxed, m.amount_tax, m.move_type from account_move m join ir_model_data d on d.res_id=m.id and d.model='account.move' and d.module='fo61' and d.name like 'account_invoice\\_%'",
 "po": "select d.name, o.invoice_status, o.amount_total from purchase_order o join ir_model_data d on d.res_id=o.id and d.model='purchase.order' and d.module='fo61'",
 "so": "select d.name, o.invoice_status, o.amount_total from sale_order o join ir_model_data d on d.res_id=o.id and d.model='sale.order' and d.module='fo61'",
}
def load(db):
    c = psycopg2.connect(dbname=db).cursor(); out = {}
    for k, q in Q.items():
        c.execute(q); out[k] = {r[0]: r[1:] for r in c.fetchall()}
    return out
import sys
a, b = load(sys.argv[1]), load(sys.argv[2])
for k in Q:
    diff = [(n, a[k].get(n), b[k].get(n)) for n in set(a[k]) | set(b[k]) if a[k].get(n) != b[k].get(n)]
    print(k, len(a[k]), len(b[k]), "diff", len(diff))
    for d in sorted(diff, key=str)[:40]: print("  ", d)
