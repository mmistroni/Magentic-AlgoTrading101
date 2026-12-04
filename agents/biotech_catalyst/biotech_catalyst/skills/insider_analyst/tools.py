def stage_insider_analysis(
    as_of_date: str | None = None,
    days_back: int = 180,
    min_value: float = 250_000.0,
    include_news: bool = True,
    include_squeeze: bool = True,
    news_days_back: int = 7,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Stage validated insider, news, and squeeze dossiers for candidates in state."""
    state = tool_context.state if tool_context is not None else {}
    tickers = _extract_tickers(state.get("candidates", []))

    if not tickers:
        if tool_context is not None:
            tool_context.state["staged_insiders"] = []
        return {
            "count": 0,
            "staged_insiders": [],
            "error": None,
        }

    staged_records: list[dict[str, Any]] = []
    for ticker in tickers:
        insider_data = _scripts.get_bearish_insider_sales(
            ticker=ticker,
            days_back=days_back,
            min_value=min_value,
            as_of_date=as_of_date,
        )

        news_data = (
            _scripts.get_fmp_news(
                ticker=ticker,
                as_of_date=as_of_date or "",
                days_back=news_days_back,
            )
            if include_news
            else {"articles": [], "error_message": None}
        )

        squeeze_data = (
            _scripts.get_squeeze_metrics(
                ticker=ticker,
                as_of_date=as_of_date,
            )
            if include_squeeze
            else {
                "short_percent_of_float": 0.0,
                "free_float": 999_999_999.0,
                "is_historical": bool(as_of_date),
            }
        )

        dossier = InsiderAnalystDossier.model_validate(
            {
                "ticker": ticker,
                "as_of_date": as_of_date,
                "insider": insider_data,
                "news": news_data,
                "squeeze": squeeze_data,
            }
        )
        staged_records.append(dossier.model_dump())

    if tool_context is not None:
        tool_context.state["staged_insiders"] = staged_records

    return {
        "count": len(staged_records),
        "staged_insiders": staged_records,
        "error": None,
    }