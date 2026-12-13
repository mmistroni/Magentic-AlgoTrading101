from datetime import date, timedelta
import logging
from google.cloud import bigquery
import google.auth

PROJECT_ID = "datascience-projects"
DATASET_ID = "gcp_shareloader"
TABLE_ID = "tmp_finviz_selection"
TABLE_REF = f"{PROJECT_ID}.{DATASET_ID}.{TABLE_ID}"


def get_bigquery_client() -> bigquery.Client:
    credentials, _ = google.auth.default()
    return bigquery.Client(credentials=credentials, project=PROJECT_ID)


def _get_table_schema() -> dict[str, str]:
    client = get_bigquery_client()
    logging.info("====TableRef=%s|", TABLE_REF)
    table = client.get_table(TABLE_REF)
    return {field.name: field.field_type for field in table.schema}


def discover_technical_schema_tool() -> dict[str, str]:
    """Returns a dictionary of available technical columns and their BigQuery types."""
    print("[SCHEMA DISCOVERY] === Getting schema...")
    return _get_table_schema()


def fetch_technical_snapshot_tool(target_date: str = "today") -> str:
    """
    Queries BigQuery for technical data for a specific day.
    Args:
        target_date: The date to query. Can be 'today', 'yesterday', or a date string 'YYYY-MM-DD'.
    """
    client = get_bigquery_client()
    print(f"Query tool: querying {TABLE_REF} for {target_date}")

    if target_date.lower() == "today":
        resolved_date = date.today().strftime("%Y-%m-%d")
    elif target_date.lower() == "yesterday":
        resolved_date = (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")
    else:
        resolved_date = target_date.strip()

    query = f"""
        SELECT * FROM `{TABLE_REF}`
        WHERE (DATE(cob) = DATE(@query_date) OR CAST(cob AS STRING) = @query_date)
          AND (open IS NOT NULL OR previousClose IS NOT NULL OR price IS NOT NULL)
        LIMIT 10
    """

    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("query_date", "STRING", resolved_date)
        ]
    )

    df = client.query(query, job_config=job_config).to_dataframe()

    if df.empty:
        return f"No data found for {resolved_date}."

    return df.to_json(orient="records", date_format="iso")