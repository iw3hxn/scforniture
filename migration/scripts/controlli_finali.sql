-- Controlli finali del travaso (sola lettura). Numeri attesi sul dump del 01/12/2026 in runbook_travaso.md §5.
\pset footer off
\echo '== 1. record migrati per modello (xmlid fo61)'
SELECT model, count(*) AS fo61 FROM ir_model_data WHERE module = 'fo61' GROUP BY model ORDER BY model;

\echo '== 2. documenti'
SELECT 'account.move fatture' AS cosa, count(*) FROM account_move WHERE move_type <> 'entry'
UNION ALL SELECT 'account.move scritture', count(*) FROM account_move WHERE move_type = 'entry'
UNION ALL SELECT 'account.move senza fo61', count(*) FROM account_move m
          WHERE NOT EXISTS (SELECT 1 FROM ir_model_data d WHERE d.model = 'account.move' AND d.res_id = m.id AND d.module = 'fo61')
UNION ALL SELECT 'account.move.line', count(*) FROM account_move_line
UNION ALL SELECT 'sale.order', count(*) FROM sale_order
UNION ALL SELECT 'purchase.order', count(*) FROM purchase_order
UNION ALL SELECT 'stock.picking', count(*) FROM stock_picking
UNION ALL SELECT 'stock.move done', count(*) FROM stock_move WHERE state = 'done'
UNION ALL SELECT 'stock.delivery.note', count(*) FROM stock_delivery_note
UNION ALL SELECT 'repair.order', count(*) FROM repair_order
UNION ALL SELECT 'fsm.order', count(*) FROM fsm_order
UNION ALL SELECT 'agreement', count(*) FROM agreement
UNION ALL SELECT 'ir.attachment fo61', count(*) FROM ir_model_data WHERE module = 'fo61' AND model = 'ir.attachment'
UNION ALL SELECT 'mail.message note fo61', count(*) FROM ir_model_data WHERE module = 'fo61' AND model = 'mail.message'
UNION ALL SELECT 'res.users attivi', count(*) FROM res_users WHERE active AND NOT share;

\echo '== 3. importi'
SELECT 'scritture: totale dare' AS cosa, round(sum(debit), 2) AS valore FROM account_move_line l JOIN account_move m ON m.id = l.move_id WHERE m.move_type = 'entry'
UNION ALL SELECT 'giacenza: quantità stoccabili', round(sum(q.quantity), 2) FROM stock_quant q JOIN stock_location l ON l.id = q.location_id WHERE l.usage = 'internal'
UNION ALL SELECT 'vendite: totale', round(sum(amount_total), 2) FROM sale_order
UNION ALL SELECT 'acquisti: totale', round(sum(amount_total), 2) FROM purchase_order;

\echo '== 4. configurazione (attesi: Product Price 3, Product Unit 3, ML -> m fattore 1, 6 gruppi impliciti, 4 imposte su Split Privati)'
SELECT 'precisione ' || name AS cosa, digits::text AS valore FROM decimal_precision WHERE name IN ('Product Price', 'Product Unit')
UNION ALL SELECT 'UdM ML', coalesce(r.name->>'en_US', 'NESSUNA') || ' x ' || u.relative_factor FROM uom_uom u LEFT JOIN uom_uom r ON r.id = u.relative_uom_id WHERE u.name->>'en_US' = 'ML'
UNION ALL SELECT 'gruppo implicito utente interno', d.module || '.' || d.name FROM res_groups_implied_rel r
          JOIN ir_model_data d ON d.model = 'res.groups' AND d.res_id = r.hid
          WHERE r.gid = (SELECT res_id FROM ir_model_data WHERE module = 'base' AND name = 'group_user')
            AND d.name IN ('group_fsm_equipment', 'group_fsm_tag', 'group_production_lot', 'group_stock_multi_locations', 'group_multi_currency', 'group_product_pricelist')
UNION ALL SELECT 'imposte su Italia Split Payment Privati', count(*)::text FROM account_fiscal_position_account_tax_rel
          WHERE account_fiscal_position_id = (SELECT res_id FROM ir_model_data WHERE module = 'fo61' AND name = 'account_fiscal_position_15')
UNION ALL SELECT 'tipo operazione interno attivo', bool_or(active)::text FROM stock_picking_type WHERE code = 'internal';

\echo '== 5. effetti collaterali (attesi tutti 0)'
SELECT 'note «Conto bancario creato»' AS cosa, count(*) FROM mail_message WHERE model = 'res.partner' AND body::text LIKE '%Conto bancario%creato%'
UNION ALL SELECT 'mail.mail in coda o in errore', count(*) FROM mail_mail WHERE state IN ('outgoing', 'exception')
UNION ALL SELECT 'xmlid fo61 orfani (account.move)', count(*) FROM ir_model_data d WHERE d.module = 'fo61' AND d.model = 'account.move'
          AND NOT EXISTS (SELECT 1 FROM account_move m WHERE m.id = d.res_id)
UNION ALL SELECT 'stock.move UdM di altra famiglia (ML/m)', count(*) FROM stock_move m JOIN product_product p ON p.id = m.product_id
          JOIN product_template t ON t.id = p.product_tmpl_id WHERE m.product_uom <> t.uom_id AND m.product_qty = 0 AND m.product_uom_qty <> 0;
