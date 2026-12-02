SELECT
    filing_date,
    owner_name,
    officer_title,
    transaction_side,
    shares,
    price
FROM `datascience-projects.gcp_shareloader.form4_master`
WHERE ticker = @tk
  AND filing_date BETWEEN DATE_SUB(@dt, INTERVAL @db DAY) AND @dt
  AND transaction_side = 'S'