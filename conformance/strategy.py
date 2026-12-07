def on_session(history, params):
    session = str(history["A"].date[-1])[:10]
    scores = {symbol: float(bars.close[-1] / bars.open[-1] - 1) for symbol, bars in history.items()}
    return params["targets"][session], scores
