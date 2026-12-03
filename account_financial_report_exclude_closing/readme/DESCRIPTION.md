Aggiunge l'opzione «Escludi le scritture di chiusura» (attiva di default) ai report finanziari OCA:
bilancio di verifica, libro mastro, partite aperte e scadenzario per partner, e ai report che li usano
(per esempio Stato patrimoniale e Conto economico di `l10n_it_financial_statements_report`).

Con l'opzione attiva i report leggono le registrazioni senza quelle delle chiusure d'esercizio del modulo OCA
`account_fiscal_year_closing` (chiusura dei conti economici, utile/perdita, chiusura patrimoniale e riapertura):
un anno chiuso mostra ancora i suoi saldi, invece di zero. Con l'opzione spenta i report sono quelli di sempre.

Non tocca il libro giornale né i registri IVA: lì le scritture di chiusura devono comparire.
