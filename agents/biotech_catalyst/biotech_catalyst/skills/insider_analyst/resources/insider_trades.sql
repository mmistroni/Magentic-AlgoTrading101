SELECT
  filing_date,
  owner_name,
  officer_title,
  transaction_side,
  shares,
  price
FROM `datascience-projects.gcp_shareloader.form4_master`
WHERE UPPER(TRIM(ticker)) = UPPER(TRIM(@tk))
  AND filing_date BETWEEN DATE_SUB(@dt, INTERVAL @db DAY) AND @dt
  AND UPPER(TRIM(transaction_side)) IN ('S', 'SELL')